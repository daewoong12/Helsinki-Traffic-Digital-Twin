import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import paho.mqtt.client as mqtt
import requests

# 앞의 세 곳은 Kehä I, 뒤의 두 곳은 주변 도로의 기상 지점이다.
STATIONS = {
    "1055": "Turvesuo",
    "1092": "Mestarintunneli",
    "1096": "Vallikallio",
    "1034": "Pirkkola",
    "1004": "Jakomäki",
}

# 프로젝트 최상위 경로를 찾는다.
ROOT = Path(__file__).resolve().parents[1]

# 기상 원본 데이터 저장 경로를 지정한다.
DATA_DIR = ROOT / "Data" / "mqtt" / "road_weather"

# Fintraffic에 요청을 보내는 프로그램 이름을 알려 준다.
HEADERS = {"Digitraffic-User": "TrafficTwin/RoadWeather 1.0"}

def data_path(station, received_at):
    # 매번 수신 시각으로 경로를 만들어 UTC 자정에 파일을 바꾼다.
    return DATA_DIR / f"weather_{station}_{received_at:%Y-%m-%d}.jsonl"

def on_connect(client, userdata, flags, reason_code, properties):
    # MQTT 연결 실패 여부를 확인한다.
    if reason_code.is_failure:
        raise ConnectionError(f"연결 거부 | {reason_code}")

    # 재연결 때도 5곳의 모든 센서를 다시 구독한다.
    subscriptions = []

    for station in STATIONS:
        subscriptions.append((f"weather-v2/{station}/+", 0))

    # 준비한 토픽 목록을 MQTT 서버에 전달한다.
    result, _ = client.subscribe(subscriptions)

    if result != mqtt.MQTT_ERR_SUCCESS:
        raise ConnectionError(f"구독 요청 실패 | {result}")

def on_subscribe(client, userdata, mid, reason_codes, properties):
    # 요청과 승인을 구분하고 일부 지점만 승인되는 경우도 확인한다.
    if (
        len(reason_codes) != len(STATIONS)
        or any(code.is_failure for code in reason_codes)
    ):
        raise ConnectionError(f"구독 결과 확인 필요 | {reason_codes}")

    print(
        f"구독 승인 {len(reason_codes)}곳 | 수신 대기",
        flush=True,
    )

def on_message(client, userdata, message):
    # EC2가 메시지를 받은 UTC 시각을 기록한다.
    received_at = datetime.now(timezone.utc)

    try:
        # 토픽에서 기상 관측소와 센서 번호를 분리한다.
        prefix, station, sensor = message.topic.split("/")

        # 수집 대상으로 지정한 관측소의 메시지인지 확인한다.
        if (
            prefix != "weather-v2"
            or station not in STATIONS
            or not sensor.isdecimal()
        ):
            raise ValueError("토픽 확인 필요")

        # 수신한 JSON 본문을 Python 딕셔너리로 변환한다.
        data = json.loads(message.payload.decode("utf-8"))

        # 측정값 항목이 존재하는지 확인한다.
        if not isinstance(data, dict) or "value" not in data:
            raise ValueError("측정값 항목 누락")

        # 원천 시각이 숫자로 들어왔는지 확인한다.
        if type(data.get("time")) not in (int, float):
            raise ValueError("원천 시각 확인 필요")

        # 0과 null을 구별하고 새 센서의 본문도 그대로 보존한다.
        record = {
            "source": "Fintraffic / Digitraffic",
            "received_at": received_at.isoformat(),
            "weather_station_id": int(station),
            "sensor_id": int(sensor),
            "topic": message.topic,
            "retained": message.retain,
            "qos": message.qos,
            "data": data,
        }

        # 파일에 기록할 JSON 문자열로 변환한다.
        line = json.dumps(
            record,
            ensure_ascii=False,
            allow_nan=False,
        )

    except (ValueError, TypeError) as error:
        # 잘못된 메시지는 오류를 표시하고 다음 메시지를 기다린다.
        print("형식 오류 |", message.topic, error, flush=True)
        return

    # 기존 파일의 마지막에 데이터 한 건을 추가한다.
    with data_path(station, received_at).open(
        "a", encoding="utf-8"
    ) as output:
        output.write(line + "\n")

    # 모든 센서를 저장한 뒤 첫 수신과 기온만 로그로 보여 준다.
    if station not in userdata or sensor == "1":
        print("저장 |", message.topic, data, flush=True)
        userdata.add(station)

def on_disconnect(client, userdata, flags, reason_code, properties):
    # 인터넷 연결이 비정상적으로 끊어지면 로그를 남긴다.
    if reason_code.is_failure:
        print(
            "연결 끊김 | 재접속 대기 |",
            reason_code,
            flush=True,
        )


def collect():
    # MQTT 통신을 담당하는 객체를 생성한다.
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=f"tt-weather-{uuid4().hex[:12]}",
        userdata=set(),
        protocol=mqtt.MQTTv311,
        transport="websockets",
    )

    # Fintraffic이 제공하는 MQTT 접속 경로를 지정한다.
    client.ws_set_options(
        path="/mqtt",
        headers=HEADERS,
    )

    # 암호화된 통신을 사용한다.
    client.tls_set()

    # 최초 연결 제한 시간과 재접속 간격을 설정한다.
    client.connect_timeout = 15
    client.reconnect_delay_set(min_delay=1, max_delay=60)

    # 상황별로 실행할 함수를 등록한다.
    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_message = on_message
    client.on_disconnect = on_disconnect

    print("저장 폴더 |", DATA_DIR, flush=True)

    try:
        # Fintraffic MQTT 서버에 연결한다.
        client.connect(
            "tie.digitraffic.fi",
            443,
            keepalive=60,
        )

        # 연결을 유지하면서 메시지를 계속 수신한다.
        client.loop_forever()

    finally:
        client.disconnect()

def read_recent(station, now):
    # 초기 가동 상태를 확인하기 위해 최근 15분을 검사한다.
    start = now - timedelta(minutes=15)

    # UTC 자정 직후에는 전날과 오늘 파일을 모두 읽는다.
    paths = {
        data_path(station, start),
        data_path(station, now),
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

                    if record["topic"] != f"weather-v2/{station}/{sensor}":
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
    # 공식 현재값 API 주소를 관측소별로 생성한다.
    url = (
        f"https://tie.digitraffic.fi/api/weather/v2/"
        f"stations/{station}/data"
    )

    start = now - timedelta(minutes=15)

    try:
        # 공식 API에 현재 센서 정보를 요청한다.
        response = requests.get(
            url,
            headers=HEADERS,
            timeout=15,
        )

        # HTTP 요청 실패 여부를 확인한다.
        response.raise_for_status()

        # 응답을 Python 딕셔너리로 변환한다.
        current = response.json()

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

def check_files(options):
    now = datetime.now(timezone.utc)

    active = 0
    errors = 0
    matched = 0

    # 전체 기상 관측소를 하나씩 검사한다.
    for station, name in STATIONS.items():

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

    total = len(STATIONS)

    print(
        f"최근 15분 수신 {active}/{total} | "
        f"파일 검사 오류 {errors}건"
    )

    if options.compare:
        print(f"최근 API 센서 모두 수신 {matched}/{total}")

        if matched != total:
            return 1

    return 0 if active == total and errors == 0 else 1


def main():
    # 명령어 실행 시 사용할 옵션을 정의한다.
    parser = argparse.ArgumentParser(
        description="도로 기상 수집과 점검"
    )

    parser.add_argument(
        "--check",
        action="store_true",
        help="최근 15분 파일 검사",
    )

    parser.add_argument(
        "--sensors",
        action="store_true",
        help="센서별 건수와 최근 값",
    )

    parser.add_argument(
        "--compare",
        action="store_true",
        help="현재 API 센서 목록과 비교",
    )

    options = parser.parse_args()

    # 검사할 때는 추가로 MQTT에 접속하지 않는다.
    if options.check or options.sensors or options.compare:
        return check_files(options)

    # 실시간 수집은 EC2 Linux에서 실행한다.
    if not sys.platform.startswith("linux"):
        parser.error("수집은 EC2 Linux에서 실행하세요.")

    import fcntl

    # 저장 폴더가 없으면 자동 생성한다.
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    # 동일한 저장 폴더에 두 수집기가 동시에 쓰는 것을 방지한다.
    with (DATA_DIR / ".collector.lock").open("a") as lock_file:

        try:
            fcntl.flock(
                lock_file,
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )

        except BlockingIOError:
            print("기상 수집기 실행 중. --check로 점검하세요.")
            return 75

        collect()

    return 0


# Python 파일을 직접 실행했을 때 프로그램을 시작한다.
if __name__ == "__main__":
    raise SystemExit(main())