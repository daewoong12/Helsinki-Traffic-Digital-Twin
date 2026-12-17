"""헬싱키 행사·장소와 핀란드 달력을 수집하거나 저장 상태를 검사한다."""
import argparse
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import holidays

from Collector.linked_events import BASE, pages
from Storage.calendar_history import DATABASE, open_database, save_page

HELSINKI = ZoneInfo("Europe/Helsinki")
FIRST_DAY = date(2026, 12, 14)
TYPES = "General,Course,Volunteering"


def utc_text(moment):
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def calendar_rows(today):
    # 다음 해 말까지 만들고, 전후 하루의 휴일 여부도 계산한다.
    end = date(today.year + 2, 1, 1)
    names = holidays.country_holidays(
        "FI", years=range(FIRST_DAY.year, end.year + 1), language="fi"
    )
    eves = {"Jouluaatto", "Juhannusaatto"}

    # 전날 휴무는 직장에 따라 달라 공휴일과 별도 변수로 보관한다.
    def is_holiday(day):
        return day in names and names[day] not in eves

    day = FIRST_DAY
    while day < end:
        yield {
            "id": day.isoformat(),
            "weekday": day.isoweekday(),
            "weekend": day.isoweekday() >= 6,
            "name": names.get(day),
            "holiday": is_holiday(day),
            "special_eve": names.get(day) in eves,
            "before_holiday": is_holiday(day + timedelta(days=1)),
            "after_holiday": is_holiday(day - timedelta(days=1)),
        }
        day += timedelta(days=1)


def collect_referenced_places(database, place_ids):
    # 공개 장소 목록에서 삭제된 곳도 과거 행사에 남아 있다. 같은 장소는 한 번만 요청한다.
    listed = {f"{BASE}place/{identifier}/" for identifier in place_ids}
    references = database.execute("""
        SELECT MIN(item_id), json_extract(payload, '$.location."@id"') AS url
        FROM latest WHERE kind='event' GROUP BY url
    """)
    missing = {event: url for event, url in references if url and url not in listed}
    identifiers = list(missing)
    added = 0
    # 주소가 너무 길어지지 않도록 ID를 나눈다. 행사 자체는 확장한 응답으로 덮지 않는다.
    for index in range(0, len(identifiers), 40):
        filters = {"ids": ",".join(identifiers[index:index + 40]),
                   "include": "location", "event_type": TYPES}
        for rows, received, source, _ in pages("event", filters):
            places = []
            for event in rows:
                place = event.get("location") or {}
                # 참조가 바뀐 경우 옛 장소와 새 장소를 임의로 연결하지 않는다.
                if event["id"] in missing and place.get("@id") == missing[event["id"]]:
                    places.append(place)
                    del missing[event["id"]]
            added += save_page(database, "place", places, received, source)
    print("참조 장소", len(identifiers), "신규 버전", added, "미확인", len(missing))


def collect(database, force_full):
    started = datetime.now(UTC)
    today = started.astimezone(HELSINKI).date()
    state = dict(database.execute("SELECT name, checked_at FROM progress"))
    last = state.get("last")
    full = (force_full or not last or "full" not in state or
            started - datetime.fromisoformat(state["full"]) >= timedelta(days=7))

    count = save_page(database, "calendar", calendar_rows(today),
                      started.isoformat(), "holidays FI " + holidays.__version__)
    print("달력 신규", count, "|", "전체 조회" if full else "변경 조회")

    def download(kind, filters, known=None, *, required=False):
        added = total = 0
        identifiers = set()
        for number, (rows, received, url, count) in enumerate(pages(kind, filters), 1):
            # 지역·시간을 벗어난 수정은 이미 수집한 행사만 보존한다.
            if known is not None:
                rows = [item for item in rows if item["id"] in known]
            identifiers.update(item["id"] for item in rows)
            total += len(rows)
            added += save_page(database, kind, rows, received, url)
            if number % 10 == 0:
                print(kind, number, "페이지 완료 | 고유", len(identifiers), "| 저장", added)
        print(kind, "처리", total, "고유", len(identifiers), "신규 버전", added, "최종 조회 대상", count)
        if not total and required:
            raise ValueError(f"전체 조회 결과 확인 필요 | {kind}")
        return identifiers, count

    # 일반 행사·강좌·자원봉사를 포함한다. 미래 종료일은 제한하지 않는다.
    midnight = datetime.combine(FIRST_DAY, datetime.min.time(), HELSINKI)
    filters = {"division": "helsinki", "start": utc_text(midnight),
               "event_type": TYPES, "sort": "-last_modified_time"}
    # 최근 수정 순서로 읽고 변경분은 한 시간 겹친다. 전체 목록은 매주 대조한다.
    since = utc_text((datetime.fromisoformat(last) if last else started) - timedelta(hours=1))
    if not full:
        filters["last_modified_since"] = since
    event_ids, expected = download("event", filters, required=full)

    # 첫 전체 조회 도중 발표된 행사도 받는다. 이후에는 삭제·이전한 기존 ID도 추적한다.
    if full:
        updated, _ = download("event", {
            **filters, "last_modified_since": utc_text(started - timedelta(hours=1))
        })
        # 누락이 의심되는 전체 조회를 성공으로 확정하지 않는다. 다음 실행에서 재시도한다.
        if len(event_ids | updated) < expected:
            raise ValueError(f"행사 전체 조회 부족 | {len(event_ids | updated)} / {expected}")
    if last:
        known = {row[0] for row in database.execute(
            "SELECT DISTINCT item_id FROM history WHERE kind='event'"
        )}
        download("event", {"event_type": TYPES, "show_deleted": "true",
                           "last_modified_since": since}, known)

    # 장소 정보는 행사 수만큼 개별 요청하지 않고 한 번에 순회한다.
    place_ids, expected = download("place", {"division": "helsinki"}, required=True)
    if len(place_ids) < expected:
        raise ValueError(f"장소 전체 조회 부족 | {len(place_ids)} / {expected}")
    collect_referenced_places(database, place_ids)

    # 모든 조회가 끝난 경우에만 다음 조회의 기준점을 바꾼다.
    with database:
        for name in (["last", "full"] if full else ["last"]):
            database.execute("INSERT OR REPLACE INTO progress VALUES (?, ?)",
                             (name, started.isoformat()))
    print("수집 완료", DATABASE)


def check(database):
    result = database.execute("PRAGMA quick_check").fetchone()[0]
    if result != "ok":
        raise ValueError(result)
    for kind in ("event", "place", "calendar"):
        total, unique = database.execute(
            "SELECT COUNT(*), COUNT(DISTINCT item_id) FROM history WHERE kind=?",
            (kind,)
        ).fetchone()
        print(kind, "고유 ID", unique, "누적 버전", total)
    # 최신 장소 정보와 행사에 남은 과거 참조를 구분한다.
    deleted = database.execute("""
        SELECT COUNT(*) FROM latest WHERE kind='place' AND json_extract(payload,'$.deleted')=1
    """).fetchone()[0]
    unresolved = database.execute("""
        SELECT COUNT(*) FROM latest WHERE kind='event' AND
          COALESCE(json_extract(payload, '$.location."@id"'), '') NOT IN (
              SELECT json_extract(payload, '$."@id"') FROM latest WHERE kind='place'
              AND json_extract(payload, '$."@id"') IS NOT NULL
          )
    """).fetchone()[0]
    print("삭제 표시 장소", deleted, "| 장소 미연결 행사", unresolved)
    state = dict(database.execute("SELECT * FROM progress"))
    if "last" not in state:
        raise ValueError("끝까지 완료한 수집이 없습니다.")
    print("조회 기준", state)


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--full", action="store_true")
    args = parser.parse_args()

    # 사전 검사와 자동 실행이 동시에 쓰는 것을 막되 읽기 전용 검사는 허용한다.
    if args.check:
        with closing(sqlite3.connect(DATABASE.as_uri() + "?mode=ro", uri=True)) as database:
            check(database)
    else:
        if not sys.platform.startswith("linux"):
            parser.error("수집은 EC2 Linux에서 실행하세요. PC에서는 --help를 사용할 수 있습니다.")
        import fcntl
        DATABASE.parent.mkdir(parents=True, exist_ok=True)
        with (DATABASE.parent / "collect.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SystemExit("이미 달력 수집 중입니다.")
            with closing(open_database()) as database:
                collect(database, args.full)


if __name__ == "__main__":
    main()
