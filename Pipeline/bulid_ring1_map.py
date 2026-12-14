import json
from pathlib import Path
import requests

# Kehä I 관측소 10곳입니다.
ring1_ids = {23118, 20036, 23116, 23126, 23145, 23146, 23147, 23148, 23149, 23011}

# 핀란드 전체 관측소 목록을 한 번 받아 필요한 지점만 고른다.
response = requests.get(
    "https://tie.digitraffic.fi/api/tms/v1/stations",
    headers={"Digitraffic-User": "TrafficTwin/station-map"},
    timeout=15,
)
response.raise_for_status()

points = []
for station in response.json()["features"]:
    if station["properties"]["id"] in ring1_ids:
        points.append(station)

# 10곳이 모두 들어왔을 때 지도 파일을 저장합니다.
if len(points) != len(ring1_ids):
    raise ValueError(f"예상한 관측소는 10곳인데 {len(points)}곳을 찾았다.")

output = Path("Data/geo/ring1_stations.geojson")
output.parent.mkdir(parents=True, exist_ok=True)
with output.open("w", encoding="utf-8") as file:
    json.dump({"type": "FeatureCollection", "features": points}, file, ensure_ascii=False, indent=2)

print(f"관측소 {len(points)}곳 저장 → {output}")
