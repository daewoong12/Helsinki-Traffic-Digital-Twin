"""선택된 교통 지점의 지도만 갱신한다. 누락·중복이 있으면 기존 지도를 유지한다."""
import json
import sys
from pathlib import Path

# 기존 파일 실행 명령과 프로젝트 루트의 python -m 명령을 모두 지원한다.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Collector.api_client import fetch_json
from Config.settings import DATA, MAP_FILE, RING1, check_map, load_stations


def main():
    stations = load_stations(RING1.name)
    _, response = fetch_json("tms/v1/stations", "station-map")
    points = [point for point in response["features"] if str(point["properties"]["id"]) in stations]
    check_map(points, stations)

    output = DATA / MAP_FILE
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8") as destination:
        json.dump({"type": "FeatureCollection", "features": points}, destination, ensure_ascii=False, indent=2)
    print(f"관측소 {len(points)}곳 저장 → {output}")


if __name__ == "__main__":
    main()
