"""기존 Fintraffic 도로 기상 조회 이력에서 12월 14·15일의 중복을 정리합니다."""
import json
import sys
from pathlib import Path

import pandas as pd

# VS Code에서 파일을 직접 실행하거나 프로젝트 루트에서 모듈로 실행할 수 있게 합니다.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Config.settings import DATA, ROAD_WEATHER, load_stations

DAYS = ("2026-12-14", "2026-12-15")
KEY = ["station_id", "sensor_id", "measured_at"]


def read_history():
    # 한 파일은 한 관측소에서 한 번 조회한 결과입니다.
    parts = []
    history_folder = DATA / "history" / ROAD_WEATHER.name
    for path in sorted(history_folder.glob("*/weather_*.json")):
        record = json.loads(path.read_bytes())
        response = record["response"]
        part = pd.DataFrame(response["sensorValues"])
        if (part.empty or "value" not in part
                or not part["stationId"].eq(response["id"]).all()
                or path.stem != f"weather_{response['id']}"):
            raise ValueError(f"관측소 또는 내용 확인 필요 | {path}")
        part["fetched_at"] = record["fetched_at"]
        part["source_file"] = path.relative_to(DATA).as_posix()
        parts.append(part)

    if not parts:
        raise FileNotFoundError("Data/history/road_weather 조회 파일이 없습니다.")
    table = pd.concat(parts, ignore_index=True).rename(columns={
        "stationId": "station_id", "id": "sensor_id", "measuredTime": "measured_at"
    })
    for column in ["measured_at", "fetched_at"]:
        table[column] = pd.to_datetime(table[column], utc=True, format="ISO8601")
    if table[KEY + ["fetched_at"]].isna().any().any():
        raise ValueError("관측소, 센서 또는 시각이 비어 있습니다.")
    return table


def main():
    table = read_history()
    expected = set(load_stations(ROAD_WEATHER.name))
    output = DATA / "processed" / "road_weather_history"
    output.mkdir(parents=True, exist_ok=True)

    # 실제 측정된 UTC 날짜를 기준으로 나눕니다.
    dates = table["measured_at"].dt.strftime("%Y-%m-%d")
    for day in DAYS:
        rows = table[dates == day]
        # 측정값이 전혀 없는 날에는 관측값을 추정하거나 빈 표를 만들지 않습니다.
        if rows.empty:
            print(day, "도로 기상 원본 없음")
            continue
        if set(rows["station_id"].astype(str)) != expected:
            raise ValueError(f"{day} 관측소 목록 확인 필요")

        # 같은 측정에 서로 다른 값이 있으면 임의로 고르지 않습니다.
        versions = rows.groupby(KEY)["value"].nunique(dropna=False)
        if (versions > 1).any():
            raise ValueError(f"{day} 값 충돌 | {versions[versions > 1].head()}")

        # 재조회된 기록 중 가장 먼저 확보한 값과 그 출처를 남깁니다.
        clean = rows.sort_values("fetched_at", kind="stable").drop_duplicates(KEY, keep="first")
        clean = clean.sort_values(KEY)
        # 쓰기가 끝난 뒤에만 분석용 파일을 교체합니다. 조회 원본은 보존합니다.
        target = output / f"{day}.csv"
        temporary = target.with_suffix(".tmp")
        clean.to_csv(temporary, index=False, encoding="utf-8-sig")
        temporary.replace(target)
        print(day, "입력", len(rows), "중복", len(rows) - len(clean), "결과", len(clean))


if __name__ == "__main__":
    main()
