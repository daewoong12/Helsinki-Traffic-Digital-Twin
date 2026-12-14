import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import paho.mqtt.client as mqtt

# 프로젝트 최상위 폴더와 데이터 저장 경로를 지정합니다.
project_root = Path(__file__).resolve().parents[1]
DATA_DIR = project_root / "Data" / "mqtt" / "ring1"

# PC에서 전송한 관측소 지도 파일을 읽습니다.
map_path = project_root / "Data" / "geo" / "ring1_stations.geojson"

with map_path.open(encoding="utf-8-sig") as map_file:
    station_map = json.load(map_file)

# 관측소 번호를 중복 없이 저장합니다.
station_ids = set()

for point in station_map["features"]:
    station_ids.add(str(point["properties"]["id"]))

# 관측소 목록이 정상적으로 준비됐는지 확인
if len(station_ids) != 10:
    raise ValueError(f"관측소 {len(station_ids)}곳 확인. 지도 파일을 확인하세요.")

# 각 관측소의 모든 센서를 구독
subscriptions = []

for station_id in sorted(station_ids):
    subscriptions.append((f"tms-v2/{station_id}/+", 0))


def on_connect(client, userdata, flags, reason_code, properties):
    if reason_code.is_failure:
        raise ConnectionError(f"MQTT connection failed: {reason_code}")
    result, _ = client.subscribe(subscriptions)
    if result != mqtt.MQTT_ERR_SUCCESS:
        raise ConnectionError(f"Subscribe request failed: {result}")
    print("구독 요청", len(subscriptions), flush=True)


def on_subscribe(client, userdata, mid, reason_codes, properties):
    if not reason_codes or any(code.is_failure for code in reason_codes):
        raise ConnectionError(f"Subscription rejected: {reason_codes}")
    print("SUBSCRIBED: waiting for traffic data", flush=True)


def on_message(client, userdata, message):
    try:
        prefix, station, sensor = message.topic.split("/")
        if prefix != "tms-v2" or station not in station_ids or not sensor.isdigit():
            raise ValueError("Unexpected topic")
        data = json.loads(message.payload.decode("utf-8"))
        if not isinstance(data, dict) or "value" not in data:
            raise ValueError("Missing sensor value")
        if type(data.get("time")) not in (int, float):
            raise ValueError("Missing or invalid measurement time")
        if type(data["value"]) not in (int, float, type(None)):
            raise ValueError("Invalid sensor value")
        now = datetime.now(timezone.utc)
        record = {
            "received_at": now.isoformat(),
            "station_id": int(station),
            "sensor_id": int(sensor),
            "topic": message.topic,
            "retained": message.retain,
            "qos": message.qos,
            "data": data,
        }
        line = json.dumps(record, ensure_ascii=False, allow_nan=False)
    except (UnicodeError, ValueError, TypeError) as error:
        print("SKIPPED:", message.topic, str(error), flush=True)
        return

    # 관측소별, 날짜별로 파일을 구분하여 저장
    path = DATA_DIR / f"tms_{station}_{now:%Y-%m-%d}.jsonl"
    with path.open("a", encoding="utf-8") as file:
        file.write(line + "\n")
    print("SAVED:", message.topic, data["value"], flush=True)


def on_disconnect(client, userdata, flags, reason_code, properties):
    if reason_code.is_failure:
        print("DISCONNECTED: reconnecting...", reason_code, flush=True)


def main():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=f"traffic-{uuid4().hex[:12]}",
        protocol=mqtt.MQTTv311,
        transport="websockets",
    )
    client.ws_set_options(path="/mqtt")
    client.tls_set()
    client.connect_timeout = 15
    client.reconnect_delay_set(min_delay=1, max_delay=60)
    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_message = on_message
    client.on_disconnect = on_disconnect

    # shortcut: foreground collector; add a service and retention before unattended use.
    print("SAVE DIRECTORY:", DATA_DIR, flush=True)
    try:
        client.connect("tie.digitraffic.fi", 443, keepalive=60)
        client.loop_forever()
    except KeyboardInterrupt:
        print("STOPPED", flush=True)
    finally:
        client.disconnect()


if __name__ == "__main__":
    main()