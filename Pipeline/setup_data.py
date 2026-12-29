"""새 Windows 복제본에 Python 환경과 학원 PC의 분석 기준 자료를 준비한다."""
import argparse
import importlib.metadata
import logging
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

from Config.settings import ARCHIVE_START, DATA, DATABASE_FILES, PROJECT
from Storage.archive import MANIFEST, archive_digest
from Storage.setup_snapshot import SNAPSHOT_DATE, read_snapshot, restore_history, restore_pack

ENVIRONMENT = PROJECT / ".venv"
REQUIREMENTS = PROJECT / "requirements-local.txt"


def prepare_environment():
    # 시스템 Python에는 패키지를 설치하지 않는다. 이미 만든 환경은 재사용한다.
    if sys.version_info[:2] != (3, 12):
        raise ValueError("프로젝트 폴더에서 py -3.12 -m Pipeline.setup_data 로 실행하세요.")
    python = ENVIRONMENT / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if ENVIRONMENT.is_symlink() or ENVIRONMENT.is_junction():
        raise ValueError("프로젝트의 .venv가 다른 경로를 가리킵니다.")
    if not python.is_file():
        if ENVIRONMENT.exists() and not (ENVIRONMENT / "pyvenv.cfg").is_file():
            raise ValueError("기존 .venv 폴더를 확인하세요. 내용을 덮어쓰지 않습니다.")
        print("프로젝트 전용 Python 3.12 환경을 만듭니다.", flush=True)
        subprocess.run([sys.executable, "-m", "venv", str(ENVIRONMENT)], check=True)
    if Path(sys.prefix) != ENVIRONMENT or sys.prefix == sys.base_prefix:
        if Path(sys.executable) == python:
            raise ValueError(".venv의 Python 환경을 확인하세요.")
        return subprocess.call([str(python), "-B", "-X", "utf8", "-m", "Pipeline.setup_data"],
                               cwd=PROJECT)

    # 이 프로젝트에서 고정한 버전이 모두 있으면 재실행 시 패키지 서버에 접속하지 않는다.
    for line in REQUIREMENTS.read_text(encoding="utf-8-sig").splitlines():
        requirement = line.partition("#")[0].strip()
        if not requirement:
            continue
        name, version = requirement.split("==")
        try:
            if importlib.metadata.version(name.split("[")[0]) == version:
                continue
        except importlib.metadata.PackageNotFoundError:
            pass
        print("requirements-local.txt의 패키지를 설치합니다.", flush=True)
        subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                        "-r", str(REQUIREMENTS)], check=True)
        break
    subprocess.run([sys.executable, "-m", "pip", "check"], check=True)
    return None


def check_existing(data, snapshot, history):
    # 예약 작업이 이미 최신 자료를 더한 PC를 예전 기준일로 되돌리지 않는다.
    index = snapshot["index"]
    for section in ("archive", "raw"):
        for folder in (data / section).glob("*/????-??-??"):
            key = f"./{folder.parent.name}/{folder.name}/{MANIFEST}"
            if key not in index:
                raise ValueError(f"기준일 밖의 날짜가 있습니다 | {folder} | 평소 동기화 명령을 사용하세요.")
    expected = set(snapshot["tables"]["files"])
    for pack in history["packs"].values():
        expected.update(pack["files"])
    for section in ("processed", "history"):
        for path in (data / section).rglob("*"):
            if path.is_file() and path.suffix != ".log" and path.name != "ring1_5min.index.json":
                if path.relative_to(data).as_posix() not in expected:
                    raise ValueError(f"기준 목록 밖의 자료를 보존합니다 | {path}")


def restore_archives(snapshot):
    # 패키지 설치 후에만 시간대·달력 등 외부 라이브러리를 쓰는 모듈을 가져온다.
    from Pipeline.sync_archives import sync_one
    from Storage.sqlite_sync import sync_database

    index = snapshot["index"].copy()
    # 14·15일 구형 백업은 내부 원본까지 같다고 검증한 두 목록만 호환한다.
    for key, digest in snapshot["legacy"].items():
        local = DATA / "archive" / key
        if local.is_file() and archive_digest(local) == digest:
            index[key] = digest

    def restore_source(source):
        if source in DATABASE_FILES:
            new_count, _ = sync_database(DATA, source, date.fromisoformat(SNAPSHOT_DATE), index)
            return new_count
        # 같은 공지가 다른 날짜에도 있는지 확인하려면 날짜순으로 하나씩 복구해야 한다.
        message_keys = set()
        count = 0
        for key in sorted(index):
            if key.startswith(f"./{source}/") and key.endswith(f"/{MANIFEST}"):
                day = date.fromisoformat(key.split("/")[2])
                action = sync_one(index, source, day, message_keys)
                count += int(action == "다운로드")
                logging.info("%s | %s | %s", source, day, action)
        return count

    # 자료 종류 간에는 경로가 겹치지 않는다. EC2 연결은 동시에 최대 세 작업으로 제한한다.
    with ThreadPoolExecutor(max_workers=3) as workers:
        return sum(workers.map(restore_source, [*ARCHIVE_START, *DATABASE_FILES]))


def setup():
    if not all(shutil.which(tool) for tool in ("ssh", "scp")):
        raise OSError("Windows OpenSSH 클라이언트의 ssh와 scp 명령이 필요합니다.")
    DATA.mkdir(exist_ok=True)
    # 복구 과정에서 다른 위치의 파일이 바뀌지 않도록 Windows 연결 폴더도 확인한다.
    for path in [DATA, *DATA.rglob("*")]:
        if path.is_symlink() or path.is_junction():
            raise ValueError(f"Data 안에 링크가 있습니다 | {path}")
    log = DATA / "archive" / "setup_data.log"
    log.parent.mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(), logging.FileHandler(log, encoding="utf-8")])
    logging.info("1/4 | 기준일 %s | EC2 검증 목록 확인", SNAPSHOT_DATE)
    snapshot, history = read_snapshot(DATA)
    check_existing(DATA, snapshot, history)
    logging.info("2/4 | 교통·기상·공지와 SQLite 마감본 복구")
    downloaded = restore_archives(snapshot)
    logging.info("3/4 | 과거 이력과 지도, 당시 계산한 분석표 복구")
    added = restore_history(DATA, history)
    # 과거 공백 판정은 당시 확보했던 차량 이력에 의존한다. 새로 계산해 덮어쓰지 않는다.
    added += restore_pack(DATA, "tables.tar.gz", snapshot["tables"])

    from Analysis.weather_traffic import weather_points
    from Storage.tms_history import read_stations
    logging.info("4/4 | 교통 %d곳 | 기상 %d곳 | 분석표 %d개 | 원본 전체 검사",
                 len(read_stations()), len(weather_points()), len(snapshot["tables"]["files"]))
    subprocess.run([sys.executable, "-B", "-X", "utf8", "-m", "Validation.check_raw"],
                   cwd=PROJECT, check=True)
    logging.info("준비 완료 | 신규 마감 %d묶음 | 신규 이력·지도·표 %d개 | %s", downloaded, added, DATA)


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    try:
        result = prepare_environment()
        if result is not None:
            return result
        setup()
        return 0
    except KeyboardInterrupt:
        logging.warning("중단했습니다. 같은 명령으로 확인된 묶음 다음부터 이어받으세요.")
        return 130
    except Exception as error:
        logging.error("준비 실패 | %s | SSH는 ssh traffic-collector 접속부터 확인하세요.", error)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
