"""학원 PC에서만 확보했던 이력·지도·분석표를 검증한 뒤 없는 파일만 복구한다."""
import json
import logging
import os
import re
import shutil
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory

from Config.settings import MAP_FILE
from Storage.sync import REMOTE_DATA, SERVER, SSH_OPTIONS, check_file, publish_file, run_remote

# 날짜가 지나도 같은 자료를 읽도록 검증 목록의 내용 비교값(SHA-256)을 코드와 함께 고정한다.
SNAPSHOT_DATE = "2026-12-29"
REMOTE_SNAPSHOT = f"/home/ubuntu/traffic-setup/{SNAPSHOT_DATE}"
SNAPSHOT_HASH = "7783e9802c14f8ae363fa00f5a26a9a71cb20d9ea6e13562362e7a40c21c2e8c"


def download(remote, target, digest):
    # 임시 경로에만 받고, 검증에 실패한 파일은 실제 데이터 폴더로 옮기지 않는다.
    run_remote(["scp", *SSH_OPTIONS, "-q", f"{SERVER}:{remote}", str(target)])
    check_file(target, digest)


def read_snapshot(data):
    """기존 마감 백업의 목록과 추가 자료의 목록을 하나의 기준일로 묶는다."""
    with TemporaryDirectory(dir=data) as folder:
        summary = Path(folder) / "snapshot.json"
        catalog = Path(folder) / "catalog.json"
        download(f"{REMOTE_SNAPSHOT}/{summary.name}", summary, SNAPSHOT_HASH)
        snapshot = json.loads(summary.read_bytes())
        download(f"{REMOTE_SNAPSHOT}/{catalog.name}", catalog, snapshot["catalog_sha256"])
        history = json.loads(catalog.read_bytes())
    for document in (snapshot, history):
        if document["version"] != 1 or document["date"] != SNAPSHOT_DATE:
            raise ValueError("기준 자료의 형식 또는 날짜가 다릅니다.")
    return snapshot, history


def data_path(data, name):
    # 압축 파일의 경로를 그대로 풀지 않는다. 절대 경로, 상위 폴더, 링크를 모두 거절한다.
    parts = name.split("/")
    if (parts[0] not in {"geo", "history", "processed"}
            or not re.fullmatch(r"[a-zA-Z0-9_./-]+", name)
            or any(not part or part.endswith(".") for part in parts)):
        raise ValueError(f"허용하지 않는 복구 경로 | {name}")
    path = data
    for part in parts:
        path = path / part
        if path.is_symlink() or path.is_junction():
            raise ValueError(f"링크 경로는 사용할 수 없습니다 | {path}")
    return path


def extract_pack(archive, files, staging):
    """등록된 일반 파일만 한 개씩 읽고 크기와 내용을 모두 대조한다."""
    pending = set(files)
    with tarfile.open(archive, "r:*") as bundle:
        for member in bundle:
            if member.name not in pending or not member.isreg():
                raise ValueError(f"예상 밖 파일 또는 중복 항목 | {member.name}")
            size, digest = files[member.name]
            if member.size != size:
                raise ValueError(f"파일 크기 불일치 | {member.name}")
            target = data_path(staging, member.name)
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.extractfile(member) as source, target.open("xb") as output:
                shutil.copyfileobj(source, output)
            check_file(target, digest)
            pending.remove(member.name)
    if pending:
        raise ValueError(f"압축본에서 빠진 파일 | {sorted(pending)}")


def restore_pack(data, name, pack):
    # 전송이 중단되어도 일치하는 주차는 건너뛰고, 일부만 보유한 주차는 누락분만 추가한다.
    if not re.fullmatch(r"tms-\d{4}-\d{2}\.tar|weather-stations\.tar|tables\.tar\.gz", name):
        raise ValueError(f"알 수 없는 묶음 | {name}")
    missing = []
    for entry, (_, digest) in pack["files"].items():
        target = data_path(data, entry)
        if os.path.lexists(target):
            check_file(target, digest)
        else:
            missing.append(entry)
    if not missing:
        return 0
    needed = pack["size"] + sum(size for size, _ in pack["files"].values())
    if shutil.disk_usage(data).free < needed:
        raise OSError(f"임시 공간 부족 | {name} | 필요 {needed:,}바이트")
    logging.info("전송 중 | %s | 추가할 파일 %d개", name, len(missing))
    with TemporaryDirectory(dir=data, prefix=".setup-") as folder:
        staging = Path(folder)
        archive = staging / name
        download(f"{REMOTE_SNAPSHOT}/{name}", archive, pack["sha256"])
        extract_pack(archive, pack["files"], staging)
        for entry in missing:
            target = data_path(data, entry)
            target.parent.mkdir(parents=True, exist_ok=True)
            publish_file(staging / entry, target)
    return len(missing)


def restore_history(data, history):
    # 교통 지도는 수집 서버에 이미 있다. 기상 지도는 최초 조회 당시의 좌표를 보관했다.
    target = data_path(data, MAP_FILE.as_posix())
    added = 0
    if os.path.lexists(target):
        check_file(target, history["ring1_map"])
    else:
        with TemporaryDirectory(dir=data) as folder:
            candidate = Path(folder) / target.name
            download(f"{REMOTE_DATA}/{MAP_FILE.as_posix()}", candidate, history["ring1_map"])
            target.parent.mkdir(parents=True, exist_ok=True)
            publish_file(candidate, target)
            added += 1
    for name, pack in history["packs"].items():
        added += restore_pack(data, name, pack)
    return added
