"""내 PC에 Kehä I 관측소 전체의 날짜별 Fintraffic 차량 통과 원본을 확보한다."""
import argparse
import json
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone

import requests
from requests.adapters import HTTPAdapter
from urllib3.util import Retry

from Config.settings import read_ring1_map
from Storage.archive import ERRORS, staging_directory
from Storage.tms_history import (API, CREDIT, HISTORY, csv_name, days_between, read_csv_bytes,
                                 read_stations, save_csv)

# 요청이 한꺼번에 몰리지 않게 간격을 두고 연결은 작업자별로 재사용한다.
connection = threading.local()
request_lock = threading.Lock()


def fetch(path):
    if not hasattr(connection, "session"):
        session = requests.Session()
        session.headers.update({"Digitraffic-User": "TrafficTwin/tms-history", "Accept-Encoding": "gzip"})
        # 일시적 장애와 요청 제한은 대기 후 재시도하고 자료가 없는 404는 따로 기록한다.
        retry = Retry(total=3, backoff_factor=2, status_forcelist=(429, 500, 502, 503, 504))
        session.mount("https://", HTTPAdapter(max_retries=retry))
        connection.session = session
    with request_lock:
        time.sleep(0.5)
    response = connection.session.get(f"{API}/{path}", timeout=(10, 60))
    response.raise_for_status()
    return response


def prepare_stations():
    # 운영 시작일과 방향을 최초 조회 때 함께 저장해 오프라인 검사에도 쓴다.
    target = HISTORY / "stations"
    if target.exists():
        return
    features = []
    for point in read_ring1_map():
        fields = point["properties"]
        feature = fetch(f"stations/{fields['id']}").json()
        actual = feature["properties"]
        if any(actual[key] != fields[key] for key in ("id", "tmsNumber")) or not actual["startTime"]:
            raise ValueError(f"공식 관측소 번호 또는 운영일 확인 필요 | {fields['id']}")
        features.append(feature)
    metadata = dict(features=features, source=CREDIT, url=f"{API}/stations/{{station_id}}",
                    received_at=datetime.now(timezone.utc).isoformat())
    with staging_directory(target, 1024 * 1024) as staging:
        (staging / "metadata.json").write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")


def process_file(station, day, verify_only):
    folder = HISTORY / str(day) / str(station.station_id)
    try:
        if folder.exists():
            content = read_csv_bytes(folder, station, day)
            return "재검증", content.count(b"\n")
        if verify_only:
            return "미보유", 0
        response = fetch("history/raw/" + csv_name(station, day))
        if not response.content:
            return f"빈 응답 HTTP {response.status_code}", 0
        return "신규", save_csv(folder, station, day, response.content)
    except requests.HTTPError as error:
        return f"HTTP {error.response.status_code}", 0
    except (*ERRORS, requests.RequestException) as error:
        return f"오류 {error}", 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument("--end", required=True, type=date.fromisoformat)
    parser.add_argument("--verify-only", action="store_true", help="PC에 있는 원본만 재검증")
    options = parser.parse_args()
    days = days_between(options.start, options.end)
    if not options.verify_only:
        prepare_stations()
    stations = read_stations()
    tasks = [(station, day) for day in reversed(days) for station in stations if day >= station.first_day]
    print(f"{days[0]} ~ {days[-1]} | {len(stations)}곳 | 운영 전 {len(days)*len(stations)-len(tasks)} | 대상 {len(tasks)}")
    counts = Counter()
    total_rows = 0
    with ThreadPoolExecutor(max_workers=5) as workers:
        results = workers.map(lambda task: process_file(*task, options.verify_only), tasks)
        for index, ((station, day), (status, rows)) in enumerate(zip(tasks, results), 1):
            counts[status] += 1
            total_rows += rows
            if not rows:
                print(day, station.station_id, status, flush=True)
            if index % 50 == 0 or index == len(tasks):
                print(f"{index}/{len(tasks)} | 신규 {counts['신규']} | 재검증 {counts['재검증']} | {total_rows:,}행", flush=True)
    missing = len(tasks) - counts["신규"] - counts["재검증"]
    print(f"미확보 또는 오류 {missing}개")
    return int(bool(missing))


if __name__ == "__main__":
    raise SystemExit(main())
