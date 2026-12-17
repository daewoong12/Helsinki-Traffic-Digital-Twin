"""교통·기상의 MQTT 연결을 재사용하되 각 서비스는 별도의 프로세스로 유지한다."""
import json
import sys
from datetime import datetime, timezone
from uuid import uuid4

import paho.mqtt.client as mqtt

from Config.settings import DATA, RING1, ROAD_WEATHER
from Storage.writer import append_observation


class StationCollector:
    def __init__(self, source, stations, directory):
        self.source = source
        self.stations = set(stations)
        self.directory = directory
        # +는 지점 아래 모든 센서를 뜻한다. 재접속 시 같은 목록으로 다시 구독한다.
        self.subscriptions = [(f"{source.topic}/{number}/+", 0) for number in sorted(self.stations)]
        # Digitraffic 권장 방식으로 관측이 뜸할 때도 연결에 수신 트래픽을 유지한다.
        if source.status_topic:
            self.subscriptions.append((source.status_topic, 0))
        self.reported = set()

    def on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            raise ConnectionError(f"연결 거부 | {reason_code}")
        # 재연결한 뒤에도 상태 알림을 처음 받았을 때 한 번만 기록한다.
        self.reported.discard(self.source.status_topic)
        result, _ = client.subscribe(self.subscriptions)
        if result != mqtt.MQTT_ERR_SUCCESS:
            raise ConnectionError(f"구독 요청 실패 | {result}")
        print("구독 요청", len(self.stations), flush=True)

    def on_subscribe(self, client, userdata, mid, reason_codes, properties):
        if not reason_codes or len(reason_codes) != len(self.subscriptions) or any(
            code.is_failure for code in reason_codes
        ):
            raise ConnectionError(f"구독 결과 확인 필요 | {reason_codes}")
        extra = " + 상태 알림" if self.source.status_topic else ""
        print(f"구독 승인 {len(self.stations)}곳{extra} | 수신 대기", flush=True)

    def save(self, message, received_at):
        """토픽과 본문을 검사하고 저장한다. 수신 시각을 인자로 받아 자정 경계도 재현한다."""
        prefix, station, sensor = message.topic.split("/")
        if (prefix != self.source.topic or station not in self.stations
                or not sensor.isascii() or not sensor.isdecimal()):
            raise ValueError("토픽 확인 필요")
        data = json.loads(message.payload.decode("utf-8"))
        if not isinstance(data, dict) or "value" not in data:
            raise ValueError("측정값 항목 누락")
        if type(data.get("time")) not in (int, float):
            raise ValueError("원천 시각 확인 필요")
        # 교통은 수치와 null을 받는다. 기상은 원래 제공된 센서 값 형식을 유지한다.
        if self.source == RING1 and type(data["value"]) not in (int, float, type(None)):
            raise ValueError("교통 측정값 형식 오류")

        record = {}
        if self.source == ROAD_WEATHER:
            record["source"] = "Fintraffic / Digitraffic"
        record.update({
            "received_at": received_at.astimezone(timezone.utc).isoformat(),
            self.source.station_field: int(station),
            "sensor_id": int(sensor),
            "topic": message.topic,
            "retained": message.retain,
            "qos": message.qos,
            "data": data,
        })
        append_observation(self.directory, self.source, record, received_at)
        return station, sensor, data

    def on_message(self, client, userdata, message):
        # 상태 알림에는 관측소와 센서가 없다. 원본 저장과 수신 통계에서 제외한다.
        if message.topic == self.source.status_topic:
            if message.topic not in self.reported:
                print("상태 알림 수신 |", message.topic, flush=True)
                self.reported.add(message.topic)
            return
        try:
            station, sensor, data = self.save(message, datetime.now(timezone.utc))
        except (ValueError, TypeError) as error:
            # 형식 오류만 건너뛴다. 디스크 쓰기 실패는 서비스에서 확인할 수 있게 전달한다.
            print("형식 오류 |", message.topic, error, flush=True)
            return
        if self.source == RING1:
            print("SAVED:", message.topic, data["value"], flush=True)
        elif station not in self.reported or sensor == "1":
            print("저장 |", message.topic, data, flush=True)
            self.reported.add(station)

    @staticmethod
    def on_disconnect(client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            print("연결 끊김 | 재접속 대기 |", reason_code, flush=True)

    def run(self):
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"tt-{self.source.prefix}-{uuid4().hex[:12]}",
            protocol=mqtt.MQTTv311,
            transport="websockets",
        )
        # 기존 교통·기상 연결 옵션을 동일하게 유지한다.
        headers = {"Digitraffic-User": "TrafficTwin/RoadWeather 1.0"} if self.source == ROAD_WEATHER else None
        client.ws_set_options(path="/mqtt", headers=headers)
        client.tls_set()
        client.connect_timeout = 15
        client.reconnect_delay_set(min_delay=1, max_delay=60)
        client.on_connect = self.on_connect
        client.on_subscribe = self.on_subscribe
        client.on_message = self.on_message
        client.on_disconnect = self.on_disconnect
        print("저장 폴더 |", self.directory, flush=True)
        try:
            client.connect("tie.digitraffic.fi", 443, keepalive=60)
            client.loop_forever()
        except KeyboardInterrupt:
            print("STOPPED", flush=True)
        finally:
            client.disconnect()


def run_collector(source, stations, check_config=False):
    directory = DATA / "mqtt" / source.name
    collector = StationCollector(source, stations, directory)
    if check_config:
        # 설정 검사는 원본 파일·잠금 파일·MQTT 연결을 만들지 않는다.
        print(f"{source.name} | {len(collector.stations)}곳 | {source.topic} | {directory}")
        return 0

    if not sys.platform.startswith("linux"):
        raise SystemExit("실시간 수집은 EC2 Linux에서 실행하세요. 로컬 설정 확인은 --check-config를 사용하세요.")
    import fcntl

    # 자료별로 한 프로세스만 기록한다. systemd는 중복 실행 코드 75를 재시작하지 않는다.
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".collector.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(f"{source.name} 수집기가 이미 실행 중입니다.", flush=True)
            return 75
        collector.run()
    return 0
