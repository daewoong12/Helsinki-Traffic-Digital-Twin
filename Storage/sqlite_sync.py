"""검증된 SQLite 기본 사본과 이후 UTC 마감분을 PC의 단일 조회 DB에 복구한다."""
import logging
import os
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from Config.settings import DATABASE_FILES
from Storage.archive import ARCHIVE, MANIFEST, RAW_FOLDER, file_state, staging_directory
from Storage.sqlite_archive import (
    INITIAL, TABLES, database_state, read_bundle, read_only, require_space, unpack, verify_part,
)
from Storage.sync import check_file, download_bundle, publish_file


def obtain(directory, source, period, previous, inventory):
    # inventory가 없으면 네트워크 없이 로컬의 압축본만 사용한다.
    bundle = directory / period
    if inventory is None:
        item = read_bundle(bundle, source, period, previous)
        return item, 0

    key = f"./{source}/{period}"
    digest = inventory[f"{key}/{MANIFEST}"]
    size = int(inventory[f"{key}/{ARCHIVE}"])
    if os.path.lexists(bundle):
        check_file(bundle / MANIFEST, digest)
        item = read_bundle(bundle, source, period, previous)
        if item["archive_bytes"] != size:
            raise ValueError(f"EC2와 압축본 크기가 다릅니다. {bundle}")
        return item, 0

    with staging_directory(bundle, size) as staging:
        download_bundle(source, period, staging)
        check_file(staging / MANIFEST, digest)
        item = read_bundle(staging, source, period, previous)
        if item["archive_bytes"] != size:
            raise ValueError(f"전송 크기 불일치 | {bundle}")
        with TemporaryDirectory(dir=staging.parent) as folder:
            verify_part(unpack(staging, item, Path(folder)), item)
    logging.info("SQLite 다운로드 검증 완료 | %s | %s", source, period)
    return item, 1


def restore_database(directory, destination, items):
    # 중단 후에는 이미 반영된 마지막 검증 지점부터 시작한다. 다른 내용의 로컬 DB는 덮어쓰지 않는다.
    source = items[0]["source"]
    destination.parent.mkdir(parents=True, exist_ok=True)
    if any(os.path.lexists(str(destination) + suffix) for suffix in ("-wal", "-shm", "-journal")):
        raise ValueError(f"PC 데이터베이스 사용 중 또는 복구 필요 | {destination}")
    exists = os.path.lexists(destination)
    position = 0
    if exists:
        before = file_state(destination)
        with closing(read_only(destination)) as current:
            state = database_state(current, source)
        matches = [index + 1 for index, item in enumerate(items) if item["state"] == state]
        if not matches:
            raise ValueError(f"PC 원본이 확인한 백업 내역과 다릅니다. 보존 후 중단 | {destination}")
        position = max(matches)
        if position == len(items):
            return 0

    # 새 DB는 임시 경로에서 전부 검증한 뒤 공개한다. 기존 DB는 한 묶음 단위로 확정한다.
    with TemporaryDirectory(dir=destination.parent, prefix=".restore-") as temporary:
        target = destination
        if not exists:
            target = unpack(directory / INITIAL, items[0], Path(temporary))
            verify_part(target, items[0])
            position = 1
        elif before != file_state(destination):
            raise ValueError("검사 도중 PC 원본이 바뀌었습니다.")

        with closing(sqlite3.connect(target.resolve().as_uri() + "?mode=rw", uri=True, timeout=15)) as database:
            database.execute("PRAGMA foreign_keys=ON")
            database.execute("PRAGMA trusted_schema=OFF")
            if not exists and database_state(database, source) != items[0]["state"]:
                raise ValueError("최초 SQLite 복구 불일치")
            for item in items[position:]:
                require_space(destination.parent, target.stat().st_size + 3 * item["bytes"])
                with TemporaryDirectory(dir=temporary) as folder:
                    part = unpack(directory / item["period"], item, Path(folder))
                    verify_part(part, item)
                    database.execute("ATTACH DATABASE ? AS part", (part.resolve().as_uri() + "?mode=ro",))
                    try:
                        # 내용 검증까지 한 트랜잭션이다. 검증 실패나 강제 중단 시 기존 상태로 되돌린다.
                        with database:
                            database.execute("BEGIN IMMEDIATE")
                            for table in TABLES[source]:
                                database.execute(f"INSERT INTO main.{table} SELECT * FROM part.{table}")
                            if source == "helsinki_calendar":
                                database.execute("""
                                    INSERT INTO main.progress SELECT * FROM part.progress WHERE true
                                    ON CONFLICT(name) DO UPDATE SET checked_at=excluded.checked_at
                                """)
                            if database_state(database, source) != item["state"]:
                                raise ValueError(f"SQLite 복구 결과 불일치 | {source} | {item['period']}")
                    finally:
                        database.execute("DETACH DATABASE part")
        if not exists:
            publish_file(target, destination)
    return len(items) - position if exists else len(items)


def database_bundles(data_dir, source, end=None, inventory=None):
    """로컬 검사 시에는 쓰기나 전송 없이 확인된 묶음을 순서대로 반환한다."""
    directory = data_dir / "archive" / source
    base, downloaded = obtain(directory, source, INITIAL, None, inventory)
    items = [base]
    day = date.fromisoformat(base["first_day"])
    if inventory is None:
        # 오프라인에서는 마지막 보유 날짜까지 모두 이어져 있어야 한다.
        days = [date.fromisoformat(folder.name) for folder in directory.glob("????-??-??")]
        end = max(days) + timedelta(days=1) if days else day
    while day < end:
        item, transferred = obtain(directory, source, day.isoformat(), items[-1], inventory)
        items.append(item)
        downloaded += transferred
        day += timedelta(days=1)
    return items, downloaded


def sync_database(data_dir, source, end, inventory):
    directory = data_dir / "archive" / source
    target = data_dir / RAW_FOLDER / source / DATABASE_FILES[source]
    items, downloaded = database_bundles(data_dir, source, end, inventory)
    restored = restore_database(directory, target, items)
    totals = {name: details["rows"] for name, details in items[-1]["state"]["tables"].items()}
    logging.info("SQLite 일치 | %s | 다운로드 %d | 복구 %d | %s | %s",
                 source, downloaded, restored, items[-1]["period"], totals)
    return downloaded, restored
