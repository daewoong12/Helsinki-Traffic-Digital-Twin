import json
import requests

# 직접 만든 지도 파일을 사용하면 관측소 번호 10개를 다시 적을 필요가 없어진다.
with open("Data/geo/ring1_stations.geojson", encoding="utf-8") as file:
    points = json.load(file)["features"]

# 한 번의 요청으로 측정값을 받고, 서버가 정상 응답했는지 확인한다.
response = requests.get(
    "https://tie.digitraffic.fi/api/tms/v1/stations/data",
    headers={"Digitraffic-User": "TrafficTwin/ring1-lesson"},
    timeout=20,
)
response.raise_for_status()

# 관측소 번호를 키로 써서, 그 관측소의 센서 목록을 찾을 수 있게 한다.
readings_by_station = {}
for station in response.json()["stations"]:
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