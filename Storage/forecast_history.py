"""모델 실행별 원본 응답과 지점·시각별 값을 한 트랜잭션에 저장한다."""
import gzip
import hashlib
import json
import sqlite3

from Config.settings import DATA

DATABASE = DATA / "history" / "fmi_forecast" / "forecast.sqlite3"


def open_database(path=DATABASE):
    path.parent.mkdir(parents=True, exist_ok=True)
    database = sqlite3.connect(path, timeout=20)
    database.execute("PRAGMA foreign_keys=ON")
    database.executescript("""
        CREATE TABLE IF NOT EXISTS forecast_runs (
            run_id INTEGER PRIMARY KEY, model TEXT NOT NULL, origin_at TEXT NOT NULL,
            result_at TEXT, received_at TEXT NOT NULL,
            first_valid TEXT NOT NULL, last_valid TEXT NOT NULL,
            stations TEXT NOT NULL, fields TEXT NOT NULL, url TEXT NOT NULL,
            version TEXT NOT NULL, raw_hash TEXT NOT NULL, raw_gzip BLOB NOT NULL,
            UNIQUE(model, origin_at, version)
        );
        CREATE TABLE IF NOT EXISTS forecast_values (
            run_id INTEGER NOT NULL REFERENCES forecast_runs(run_id),
            station_id INTEGER NOT NULL, valid_at TEXT NOT NULL, readings TEXT NOT NULL,
            PRIMARY KEY (run_id, station_id, valid_at)
        ) WITHOUT ROWID;
        CREATE VIEW IF NOT EXISTS forecasts AS
            SELECT model, origin_at, result_at, received_at, station_id, valid_at, readings, version
            FROM forecast_runs JOIN forecast_values USING(run_id);
    """)
    return database


def fingerprint(stations, records):
    # 조회 시각이나 원문 행 순서만 바뀌어도 같은 예보임을 판별할 수 있게 한다.
    content = json.dumps([stations, records], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(content.encode()).hexdigest()


def save_run(database, metadata, stations, fields, raw, records):
    # 같은 시각의 예보가 정정되면 새 판본으로 저장하고 과거 예보와 수신 시각을 유지한다.
    version = fingerprint(stations, records)
    with database:
        cursor = database.execute("""
            INSERT INTO forecast_runs
                (model, origin_at, result_at, received_at, first_valid, last_valid, stations,
                 fields, url, version, raw_hash, raw_gzip)
            VALUES (:model, :origin_at, :result_at, :received_at, :first_valid, :last_valid,
                    :stations, :fields, :url, :version, :raw_hash, :raw_gzip)
            ON CONFLICT(model, origin_at, version) DO NOTHING
        """, {**metadata, "stations": json.dumps(stations), "fields": json.dumps(fields),
              "version": version, "raw_hash": hashlib.sha256(raw).hexdigest(),
              "raw_gzip": gzip.compress(raw, compresslevel=5, mtime=0)})
        if not cursor.rowcount:
            return False
        database.executemany(
            "INSERT INTO forecast_values VALUES (?, ?, ?, ?)",
            ((cursor.lastrowid, *record) for record in records)
        )
    return True


def read_run(database, run_id):
    # 백업을 검증할 때 원래의 좌표와 항목을 사용한다. 현재 설정을 과거 판에 강요하지 않는다.
    database.row_factory = sqlite3.Row
    info = database.execute("SELECT * FROM forecast_runs WHERE run_id=?", (run_id,)).fetchone()
    raw = gzip.decompress(info["raw_gzip"])
    if hashlib.sha256(raw).hexdigest() != info["raw_hash"]:
        raise ValueError(f"원본 해시 불일치 | {run_id}")
    records = [tuple(row) for row in database.execute("""
        SELECT station_id, valid_at, readings FROM forecast_values
        WHERE run_id=? ORDER BY station_id, valid_at
    """, (run_id,))]
    stations = json.loads(info["stations"])
    if fingerprint(stations, records) != info["version"]:
        raise ValueError(f"예보 행 불일치 | {run_id}")
    return info, raw, stations, records
