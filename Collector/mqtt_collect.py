import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import paho.mqtt.client as mqtt

STATION_ID = 23011
TOPIC = f"tms-v2/{STATION_ID}/#"
DATA_DIR = Path(__file__).resolve().parents[1] / "Data" / "mqtt"


def on_connect(client, userdata, flags, reason_code, properties):
    if reason_code.is_failure:
        raise ConnectionError(f"MQTT connection failed: {reason_code}")
    result, _ = client.subscribe(TOPIC, qos=0)
    if result != mqtt.MQTT_ERR_SUCCESS:
        raise ConnectionError(f"Subscribe request failed: {result}")
    print("CONNECTED:", TOPIC, flush=True)


def on_subscribe(client, userdata, mid, reason_codes, properties):
    if not reason_codes or any(code.is_failure for code in reason_codes):
        raise ConnectionError(f"Subscription rejected: {reason_codes}")
    print("SUBSCRIBED: waiting for traffic data", flush=True)


def on_message(client, userdata, message):
    try:
        prefix, station, sensor = message.topic.split("/")
        if prefix != "tms-v2" or station != str(STATION_ID) or not sensor.isdigit():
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
            "station_id": STATION_ID,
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

    path = DATA_DIR / f"tms_{STATION_ID}_{now:%Y-%m-%d}.jsonl"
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