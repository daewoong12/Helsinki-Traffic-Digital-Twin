"""기존 PC 백업에 필요한 SSH 원본 대조 및 누락 파일 전송. 읽기 전용으로 서버에 접근한다."""
import hashlib
import logging
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from Config.settings import RING1
from Storage.archive import archive_digest, file_state

# SSH 설정에 등록한 EC2 서버 별명
SERVER = "traffic-collector"

# EC2에서 실제 교통 데이터가 저장되는 폴더
REMOTE_DIR = f"/home/ubuntu/traffic/Data/mqtt/{RING1.name}"

# 이미 확인한 서버와 키로만 접속한다.
SSH_OPTIONS = [
    "-o", "BatchMode=yes",
    "-o", "StrictHostKeyChecking=yes",
    "-o", "UpdateHostKeys=no",
    "-o", "ConnectTimeout=10"
]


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
        subprocess.run(["scp", *SSH_OPTIONS, *sources, "."], cwd=staging, check=True, timeout=600)
        if {path.name for path in staging.iterdir()} != set(missing):
            raise ValueError("전송된 파일 목록과 요청한 목록이 다릅니다.")
        for name in missing:
            check_file(staging / name, hashes[name])
        # 대상이 이미 있으면 교체하지 않고 실패하므로 기존 파일을 보존할 수 있다.
        for name in missing:
            publish_file(staging / name, directory / name)
    logging.info("새로 받은 원본 %d개 | 해시 일치", len(missing))
