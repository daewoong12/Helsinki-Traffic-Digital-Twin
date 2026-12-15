import argparse
import gzip
import hashlib
import json
import logging
import os
import subprocess
import tarfile

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

# 프로젝트 최상위 폴더를 기준으로 경로를 설정한다.
PROJECT_ROOT = Path(__file__).resolve().parents[1]

# 관측소 10곳의 위치와 번호가 저장된 지도 파일
STATION_MAP = PROJECT_ROOT / "Data" / "geo" / "ring1_stations.geojson"

# PC에서 백업 데이터를 관리하는 폴더
BACKUP_DIR = PROJECT_ROOT / "Data" / "mqtt"

# 다운로드한 원본 데이터 저장 폴더
RAW_DIR = BACKUP_DIR / "ring1"

# SSH 설정에 등록한 EC2 서버 별명
SERVER = "traffic-collector"

# EC2에서 실제 교통 데이터가 저장되는 폴더
REMOTE_DIR = "/home/ubuntu/traffic/Data/mqtt/ring1"

# 이미 확인한 서버와 키로만 접속한다.
SSH_OPTIONS = [
    "-o", "BatchMode=yes",
    "-o", "StrictHostKeyChecking=yes",
    "-o", "UpdateHostKeys=no",
    "-o", "ConnectTimeout=10"
]

def read_arguments():
    # EC2 수집기와 동일한 UTC 기준으로 오늘 날짜를 구한다.
    today = datetime.now(timezone.utc).date()

    # 터미널에서 전달한 옵션을 읽는 도구를 생성한다.
    parser = argparse.ArgumentParser(description=__doc__)

    # 날짜를 입력하지 않으면 UTC 기준 어제 날짜를 사용한다.
    parser.add_argument(
        "--date",
        type=date.fromisoformat,
        default=today - timedelta(days=1),
        help="백업할 UTC 날짜 YYYY-MM-DD. 생략하면 UTC 어제"
    )

    # 다운로드하지 않고 기존 파일만 검사하는 옵션
    parser.add_argument(
        "--check",
        action="store_true",
        help="기존 원본과 압축본만 검사한다. 다운로드와 로그 파일 기록은 생략한다."
    )

    options = parser.parse_args()

    # 아직 수집 중인 날짜와 미래 날짜는 백업하지 않는다.
    if options.date >= today:
        parser.error(
            "UTC 기준 오늘은 아직 수집 중입니다. 지난 날짜만 선택하세요."
        )

    return options


def expected_names(day):
    # 3. 관측소 번호를 다시 적지 않고 수집기가 사용하는 지도에서 읽는다.
    with STATION_MAP.open(encoding="utf-8-sig") as source:
        stations = json.load(source)["features"]
    # features의 한 항목은 관측소 한 곳이다. 센서 번호 대신 관측소 id로 파일을 찾는다.
    numbers = {int(point["properties"]["id"]) for point in stations}
    # 항목 수와 중복 제거 후의 수가 모두 10이어야 누락과 중복을 걸러낼 수 있다.
    if len(numbers) != 10 or len(stations) != 10:
        raise ValueError("지도에 서로 다른 관측소 10곳이 필요합니다.")
    return {f"tms_{number}_{day}.jsonl" for number in numbers}


def server_hashes(day, expected):
    # 4. 서버 안에서 해시를 계산하면 원본을 전송하기 전에 목록을 확인할 수 있다.
    command = f"cd {REMOTE_DIR} && sha256sum -- tms_*_{day}.jsonl"
    # *SSH_OPTIONS는 옵션 목록을 각각의 인자로 펼친다. 명령이 실패하면 여기서 중단한다.
    result = subprocess.run(
        ["ssh", *SSH_OPTIONS, SERVER, command],
        check=True, stdout=subprocess.PIPE, text=True, timeout=120,
    )
    # 예를 들어 hashes["tms_20036_2026-12-14.jsonl"]로 원본 비교값을 찾을 수 있다.
    hashes = {}
    for line in result.stdout.splitlines():
        # sha256sum의 출력 한 줄을 처음 나오는 공백에서 두 부분으로 나눈다.
        digest, name = line.split(maxsplit=1)
        if digest == hashlib.sha256(b"").hexdigest():
            raise ValueError(f"EC2 원본이 비어 있습니다. {name}")
        if name in hashes or len(digest) != 64:
            raise ValueError(f"EC2 해시 목록을 확인하세요. {name}")
        hashes[name] = digest

    # 개수만 같아도 다른 관측소가 섞일 수 있어 파일 이름까지 비교한다.
    actual = set(hashes)
    if actual != expected:
        raise ValueError(f"EC2 목록 차이 | 누락 {sorted(expected - actual)} | 추가 {sorted(actual - expected)}")
    return hashes


def check_file(path, expected_hash):
    # 5. 글자나 줄바꿈을 변환하지 않도록 원본 바이트 그대로 비교한다.
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"일반 파일을 확인하세요. {path}")
    with path.open("rb") as source:
        actual_hash = hashlib.file_digest(source, "sha256").hexdigest()
    if actual_hash != expected_hash:
        raise ValueError(f"SHA-256 불일치 | 덮어쓰지 않고 중단 | {path.name}")


def download_missing(day, hashes, check_only):
    # 기존 파일을 먼저 검사한다. 다른 내용이 있으면 그대로 보존하고 멈춘다.
    missing = []
    for name in sorted(hashes):
        path = RAW_DIR / name
        if path.exists() or path.is_symlink():
            check_file(path, hashes[name])
        else:
            missing.append(name)

    logging.info("PC 기존 일치 %d개 | 미보유 %d개", len(hashes) - len(missing), len(missing))
    # 파일이 다 있으면 다운로드 함수만 끝난다. 이후 압축 검사는 계속된다.
    if not missing:
        return
    if check_only:
        raise ValueError(f"PC에 없는 파일 | {missing}")

    # 6. 모두 없으면 한 번에 받고, 일부만 없으면 그 이름만 요청한다.
    sources = [f"{SERVER}:{REMOTE_DIR}/{name}" for name in missing]
    if len(missing) == len(hashes):
        sources = [f"{SERVER}:{REMOTE_DIR}/tms_*_{day}.jsonl"]

    RAW_DIR.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=RAW_DIR, prefix=".download-") as folder:
        staging = Path(folder)
        # cwd로 정한 임시 폴더가 복사 명령의 도착지인 현재 폴더(.)가 된다.
        subprocess.run(["scp", *SSH_OPTIONS, *sources, "."], cwd=staging, check=True, timeout=600)
        if {path.name for path in staging.iterdir()} != set(missing):
            raise ValueError("전송된 파일 목록과 요청한 목록이 다릅니다.")
        for name in missing:
            check_file(staging / name, hashes[name])
        # 하드 링크로 정식 이름을 붙인다. 임시 이름은 정리해도 원본 내용이 남는다.
        # 대상이 이미 있으면 교체하지 않고 실패하므로 기존 파일을 보존할 수 있다.
        for name in missing:
            os.link(staging / name, RAW_DIR / name)
    logging.info("새로 받은 원본 %d개 | 해시 일치", len(missing))


def verify_archive(path, hashes):
    # 7. 압축 안의 파일을 하나씩 풀어 읽는다. 원본 폴더에 덮어 풀지 않는다.
    seen = set()
    total_rows = 0
    # gzip으로 크기를 줄이기 전의 묶음을 읽고 tar에서 파일을 앞부터 하나씩 꺼낸다.
    with gzip.open(path, "rb") as decompressed:
        with tarfile.open(fileobj=decompressed, mode="r|") as archive:
            for member in archive:
                if not member.isfile() or member.name not in hashes or member.name in seen:
                    raise ValueError(f"예상 밖이거나 중복된 압축 항목 | {member.name}")

                # 파일 하나마다 새 계산을 시작한다. 센서 값을 수정하거나 다시 저장하지 않는다.
                digest = hashlib.sha256()
                rows = 0
                with archive.extractfile(member) as restored:
                    for line in restored:
                        digest.update(line)
                        rows += 1
                if digest.hexdigest() != hashes[member.name]:
                    raise ValueError(f"복구한 내용 불일치 | {member.name}")
                seen.add(member.name)
                total_rows += rows
                logging.info("복구 일치 | %s | %s줄", member.name, f"{rows:,}")

        # tar 목록이 끝난 뒤 남은 gzip 데이터까지 읽어 끝부분 손상도 확인한다.
        while decompressed.read(1024 * 1024):
            pass

    if seen != set(hashes):
        raise ValueError(f"압축본에 없는 파일 | {sorted(set(hashes) - seen)}")
    return total_rows


def backup(day, check_only):
    # 8. 같은 날짜를 다시 실행하면 이전 결과를 검증해서 재사용한다.
    names = expected_names(day)

    # EC2 원본 파일과 해시값을 확인한다.
    hashes = server_hashes(day, names)

    logging.info(
        "UTC %s | EC2 관측소 %d곳 확인",
        day,
        len(hashes)
    )

    # 최종 압축 파일의 저장 경로를 설정한다.
    destination = BACKUP_DIR / f"ring1_{day}.tar.gz"

    if destination.is_symlink():
        raise ValueError(
            "압축본 경로가 링크입니다. 실제 파일을 확인하세요."
        )

    # PC에 없는 원본 파일을 다운로드한다.
    download_missing(day, hashes, check_only)

    # 기존 압축 파일이 있으면 다시 생성하지 않고 검사한다.
    if destination.is_file():

        logging.info(
            "기존 압축본 검사 | %s",
            destination.name
        )

        rows = verify_archive(destination, hashes)

    # 검사 전용인데 압축 파일이 없다면 오류를 발생시킨다.
    elif check_only:

        raise ValueError(
            f"압축본이 아직 없습니다. {destination.name}"
        )

    else:

        # 압축 작업을 위한 임시 폴더를 생성한다.
        with TemporaryDirectory(
            dir=BACKUP_DIR,
            prefix=".archive-"
        ) as folder:

            candidate = Path(folder) / destination.name

            # 관측소 10곳의 데이터를 압축한다.
            with tarfile.open(
                candidate,
                "w:gz",
                compresslevel=6
            ) as archive:

                for name in sorted(names):
                    archive.add(
                        RAW_DIR / name,
                        arcname=name,
                        recursive=False
                    )

            # 압축한 데이터를 복구하여 원본과 비교한다.
            rows = verify_archive(candidate, hashes)

            # 검증에 성공한 압축본만 정식 저장한다.
            os.link(candidate, destination)

            logging.info(
                "새 압축본 저장 | %s",
                destination.name
            )

    # 원본 파일의 전체 용량을 계산한다.
    raw_bytes = sum(
        (RAW_DIR / name).stat().st_size
        for name in names
    )

    # 압축으로 절약한 용량을 계산한다.
    saved_percent = (
        1 - destination.stat().st_size / raw_bytes
    ) * 100

    logging.info(
        "검증 완료 | UTC %s | %d개 | %s줄 | %.2f%% 감소",
        day,
        len(names),
        f"{rows:,}",
        saved_percent
    )


def main():
    # 9. 검사 전용은 화면에만, 실제 백업은 화면과 기록 파일에 함께 출력한다.
    # 실행할 때 입력한 날짜와 옵션을 가져온다.
    options = read_arguments()

    # 실행 결과를 터미널에 출력한다.
    handlers = [logging.StreamHandler()]

    # 일반 실행에서는 로그 파일에도 기록한다.
    if not options.check:

        BACKUP_DIR.mkdir(
            parents=True,
            exist_ok=True
        )

        handlers.append(
            logging.FileHandler(
                BACKUP_DIR / "backup_ring1.log",
                encoding="utf-8"
            )
        )

    # 로그에 실행 시각과 처리 상태를 함께 표시한다.
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=handlers
    )

    try:

        # 실제 백업 작업을 시작한다.
        backup(options.date, options.check)

    except (
        OSError,
        ValueError,
        KeyError,
        EOFError,
        tarfile.TarError,
        subprocess.SubprocessError
    ) as error:

        # 백업에 실패한 경우 원인을 기록한다.
        logging.error(
            "실패 | UTC %s | %s",
            options.date,
            error
        )

        return 1

    return 0


# 이 Python 파일을 직접 실행하면 main 함수를 호출한다.
if __name__ == "__main__":
    raise SystemExit(main())