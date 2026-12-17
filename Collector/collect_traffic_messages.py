"""헬싱키 주변 사고·돌발상황·공사의 이력을 보완하고 MQTT 변경 공지를 구독한다."""
import argparse
import base64
import gzip
import json
import logging
import sys
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from urllib.parse import quote
from uuid import uuid4

import paho.mqtt.client as mqtt
from requests import RequestException

from Collector.api_client import fetch_json
from Config.settings import DATA, MESSAGE_AREA, MESSAGE_ROADS, MESSAGE_TOPIC, MESSAGE_TYPES
from Storage.traffic_messages import MessageStore, message_type, utc_time, version_key


def fetch(path, params=None):
    url, body = fetch_json("traffic-message/v2/" + path, "TrafficMessages 1.0",
                           params=params, timeout=30)
    return url, body, datetime.now(UTC)


def recover(store, since, checked):
    # 두 목록의 적용 기간을 동일하게 지정한다. 기간 전에 발표된 장기 공사도 포함한다.
    until = datetime.now(UTC)
    params = {**MESSAGE_AREA, "from": f"{since}T00:00:00Z",
              "to": until.isoformat(timespec="milliseconds").replace("+00:00", "Z")}
    pending = set()
    for kind, endpoint in MESSAGE_TYPES.items():
        url, body, received = fetch(endpoint, params)
        features = body["features"]
        if not isinstance(features, list):
            raise ValueError(f"공지 목록 형식 확인 필요 | {endpoint}")
        added = 0
        for feature in features:
            if message_type(feature) != kind:
                raise ValueError(f"공지 종류 불일치 | {endpoint}")
            if store.save(feature, received, "history", url):
                added += 1
            key = version_key(feature)
            if key[1] > 1 and key not in checked:
                pending.add(key)
        print(f"{endpoint} | 조회 {len(features)} | 신규 {added}")

    # 버전 번호가 연속이라고 가정하지 않고 제공된 이력 전체를 확인한다.
    added = 0
    for key in sorted(pending):
        time.sleep(2)
        situation = quote(key[0], safe="")
        url, versions, received = fetch(f"messages/{situation}/history")
        if not isinstance(versions, list) or not versions:
            raise ValueError(f"이력 응답 확인 필요 | {key[0]}")
        for feature in versions:
            if version_key(feature)[0] != key[0]:
                raise ValueError(f"이력 사건 번호 불일치 | {key[0]}")
            if store.save(feature, received, "history", url):
                added += 1
        checked.add(key)

    store.completed(until)
    print(f"API 완료 | UTC {since} ~ {until.isoformat()} | 이력 추가 {added} | {store.summary()}")


def points(coordinates):
    # 단일 지점, 여러 도로 구간, 다각형의 좌표를 같은 방법으로 탐색한다.
    if coordinates and isinstance(coordinates[0], (int, float)):
        yield coordinates[:2]
    else:
        for part in coordinates:
            yield from points(part)


def in_scope(feature, store):
    info = feature["properties"]
    # 이미 확보한 사건은 위치가 바뀌거나 빠진 종료 공지도 보존한다.
    if info["situationId"] in store.known:
        return True
    for item in info.get("announcements") or []:
        address = (item.get("locationDetails") or {}).get("roadAddressLocation") or {}
        for end in ("primaryPoint", "secondaryPoint"):
            road = (address.get(end) or {}).get("roadAddress") or {}
            if str(road.get("road")) in MESSAGE_ROADS:
                return True

    # 실제 영향 도로는 분석 시 판정한다. 위치가 없거나 경계가 겹치면 후보로 남긴다.
    geometry = feature.get("geometry") or {}
    bounds = None
    for longitude, latitude in points(geometry.get("coordinates") or []):
        west, east, south, north = bounds or (longitude, longitude, latitude, latitude)
        bounds = (min(west, longitude), max(east, longitude),
                  min(south, latitude), max(north, latitude))
    if bounds is None:
        return True
    west, east, south, north = bounds
    return (west <= MESSAGE_AREA["xMax"] and east >= MESSAGE_AREA["xMin"]
            and south <= MESSAGE_AREA["yMax"] and north >= MESSAGE_AREA["yMin"])


def mqtt_client(store, failed):
    topics = [(f"{MESSAGE_TOPIC}/{kind}", 0) for kind in MESSAGE_TYPES]
    # 공지가 뜸할 때도 연결을 유지한다. 상태 토픽은 simple이 아닌 공지 최상위 경로에 있다.
    status_topic = MESSAGE_TOPIC.rsplit("/", 1)[0] + "/status"
    topics.append((status_topic, 0))
    reported = set()

    def connected(client, userdata, flags, reason, properties):
        reported.clear()
        if reason.is_failure or client.subscribe(topics)[0] != mqtt.MQTT_ERR_SUCCESS:
            logging.error("MQTT 연결 또는 구독 요청 실패 | %s", reason)
            failed.set()

    def subscribed(client, userdata, mid, codes, properties):
        if len(codes) != len(topics) or any(code.is_failure for code in codes):
            logging.error("MQTT 구독 실패 | %s", codes)
            failed.set()
        else:
            print("MQTT 구독 승인", len(MESSAGE_TYPES), "|", ", ".join(MESSAGE_TYPES),
                  "+ 상태 알림", status_topic)

    def receive(client, userdata, message):
        received = datetime.now(UTC)
        try:
            # 상태 알림은 공지와 형식이 다르다. 연결별 첫 수신만 기록하고 저장에서 제외한다.
            if message.topic == status_topic:
                if status_topic not in reported:
                    print("상태 알림 수신 |", status_topic)
                    reported.add(status_topic)
                return
            # 공지는 센서 JSON과 달리 Base64를 풀고 gzip 압축을 해제해야 한다.
            feature = json.loads(gzip.decompress(base64.b64decode(message.payload)))
            if message.topic != f"{MESSAGE_TOPIC}/{message_type(feature)}":
                raise ValueError("토픽과 본문 종류 불일치")
            relevant = in_scope(feature, store)
            if message.topic not in reported:
                print("MQTT 공지 수신 |", message.topic, "| 대상 후보", relevant)
                reported.add(message.topic)
            if relevant and store.save(feature, received, "mqtt", message.topic):
                print("MQTT 저장", version_key(feature)[:2])
        except Exception:
            # 수신 스레드의 실패가 메인 루프에서도 보이게 한다.
            logging.exception("MQTT 수신 처리 실패 | %s", message.topic)
            failed.set()

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id="tt-msg-" + uuid4().hex[:12], transport="websockets")
    client.ws_set_options(path="/mqtt", headers={"Digitraffic-User": "TrafficTwin/TrafficMessages 1.0"})
    client.tls_set()
    client.connect_timeout = 15
    client.on_connect = connected
    client.on_subscribe = subscribed
    client.on_message = receive
    client.on_connect_fail = lambda *_: print("MQTT 재접속 대기")
    client.on_disconnect = lambda client, data, flags, reason, props: print("MQTT 연결 종료 |", reason)
    client.reconnect_delay_set(15, 120)
    client.connect_async("tie.digitraffic.fi", 443, 60)
    return client


def resume_day(store, first_day):
    if not store.last_run.exists():
        return first_day
    last = utc_time(store.last_run.read_text(encoding="utf-8"))
    # 중단 기간이 길어도 마지막 성공 날짜 전날부터 겹쳐 읽는다.
    return max(first_day, last.date() - timedelta(days=1))


def listen(store, first_day):
    failed = Event()
    client = mqtt_client(store, failed)
    client.loop_start()
    checked = set()
    try:
        while not failed.is_set():
            try:
                recover(store, resume_day(store, first_day), checked)
            except RequestException:
                # 일시적인 API 장애 중에는 MQTT를 유지하고 마지막 성공 시각은 전진시키지 않는다.
                logging.exception("API 조회 실패 | 30분 뒤 재시도")
            failed.wait(1800)
        raise RuntimeError("MQTT 구독 또는 저장 오류")
    finally:
        client.disconnect()
        client.loop_stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="임시 폴더에서 API 수집 및 재검사")
    mode.add_argument("--once", action="store_true", help="EC2에 지정 기간을 한 번 저장")
    mode.add_argument("--live", action="store_true", help="EC2에서 MQTT 수신과 API 보완 반복")
    mode.add_argument("--verify", action="store_true", help="저장된 두 경로의 모든 버전·중복을 읽기 전용 검사")
    parser.add_argument("--since", type=date.fromisoformat, help="UTC 시작일 YYYY-MM-DD")
    args = parser.parse_args()
    if args.verify:
        if args.since:
            parser.error("--verify는 저장된 전체 날짜를 확인합니다.")
        store = MessageStore(DATA)
        if not store.seen:
            raise ValueError("저장된 공지가 없습니다.")
        print("저장 검사 통과 | 중복 0 |", store.summary())
        return
    if not args.since or args.since > datetime.now(UTC).date():
        parser.error("오늘 또는 이전 UTC 날짜를 --since로 지정하세요.")

    if args.check:
        with TemporaryDirectory() as folder:
            store = MessageStore(Path(folder))
            recover(store, args.since, set())
            again = MessageStore(Path(folder))
            if store.seen != again.seen:
                raise ValueError("저장 결과 불일치")
            print("다시 읽기 성공", len(again.seen))
        return

    if not sys.platform.startswith("linux"):
        parser.error("실제 저장은 EC2 Linux에서 실행하세요. PC에서는 --check를 사용하세요.")
    import fcntl

    DATA.mkdir(parents=True, exist_ok=True)
    with (DATA / ".traffic-messages.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("이미 실행 중")
            raise SystemExit(75)
        store = MessageStore(DATA)
        if args.once:
            recover(store, args.since, set())
        else:
            listen(store, args.since)


if __name__ == "__main__":
    main()
