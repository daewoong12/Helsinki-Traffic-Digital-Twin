"""기상 지점 전체의 지난 24시간 조회 결과를 수집 원본과 구별해 보관한다."""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

# 기존 파일 실행 명령과 프로젝트 루트의 python -m 명령을 모두 지원한다.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Collector.api_client import fetch_json
from Config.settings import DATA, ROAD_WEATHER, load_stations


def download_station(station_id, period, output_dir):
    url, payload = fetch_json(
        f"weather/v2/stations/{station_id}/data/history", "RoadWeatherHistory 1.0",
        params=period, timeout=30,
    )
    fetched_at = datetime.now(timezone.utc).isoformat()
    readings = payload["sensorValues"]
    if str(payload["id"]) != station_id or not readings:
        raise ValueError("관측소 번호 불일치 또는 빈 응답")
    if any(str(row["stationId"]) != station_id for row in readings):
        raise ValueError("다른 관측소의 기록이 섞여 있습니다")

    # 조회 시각과 원천 측정 시각을 분리해 원래 응답을 그대로 보존한다.
    record = {"url": url, "fetched_at": fetched_at, "response": payload}
    path = output_dir / f"weather_{station_id}.json"
    with path.open("x", encoding="utf-8") as file:
        json.dump(record, file, ensure_ascii=False, allow_nan=False)
    if json.loads(path.read_bytes()) != record:
        raise ValueError("저장 내용 불일치")
    sensor_ids = {row["id"] for row in readings}
    times = [row["measuredTime"] for row in readings]
    print(station_id, len(readings), "건", len(sensor_ids), "종", min(times), "~", max(times))


def main():
    stations = load_stations(ROAD_WEATHER.name)
    # 모든 지점에 동일한 시각 범위를 사용한다. 모듈을 불러올 때는 아무것도 실행하지 않는다.
    end_time = datetime.now(timezone.utc).replace(microsecond=0)
    start_time = end_time - timedelta(hours=24)
    period = {"from": start_time.strftime("%Y-%m-%dT%H:%M:%SZ"), "to": end_time.strftime("%Y-%m-%dT%H:%M:%SZ")}
    output_dir = DATA / "history" / ROAD_WEATHER.name / end_time.strftime("%Y%m%dT%H%M%SZ")
    output_dir.mkdir(parents=True, exist_ok=False)
    print("UTC", period["from"], "~", period["to"])
    print("저장 폴더", output_dir)
    success_count = 0
    for station_id in stations:
        try:
            download_station(station_id, period, output_dir)
            success_count += 1
        except (requests.RequestException, OSError, ValueError, KeyError, TypeError) as error:
            print("실패", station_id, error)
    print(f"검증 완료 {success_count}/{len(stations)}")
    return int(success_count != len(stations))


if __name__ == "__main__":
    raise SystemExit(main())
