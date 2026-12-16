"""교통 지도에 있는 모든 관측소의 양방향 속도와 시간당 환산 교통량을 조회한다."""
import sys
from pathlib import Path

# 기존 파일 실행 명령과 프로젝트 루트의 python -m 명령을 모두 지원한다.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Collector.api_client import fetch_json
from Config.settings import read_ring1_map


def main():
    points = read_ring1_map()
    _, response = fetch_json("tms/v1/stations/data", "ring1-lesson", timeout=20)
    # 관측소 번호를 키로 써서, 그 관측소의 센서 목록을 찾을 수 있게 한다.
    readings_by_station = {}
    for station in response["stations"]:
        readings_by_station[station["id"]] = station["sensorValues"]

    # 조회할 센서 번호와 출력할 항목 이름을 지정합니다.
    sensors = {
        5122: "방향 1 평균속도",
        5125: "방향 2 평균속도",
        5116: "방향 1 교통량",
        5119: "방향 2 교통량"
    }

    for point in points:
        info = point["properties"]
        print(f"\n{info['id']}  {info['name']}")

        # 먼저 관측소를 고르고, 그 안에서 센서 번호로 측정값을 찾습니다.
        readings = readings_by_station.get(info["id"], [])
        by_sensor = {reading["id"]: reading for reading in readings}

        for sensor_id, label in sensors.items():
            reading = by_sensor.get(sensor_id)
            if reading is None or reading["value"] is None:
                print(f"  {label} | 미수신")
            else:
                print(f"  {label} | {reading['value']} {reading['unit']} | {reading['measuredTime']}")


if __name__ == "__main__":
    main()
