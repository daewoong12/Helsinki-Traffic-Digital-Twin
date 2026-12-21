import argparse
import json
import math
import sqlite3

from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from Collector.api_client import fetch_json
from Config.settings import DATA, ROAD_WEATHER, load_stations


# MQTT와 API의 원천 시각 차이를 허용하는 범위
TOLERANCE = 120

# 누락된 데이터를 별도로 저장할 데이터베이스
DATABASE = DATA / "history" / ROAD_WEATHER.name / "gaps.sqlite3"

def read_mqtt(station, start, end, replay):
    # 센서 번호별로 시간과 측정값을 저장한다.
    records = defaultdict(set)

    earliest = start.timestamp() - TOLERANCE
    latest = end.timestamp() + TOLERANCE

    # UTC 날짜가 바뀌는 경우 이전 날짜 파일도 확인한다.
    day = (start - timedelta(seconds=TOLERANCE)).date()
    last_day = (end + timedelta(minutes=10)).date()

    while day <= last_day:

        # PC에서는 raw, EC2에서는 mqtt 경로를 사용한다.
        folder = DATA / ("raw" if replay else "mqtt") / ROAD_WEATHER.name

        if replay:
            folder = folder / str(day)

        path = folder / ROAD_WEATHER.filename(station, day)

        # 경로 오류를 전체 센서 누락으로 오인하지 않도록 한다.
        if not path.is_file():
            raise FileNotFoundError(f"원본 확인 필요 {path}")

        with path.open("rb") as source:
            for line in source:

                # 수집기가 작성 중인 마지막 줄은 다음에 검사한다.
                if not line.endswith(b"\n"):
                    continue

                record = json.loads(line)

                if str(record[ROAD_WEATHER.station_field]) != station:
                    raise ValueError("MQTT 관측소 불일치")

                # 이전에 브로커에 보관된 메시지는 제외한다.
                if record["retained"]:
                    continue

                data = record["data"]

                if earliest <= data["time"] <= latest:
                    records[record["sensor_id"]].add(
                        (data["time"], data["value"])
                    )

        day += timedelta(days=1)

    return records

def compare(station, payload, records, start, end):

    # API 데이터를 센서 번호와 측정 시각별로 분류한다.
    expected = defaultdict(set)

    if str(payload["id"]) != station:
        raise ValueError("API 관측소 불일치")

    for row in payload["sensorValues"]:

        if str(row["stationId"]) != station:
            raise ValueError("다른 관측소가 섞임")

        measured = datetime.fromisoformat(
            row["measuredTime"]
        ).astimezone(UTC)

        expected[row["id"], measured].add(row["value"])

    # API 측정값과 대응될 수 있는 MQTT 기록을 찾는다.
    candidates = {}

    # 하나의 MQTT 기록이 여러 측정값에 대응되는지 확인한다.
    uses = Counter()

    for key in expected:

        sensor, measured = key
        seconds = measured.timestamp()

        nearby = [
            item
            for item in records[sensor]
            if abs(item[0] - seconds) <= TOLERANCE
        ]

        candidates[key] = nearby

        uses.update(
            (sensor, item)
            for item in nearby
        )

    results = []

    for key, values in expected.items():

        sensor, measured = key

        if not start <= measured < end:
            continue

        nearby = candidates[key]

        # 같은 시각에 서로 다른 값이 있다면 자동 판정을 보류한다.
        value = next(iter(values)) if len(values) == 1 else None

        status = "review"

        # 실제 숫자만 보완 대상으로 사용한다.
        if type(value) in (int, float) and math.isfinite(value):

            if not nearby:
                status = "api_only"

            elif (
                len(nearby) == 1
                and uses[sensor, nearby[0]] == 1
                and nearby[0][1] == value
            ):
                status = "matched"

        results.append(
            (sensor, measured.isoformat(), value, status)
        )

    if not results:
        raise ValueError("API 이력 없음, 수신 여부 판정 불가")

    return results

def record_gaps(database, station, results, fetched, url):

    added = 0
    counts = Counter()

    # 정상 처리된 경우에만 변경 내용을 확정한다.
    with database:

        database.execute("""
            CREATE TABLE IF NOT EXISTS gaps (
                station TEXT,
                sensor INTEGER,
                measured TEXT,
                value REAL,
                fetched TEXT,
                url TEXT,
                status TEXT,

                PRIMARY KEY(station, sensor, measured)
            )
        """)

        for sensor, measured, value, status in results:

            key = (station, sensor, measured)

            # 이전에 보완한 데이터가 존재하는지 조회한다.
            previous = database.execute(
                """
                SELECT value, status
                FROM gaps
                WHERE station=? AND sensor=? AND measured=?
                """,
                key,
            ).fetchone()

            # 동일한 측정값이 나중에 변경되면 검토 대상으로 둔다.
            if previous and (
                previous[0] != value
                or previous[1] == "review"
            ):
                status = "review"

            counts[status] += 1

            if status == "review":
                print("확인 필요", station, sensor, measured)

            # 처음 발견한 누락 기록만 저장한다.
            if previous is None and status == "api_only":

                database.execute(
                    """
                    INSERT INTO gaps
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (*key, value, fetched, url, status),
                )

                added += 1

            # MQTT에 늦게 도착한 기록 등은 상태를 갱신한다.
            elif previous and previous[1] != status:

                database.execute(
                    """
                    UPDATE gaps
                    SET status=?
                    WHERE station=? AND sensor=? AND measured=?
                    """,
                    (status, *key),
                )

    print(
        station,
        "API", len(results),
        "일치", counts["matched"],
        "API만", counts["api_only"],
        "검토", counts["review"],
        "신규", added,
    )

def main():

    parser = argparse.ArgumentParser()

    mode = parser.add_mutually_exclusive_group()

    mode.add_argument("--replay", type=Path)
    mode.add_argument("--save", action="store_true")

    parser.add_argument(
        "--hours",
        type=int,
        default=2,
        choices=range(1, 24),
    )

    options = parser.parse_args()

    # 설정에 등록된 기상 관측소 전체를 가져온다.
    stations = load_stations(ROAD_WEATHER.name)

    if options.save:
        DATABASE.parent.mkdir(parents=True, exist_ok=True)

    # 저장 옵션이 없으면 메모리에서만 실행한다.
    database = sqlite3.connect(
        DATABASE if options.save else ":memory:"
    )

    # PC에 보관된 과거 데이터로 검사한다.
    if options.replay:

        saved = json.loads(options.replay.read_bytes())

        payload = saved["response"]

        station = str(payload["id"])

        if station not in stations:
            raise ValueError("설정에 없는 관측소")

        times = [
            datetime.fromisoformat(row["measuredTime"])
            for row in payload["sensorValues"]
        ]

        start = min(times)
        end = max(times) + timedelta(seconds=1)

        records = read_mqtt(station, start, end, True)

        results = compare(
            station, payload, records, start, end
        )

        # 같은 데이터를 두 번 넣어 중복 저장을 검사한다.
        for _ in range(2):

            record_gaps(
                database,
                station,
                results,
                saved["fetched_at"],
                saved["url"],
            )

        database.close()
        return 0

    # 아직 전달 중인 최근 데이터는 다음 검사에서 확인한다.
    end = datetime.now(UTC).replace(
        microsecond=0
    ) - timedelta(minutes=10)

    start = end - timedelta(hours=options.hours)

    # 검사 구간의 경계에 있는 기록도 비교할 수 있도록 한다.
    margin = timedelta(seconds=TOLERANCE)

    period = {
        "from": (start - margin).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "to": (end + margin).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }

    failures = 0

    for station in stations:

        try:
            # 관측소의 모든 센서 이력을 조회한다.
            url, payload = fetch_json(
                f"weather/v2/stations/{station}/data/history",
                "RoadWeatherGaps 1.0",
                params=period,
                timeout=30,
            )

            # 실제로 API 데이터를 확보한 시각을 보존한다.
            fetched = datetime.now(UTC).isoformat()

            records = read_mqtt(
                station, start, end, False
            )

            results = compare(
                station, payload, records, start, end
            )

            record_gaps(
                database,
                station,
                results,
                fetched,
                url,
            )

        except Exception as error:

            # 한 관측소가 실패해도 나머지 관측소는 검사한다.
            print("실패", station, error)

            failures += 1

    database.close()

    return int(failures > 0)


if __name__ == "__main__":
    raise SystemExit(main())