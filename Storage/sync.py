"""EC2에서 PC로 날짜별 압축본 또는 교통 원본을 읽기 전용으로 전송한다."""
import hashlib
import logging
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from Config.settings import RING1
from Storage.archive import ARCHIVE, MANIFEST, archive_digest, file_state

# SSH 설정에 등록한 EC2 서버 별명
SERVER = "traffic-collector"

REMOTE_DATA = "/home/ubuntu/traffic/Data"
REMOTE_DIR = f"{REMOTE_DATA}/mqtt/{RING1.name}"
REMOTE_ARCHIVE = f"{REMOTE_DATA}/archive"

# 이미 확인한 서버와 키로만 접속한다.
SSH_OPTIONS = [
    "-o", "BatchMode=yes",
    "-o", "StrictHostKeyChecking=yes",
    "-o", "UpdateHostKeys=no",
    "-o", "ConnectTimeout=10"
]


def run_remote(arguments, folder=None, *, timeout=600):
    # 수동 백업과 예약 작업 모두 대화창 없이 실행하고 서버 오류를 로그에 남긴다.
    try:
        return subprocess.run(
            arguments, cwd=folder, check=True, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.CalledProcessError as error:
        raise OSError((error.stderr or "").strip() or f"{arguments[0]} 실패") from error


def archive_inventory():
    # 실제 압축본을 받기 전에 크기와 검증 목록의 SHA-256만 한 번에 조회한다.
    command = (
        f"cd {REMOTE_ARCHIVE} && "
        rf"find . -type f -name {ARCHIVE} -printf '%s %p\n' && "
        f"find . -type f -name {MANIFEST} -exec sha256sum -- {{}} +"
    )
    result = run_remote(["ssh", *SSH_OPTIONS, SERVER, command])
    index = {}
    for line in result.stdout.splitlines():
        value, path = line.split(maxsplit=1)
        index[path] = value
    return index


def download_bundle(source, day, folder):
    # 압축본과 검증 목록은 한 쌍으로 임시 폴더에 받는다.
    remote = f"{SERVER}:{REMOTE_ARCHIVE}/{source}/{day}"
    run_remote(["scp", *SSH_OPTIONS, f"{remote}/{MANIFEST}", f"{remote}/{ARCHIVE}", "."], folder)


def publish_file(candidate, destination):
    # 같은 디스크의 임시 파일을 확정한다. 기존 파일을 교체하지 않는다.
    if os.name == "nt":
        candidate.rename(destination)
    else:
        os.link(candidate, destination)


def server_hashes(day, expected):
    # 서버 안에서 해시를 계산하면 원본을 전송하기 전에 목록을 확인할 수 있다.
    command = f"cd {REMOTE_DIR} && sha256sum -- {RING1.prefix}_*_{day}.jsonl"
    # *SSH_OPTIONS는 옵션 목록을 각각의 인자로 펼친다. 명령이 실패하면 여기서 중단한다.
    result = run_remote(["ssh", *SSH_OPTIONS, SERVER, command], timeout=120)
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
    # 글자나 줄바꿈을 변환하지 않도록 원본 바이트 그대로 비교한다.
    file_state(path)
    if archive_digest(path) != expected_hash:
        raise ValueError(f"SHA-256 불일치 | 덮어쓰지 않고 중단 | {path.name}")


def download_missing(day, hashes, check_only, directory):
    # 기존 파일을 먼저 검사한다. 다른 내용이 있으면 그대로 보존하고 멈춘다.
    missing = []
    for name in sorted(hashes):
        path = directory / name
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

    # 모두 없으면 한 번에 받고, 일부만 없으면 그 이름만 요청한다.
    sources = [f"{SERVER}:{REMOTE_DIR}/{name}" for name in missing]
    if len(missing) == len(hashes):
        sources = [f"{SERVER}:{REMOTE_DIR}/{RING1.prefix}_*_{day}.jsonl"]

    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory, prefix=".download-") as folder:
        staging = Path(folder)
        # cwd로 정한 임시 폴더가 복사 명령의 도착지인 현재 폴더(.)가 된다.
        run_remote(["scp", *SSH_OPTIONS, *sources, "."], staging)
        if {path.name for path in staging.iterdir()} != set(missing):
            raise ValueError("전송된 파일 목록과 요청한 목록이 다릅니다.")
        for name in missing:
            check_file(staging / name, hashes[name])
        # 대상이 이미 있으면 교체하지 않고 실패하므로 기존 파일을 보존할 수 있다.
        for name in missing:
            publish_file(staging / name, directory / name)
    logging.info("새로 받은 원본 %d개 | 해시 일치", len(missing))
