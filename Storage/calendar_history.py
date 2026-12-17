"""공개 행사·장소와 현지 달력의 판본과 최초 수신 시각을 보존한다."""
import hashlib
import json
import sqlite3

from Config.settings import DATA

DATABASE = DATA / "history" / "helsinki_calendar" / "calendar.sqlite3"


def comparable_event(event):
    # 하위 회차의 응답 순서에는 의미가 없다. 원래 JSON은 유지하고 비교할 때만 정렬한다.
    children = event.get("sub_events") or []
    return {**event, "sub_events": sorted(children, key=lambda child: child["@id"])}


def open_database():
    DATABASE.parent.mkdir(parents=True, exist_ok=True)
    database = sqlite3.connect(DATABASE)
    # 원본 이력은 누적하고 최신 조회는 식별자별 마지막으로 추가한 판본만 보여준다.
    database.executescript("""
        CREATE TABLE IF NOT EXISTS history (
            sequence INTEGER PRIMARY KEY,
            kind TEXT NOT NULL,
            item_id TEXT NOT NULL,
            version TEXT NOT NULL,
            received_at TEXT NOT NULL,
            source TEXT NOT NULL,
            payload TEXT NOT NULL,
            UNIQUE (kind, item_id, version)
        );
        CREATE TABLE IF NOT EXISTS progress (
            name TEXT PRIMARY KEY,
            checked_at TEXT NOT NULL
        );
        CREATE VIEW IF NOT EXISTS latest AS
        SELECT * FROM history WHERE sequence IN (
            SELECT MAX(sequence) FROM history GROUP BY kind, item_id
        );
    """)
    return database


def save_page(database, kind, rows, received, source):
    before = database.total_changes
    # 한 페이지를 하나의 트랜잭션으로 확정한다. 중단 뒤 같은 판본은 다시 쓰지 않는다.
    with database:
        for item in rows:
            if not isinstance(item.get("id"), str) or not item["id"].strip():
                raise ValueError("식별자 누락")

            # 장소의 행사 건수만 바뀌어도 장소 이력이 쌓이는 것을 방지한다.
            data = dict(item)
            if kind == "place":
                data.pop("n_events", None)
                data.pop("has_upcoming_events", None)
            if kind == "event" and len(data.get("sub_events") or []) > 1:
                # 이전 수집본의 순서가 달라도 판본과 최초 수신 시각을 보존한다.
                comparable = comparable_event(data)
                previous = database.execute(
                    "SELECT payload FROM history WHERE kind='event' AND item_id=?",
                    (item["id"],)
                )
                if any(comparable_event(json.loads(raw)) == comparable for (raw,) in previous):
                    continue
            payload = json.dumps(data, ensure_ascii=False, sort_keys=True,
                                 separators=(",", ":"), allow_nan=False)
            version = hashlib.sha256(payload.encode()).hexdigest()

            database.execute("""
                INSERT INTO history VALUES (NULL, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(kind, item_id, version) DO NOTHING
            """, (kind, item["id"], version, received, source, payload))
    return database.total_changes - before
