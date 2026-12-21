"""EC2에서 추가 이력과 날짜별 전체 사본을 구분하고, 복구 검증 후 확정한다."""
import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import tarfile
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from Config.settings import DATABASE_FILES, GAP_SOURCE, ROAD_WEATHER
from Storage.archive import ARCHIVE, MANIFEST, archive_digest, file_state, staging_directory, write_tar

INITIAL = "initial"
# 수집기가 발급한 정수 키 순서로 이어 받는다. 예보와 해당 지점 값은 반드시 함께 이동한다.
TABLES = {
    "helsinki_calendar": {"history": "sequence"},
    "fmi_forecast": {"forecast_runs": "run_id", "forecast_values": "run_id,station_id,valid_at"},
}


def read_only(path):
    file_state(path)
    database = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    database.execute("PRAGMA query_only=ON")
    return database


def check_integrity(database):
    if database.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise ValueError("SQLite 파일 무결성 오류")
    if database.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("연결된 원본 행 누락")


def require_space(directory, needed):
    if shutil.disk_usage(directory).free < needed:
        raise OSError(f"SQLite 임시 공간 부족 | 최소 {needed:,}바이트")


def row_digest(rows):
    # SQLite 파일 배치가 달라져도 각 열의 자료형, 값, 순서가 모두 같아야 복구 성공이다.
    digest = hashlib.sha256()
    count = 0
    for row in rows:
        count += 1
        for value in row:
            raw = value if isinstance(value, bytes) else str(value).encode("utf-8")
            digest.update(type(value).__name__.encode("ascii") + len(raw).to_bytes(8, "big"))
            digest.update(raw)
    return {"rows": count, "sha256": digest.hexdigest()}


def table_state(database, source, *, after=0, through=None):
    if source == GAP_SOURCE:
        # 행 수가 같더라도 늦은 MQTT 수신으로 status가 바뀌면 비교값이 달라진다.
        rows = database.execute("SELECT * FROM gaps ORDER BY station, sensor, measured")
        return {"gaps": row_digest(rows)}

    result = {}
    for table, ordering in TABLES[source].items():
        key = ordering.split(",")[0]
        query = f"SELECT * FROM {table} WHERE {key}>?"
        args = [after]
        if through is not None:
            query += f" AND {key}<=?"
            args.append(through)
        result[table] = row_digest(database.execute(query + f" ORDER BY {ordering}", args))
    return result


def high_key(database, source, before=None):
    table = next(iter(TABLES[source]))
    key = TABLES[source][table]
    query = f"SELECT COALESCE(MAX({key}),0) FROM {table}"
    if before is None:
        return database.execute(query).fetchone()[0]
    # 수신 시각은 수집기에서 UTC ISO 형식으로 쓴다. 자정 이후 행은 다음 묶음에 남긴다.
    limit = before.isoformat()
    last = database.execute(query + " WHERE received_at < ?", (limit,)).fetchone()[0]
    if database.execute(
        f"SELECT 1 FROM {table} WHERE {key}<=? AND received_at>=? LIMIT 1", (last, limit)
    ).fetchone():
        raise ValueError("수신 날짜와 저장 순서가 맞지 않습니다.")
    return last


def progress_state(database, source):
    if source == "helsinki_calendar":
        return dict(database.execute("SELECT name,checked_at FROM progress"))
    return {}


def schema_digest(database):
    rows = database.execute("SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY type,name")
    return row_digest(rows)["sha256"]


def database_state(database, source):
    check_integrity(database)
    return {
        "last_id": 0 if source == GAP_SOURCE else high_key(database, source),
        "schema": schema_digest(database),
        "tables": table_state(database, source),
        "progress": progress_state(database, source),
    }


def read_bundle(bundle, source, period, previous=None, *, standalone=False):
    # 이전 목록의 해시까지 연결해 중간 날짜 누락이나 다른 서버의 묶음 혼입을 거절한다.
    if bundle.is_symlink() or {file.name for file in bundle.iterdir()} != {ARCHIVE, MANIFEST}:
        raise ValueError(f"SQLite 압축 파일 구성 오류 | {bundle}")
    file_state(bundle / MANIFEST)
    size = file_state(bundle / ARCHIVE)[0]
    item = json.loads((bundle / MANIFEST).read_bytes())
    if not isinstance(item, dict) or item.get("version") != 4 or (
        item["source"], item["period"], item["file"]
    ) != (source, period, DATABASE_FILES[source]):
        raise ValueError(f"SQLite 백업 종류·날짜 불일치 | {bundle}")
    if item["archive_bytes"] != size or type(item["bytes"]) is not int or item["bytes"] <= 0:
        raise ValueError(f"SQLite 백업 크기 오류 | {bundle}")
    if archive_digest(bundle / ARCHIVE) != item["archive_sha256"]:
        raise ValueError(f"SQLite 압축본 해시 불일치 | {bundle}")
    if source == GAP_SOURCE or period == INITIAL:
        # 기상 보완은 한 날짜만으로 복구할 수 있어 이전 사본에 의존하지 않는다.
        if source == GAP_SOURCE and (
            item["first_day"] != period or item["state"]["last_id"] != 0
        ):
            raise ValueError("기상 보완 전체 사본의 날짜 또는 상태가 다릅니다.")
        if previous or item["previous"] is not None or item["after_id"] != 0:
            raise ValueError("최초 사본 연결 오류")
        date.fromisoformat(item["first_day"])
    elif not standalone:
        if not previous or item["previous"] != previous["digest"] or (
            item["after_id"] != previous["state"]["last_id"]
            or item["state"]["last_id"] < item["after_id"]
            or item["state"]["schema"] != previous["state"]["schema"]
            or item["first_day"] != previous["first_day"]
        ):
            raise ValueError(f"이전 SQLite 검증 목록과 불일치 | {bundle}")
    item["digest"] = archive_digest(bundle / MANIFEST)
    return item


def unpack(bundle, item, directory):
    # tar 안에서 허용한 SQLite 한 파일만 직접 쓴다. 원문 해시와 압축 파일 해시를 각각 검사한다.
    archive = bundle / ARCHIVE
    if archive_digest(archive) != item["archive_sha256"]:
        raise ValueError(f"압축본 해시 불일치 | {bundle}")
    target = directory / item["file"]
    require_space(directory, item["bytes"])
    with gzip.open(archive, "rb") as stream, tarfile.open(fileobj=stream, mode="r|") as packed:
        entry = packed.next()
        if not entry or not entry.isfile() or entry.name != target.name or entry.size != item["bytes"]:
            raise ValueError(f"잘못된 SQLite 압축 항목 | {bundle}")
        with packed.extractfile(entry) as reader, target.open("xb") as writer:
            shutil.copyfileobj(reader, writer)
        if packed.next() is not None:
            raise ValueError("SQLite 압축본에 추가 항목이 있습니다.")
        while stream.read(1024 * 1024):
            pass
    if target.stat().st_size != item["bytes"] or archive_digest(target) != item["sha256"]:
        raise ValueError(f"원본과 해제 파일 불일치 | {bundle}")
    return target


def verify_part(path, item):
    with closing(read_only(path)) as database:
        check_integrity(database)
        source = item["source"]
        if table_state(database, source) != item["part"] or (
            progress_state(database, source) != item["state"]["progress"]
        ):
            raise ValueError(f"SQLite 행 검증 오류 | {path}")
        if (source == GAP_SOURCE or item["period"] == INITIAL) and (
            item["part"] != item["state"]["tables"] or schema_digest(database) != item["state"]["schema"]
        ):
            raise ValueError("전체 사본의 스키마 또는 내용 불일치")


def verify_database_bundle(bundle):
    # 단건 검사는 파일 자체를 대조한다. 날짜 사이의 연결은 전체 복구 시 별도로 확인한다.
    source = bundle.parent.name
    item = read_bundle(bundle, source, bundle.name, standalone=True)
    with TemporaryDirectory(dir=bundle.parent) as directory:
        verify_part(unpack(bundle, item, Path(directory)), item)
    return {name: details["rows"] for name, details in item["part"].items()}


def make_delta(database, target, source, previous, day):
    # 어제까지 새로 들어온 이력만 별도 DB로 만든다. 예전 행이 수정·삭제됐다면 마감을 중지한다.
    prior = previous["state"]
    after = prior["last_id"]
    cutoff = day + timedelta(days=1)
    last = high_key(database, source, cutoff)
    if last < after or schema_digest(database) != prior["schema"] or (
        table_state(database, source, through=after) != prior["tables"]
    ):
        raise ValueError("이전 백업과 원본 이력 불일치. 원본과 기존 사본을 보존합니다.")
    progress = dict(prior["progress"])
    for name, stamp in progress_state(database, source).items():
        if datetime.fromisoformat(stamp).astimezone(UTC).date() < cutoff:
            progress[name] = stamp
    # ATTACH는 별도 임시 파일을 같은 SQL문에서 읽고 쓸 수 있게 한다. 운영 DB는 건드리지 않는다.
    database.execute("ATTACH DATABASE ? AS part", (str(target),))
    try:
        with database:
            for table, ordering in TABLES[source].items():
                key = ordering.split(",")[0]
                database.execute(
                    f"CREATE TABLE part.{table} AS SELECT * FROM main.{table} "
                    f"WHERE {key}>? AND {key}<=?", (after, last)
                )
            if source == "helsinki_calendar":
                database.execute("CREATE TABLE part.progress(name TEXT PRIMARY KEY, checked_at TEXT)")
                database.executemany("INSERT INTO part.progress VALUES (?,?)", progress.items())
    finally:
        database.execute("DETACH DATABASE part")
    return {
        "last_id": last, "schema": prior["schema"], "progress": progress,
        "tables": table_state(database, source, through=last),
    }, table_state(database, source, after=after, through=last)


def publish(bundle, source, period, path, state, part, previous, first_day):
    size = path.stat().st_size
    with staging_directory(bundle, size * 2 + 1024 * 1024) as staging:
        archive = staging / ARCHIVE
        write_tar(archive, {DATABASE_FILES[source]: path})
        item = {
            "version": 4, "source": source, "period": period, "first_day": first_day.isoformat(),
            "created_at": datetime.now(UTC).isoformat(),
            "previous": previous["digest"] if previous else None,
            "after_id": previous["state"]["last_id"] if previous else 0,
            "state": state, "part": part, "file": DATABASE_FILES[source],
            "bytes": size, "sha256": archive_digest(path),
            "archive_bytes": archive.stat().st_size, "archive_sha256": archive_digest(archive),
        }
        (staging / MANIFEST).write_text(json.dumps(item, indent=2, sort_keys=True), encoding="utf-8")
        checked = read_bundle(staging, source, period, previous)
        with TemporaryDirectory(dir=staging.parent) as folder:
            verify_part(unpack(staging, checked, Path(folder)), checked)
    print(f"SQLite 압축 완료 | {source} | {period} | {size:,} → {item['archive_bytes']:,}바이트")
    return checked


def archive_gap_snapshot(data_dir, today):
    """누락 검사기의 DB를 건드리지 않고 UTC 생성일별 첫 사본만 확정한다."""
    filename = DATABASE_FILES[GAP_SOURCE]
    original = data_dir / "history" / ROAD_WEATHER.name / filename
    period = today.isoformat()
    bundle = data_dir / "archive" / GAP_SOURCE / period
    size = file_state(original)[0]
    bundle.parent.mkdir(parents=True, exist_ok=True)

    if os.path.lexists(bundle):
        verify_database_bundle(bundle)
        print(f"기상 보완 사본 재사용 | {period}")
        return 0

    require_space(bundle.parent, size * 4 + 8 * 1024 * 1024)
    with TemporaryDirectory(dir=bundle.parent, prefix=".snapshot-") as folder:
        snapshot = Path(folder) / filename
        # 운영 DB를 파일 복사하는 대신 SQLite가 확정된 행을 일관되게 읽도록 한다.
        with closing(read_only(original)) as live, closing(sqlite3.connect(snapshot)) as copy:
            live.backup(copy, pages=512, sleep=0.1)
            state = database_state(copy, GAP_SOURCE)
        publish(bundle, GAP_SOURCE, period, snapshot, state, state["tables"], None, today)
    return 1


def archive_database(data_dir, source, today):
    if source == GAP_SOURCE:
        return archive_gap_snapshot(data_dir, today)

    # 첫 실행에는 지금까지 커밋된 전체를 한 번만 보존한다. 이후에는 마감일의 행만 추가한다.
    original = data_dir / "history" / source / DATABASE_FILES[source]
    directory = data_dir / "archive" / source
    directory.mkdir(parents=True, exist_ok=True)
    size = file_state(original)[0]
    base = directory / INITIAL
    previous = None
    day = today
    if os.path.lexists(base):
        previous = read_bundle(base, source, INITIAL)
        day = date.fromisoformat(previous["first_day"])
        if day > today:
            raise ValueError("최초 SQLite 사본의 날짜가 현재보다 늦습니다.")
    first_day = day
    # 정상적으로 이어진 묶음은 재생성하지 않는다. 중간 날짜의 검증 목록이 사라지면 중단한다.
    while day < today and (directory / str(day)).exists():
        previous = read_bundle(directory / str(day), source, str(day), previous)
        day += timedelta(days=1)
    if any(path.name >= day.isoformat() for path in directory.glob("????-??-??")):
        raise ValueError(f"중간 마감일 누락 또는 미래 백업 | {source} | {day}")
    if previous and day == today:
        print(f"SQLite 재사용 | {source} | {previous['period']}")
        return 0
    require_space(directory, size * 4 + 8 * 1024 * 1024)
    created = 0
    with TemporaryDirectory(dir=directory, prefix=".snapshot-") as folder:
        snapshot = Path(folder) / "snapshot.sqlite3"
        # SQLite가 읽기 가능한 일관된 사본을 만든다. 이후 검사는 모두 임시 사본에만 수행한다.
        with closing(read_only(original)) as live, closing(sqlite3.connect(snapshot)) as copy:
            live.backup(copy, pages=512, sleep=0.1)
        with closing(sqlite3.connect(snapshot)) as database:
            check_integrity(database)
            if not previous:
                state = database_state(database, source)
                if not state["last_id"] or not all(table["rows"] for table in state["tables"].values()):
                    raise ValueError("최초 원본 데이터가 비었습니다.")
                if source == "helsinki_calendar" and not {"last", "full"} <= state["progress"].keys():
                    raise ValueError("완료된 최초 행사 조회가 없습니다.")
                publish(base, source, INITIAL, snapshot, state, state["tables"], None, first_day)
                return 1
            while day < today:
                with TemporaryDirectory(dir=folder) as delta_folder:
                    delta = Path(delta_folder) / DATABASE_FILES[source]
                    state, part = make_delta(database, delta, source, previous, day)
                    previous = publish(directory / str(day), source, str(day), delta,
                                       state, part, previous, first_day)
                created += 1
                day += timedelta(days=1)
    return created
