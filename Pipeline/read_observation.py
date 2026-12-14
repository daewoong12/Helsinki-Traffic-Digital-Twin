import json
from datetime import UTC, datetime

# JSON은 한 줄이 한 건이므로, 첫 관측을 살펴볼 때는 한 불만 읽습니다.
with open("Data/mqtt/tms_23011_2026-12-08.jsonl", encoding="utf-8") as file:
    line = file.readline()

# 파일에서 읽은 글자를 항목 일름으로 값을 찾을 수 있는 딕셔너리로 바꿉니다.
record = json.loads(line)
measurement = record["data"]

# 원본의 측정 시각을 UTC로 바꿔서 서버 수신 시각과 같은 기준으로 봅니다.
measured_at = datetime.fromtimestamp(measurement["time"], tz = UTC)

print("관측소", record["station_id"])
print("센서", record["sensor_id"])
print("측정값", measurement["value"])
print("측정 시각", measured_at.isoformat())
print("수신 시각", record["received_at"])