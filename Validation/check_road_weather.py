"""PC에서 직접 실행하면 날짜별 원본을, EC2 수집기의 --check에서는 실시간 원본을 검사한다."""
import json
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Collector.api_client import fetch_json
from Config.settings import DATA, ROAD_WEATHER


def live_data_path(station, received_at):
    # EC2의 최근 15분 점검은 마감된 PC 백업과 분리한다.
    return DATA / "mqtt" / ROAD_WEATHER.name / ROAD_WEATHER.filename(station, received_at.date())


def read_recent(station, now):
    # 초기 가동 상태를 확인하기 위해 최근 15분을 검사한다.
    start = now - timedelta(minutes=15)

    # UTC 자정 직후에는 전날과 오늘 파일을 모두 읽는다.
    paths = {
        live_data_path(station, start),
        live_data_path(station, now),
    }

    counts = Counter()
    latest = {}
    errors = 0

    for path in sorted(paths):
        if not path.is_file():
            continue

        # 메모리 사용량을 줄이기 위해 한 줄씩 읽는다.
        with path.open(encoding="utf-8") as source:

            for number, line in enumerate(source, 1):

                # 수집기가 작성 중인 마지막 줄은 다음 검사에서 읽는다.
                if not line.endswith("\n"):
                    continue

                try:
                    record = json.loads(line)

                    received = datetime.fromisoformat(
                        record["received_at"]
                    )

                    # 최근 15분 동안 수신한 자료만 검사한다.
                    if not start <= received <= now:
                        continue

                    sensor = record["sensor_id"]

                    # 파일명과 저장된 관측소 번호를 대조한다.
                    if record["weather_station_id"] != int(station):
                        raise ValueError("관측소 불일치")

                    if record["topic"] != f"{ROAD_WEATHER.topic}/{station}/{sensor}":
                        raise ValueError("토픽 불일치")

                    data = record["data"]

                    # 원천의 숫자 시각을 UTC 날짜로 변환한다.
                    origin = datetime.fromtimestamp(
                        data["time"],
                        timezone.utc,
                    )

                    # 보관 메시지와 오래된 원천 데이터는
                    # 실시간 갱신 판정에서 제외한다.
                    if record["retained"] or not start <= origin <= now:
                        continue

                    value = data["value"]

                    # 센서별 수신 건수를 누적한다.
                    counts[sensor] += 1

                    # 센서마다 가장 최근의 값을 기억한다.
                    if (
                        sensor not in latest
                        or origin >= latest[sensor][0]
                    ):
                        latest[sensor] = (origin, value)

                except (
                    KeyError,
                    TypeError,
                    ValueError,
                    OverflowError,
                    OSError,
                ) as error:

                    errors += 1

                    if errors <= 3:
                        print("검사 오류 |", path.name, number, error)

    return counts, latest, errors


def compare_sensors(station, actual, now):
    start = now - timedelta(minutes=15)

    try:
        _, current = fetch_json(f"weather/v2/stations/{station}/data", "RoadWeather 1.0")
        if (
            current["id"] != int(station)
            or not current["sensorValues"]
        ):
            raise ValueError("지점 또는 센서 목록 확인 필요")

        measured = {}

        # 센서 번호별 최근 측정 시각을 저장한다.
        for item in current["sensorValues"]:
            measured[item["id"]] = datetime.fromisoformat(
                item["measuredTime"]
            )

    except (
        requests.RequestException,
        ValueError,
        TypeError,
        KeyError,
    ) as error:

        print("  API 비교 불가 |", error)
        return False

    # 최근 갱신된 항목과 오래된 항목을 구분한다.
    recent = {
        number
        for number, time in measured.items()
        if start <= time <= now
    }

    older = {
        number
        for number, time in measured.items()
        if time < start
    }

    print("  최근 API 중 미수신", sorted(recent - actual))

    print(
        "  API에 과거 값만 있고 미수신",
        sorted(older - actual),
    )

    print(
        "  MQTT에만 있음",
        sorted(actual - set(measured)),
    )

    return bool(recent) and recent.issubset(actual)


def check_files(options, stations):
    now = datetime.now(timezone.utc)

    active = 0
    errors = 0
    matched = 0

    # 전체 기상 관측소를 하나씩 검사한다.
    for station, name in stations.items():

        counts, latest, problems = read_recent(station, now)

        errors += problems

        if counts:
            active += 1

        print(
            f"{station} {name} | "
            f"최근 {sum(counts.values())}건 | "
            f"센서 {len(counts)}종"
        )

        # 기본 화면에는 주요 센서만 표시한다.
        display = {1, 3, 27}

        # 전체 센서 옵션을 지정하면 수신한 모든 센서를 출력한다.
        if options.sensors:
            display.update(counts)

        for sensor in sorted(display):

            if sensor not in latest:
                print(f"  {sensor} | 최근 미수신")
                continue

            origin, value = latest[sensor]

            # 실제 숫자 0과 누락값을 구분한다.
            if value is None:
                value = "null"

            elif sensor in (27, 28) and value == 0:
                value = "0 (센서 이상)"

            print(
                f"  {sensor} | {counts[sensor]}건 | "
                f"{value} | {origin:%H:%M:%S} UTC"
            )

        # 공식 API 비교 옵션을 선택했을 때만 실행한다.
        if options.compare and compare_sensors(
            station,
            set(counts),
            now,
        ):
            matched += 1

    total = len(stations)

    print(
        f"최근 15분 수신 {active}/{total} | "
        f"파일 검사 오류 {errors}건"
    )

    if options.compare:
        print(f"최근 API 센서 모두 수신 {matched}/{total}")

        if matched != total:
            return 1

    return 0 if active == total and errors == 0 else 1


if __name__ == "__main__":
    from Validation.check_raw import main

    raise SystemExit(main(ROAD_WEATHER))
