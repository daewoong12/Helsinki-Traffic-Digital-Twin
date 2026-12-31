"""36~39번에서 PC의 FMI 예보를 읽고 판단 시각별로 판본을 선택한다."""

import json
import sqlite3
from contextlib import closing

import pandas as pd

from Collector.fmi_forecast import decode_forecast, station_coordinates
from Config.settings import DATA, DATABASE_FILES
from Storage.forecast_history import read_run

DATABASE = DATA / "raw" / "fmi_forecast" / DATABASE_FILES["fmi_forecast"]
POINT = ["station_id", "valid_at"]
REQUEST = POINT + ["as_of"]
FEATURES = ["Temperature", "Precipitation1h", "WindSpeedMS", "Visibility"]


def read_forecasts(*, verify_raw=False):
    """판본 정보와 지점별 시간표를 나눠 읽는다. 원문 재해석은 36번에서만 추가한다."""
    if not DATABASE.is_file():
        raise FileNotFoundError(f"PC의 FMI 예보 복구본을 확인하세요. {DATABASE}")

    parts = []
    with closing(sqlite3.connect(DATABASE.as_uri() + "?mode=ro", uri=True)) as database:
        runs = pd.read_sql_query("""
            SELECT run_id, model, version, stations, origin_at, result_at, received_at,
                   first_valid, last_valid
            FROM forecast_runs ORDER BY run_id
        """, database)
        if runs.empty or runs["model"].nunique() != 1:
            raise ValueError("저장된 예보가 없거나 서로 다른 모델이 섞였습니다.")

        for run_id in runs["run_id"]:
            # 원문과 저장값의 내용 비교값을 확인하고 당시의 지점·항목 목록을 사용한다.
            info, raw, stations, records = read_run(database, run_id)
            fields = json.loads(info["fields"])
            if verify_raw and decode_forecast(raw, info, stations, fields) != records:
                raise ValueError(f"{run_id}번 예보의 원문과 저장 행이 다릅니다.")

            values = pd.DataFrame(records, columns=POINT + ["readings"])
            if set(values["station_id"]) != set(map(int, stations)):
                raise ValueError(f"{run_id}번 예보의 저장 지점이 다릅니다.")
            values["run_id"] = run_id
            # null과 숫자 0을 구분한다. 항목 이름 자체가 빠지면 단순 결측으로 넘기지 않는다.
            readings = values.pop("readings").map(json.loads)
            field_names = set(fields)
            if not all(row.keys() == field_names for row in readings):
                raise ValueError(f"{run_id}번 예보 항목 목록을 확인하세요.")
            weather = pd.DataFrame.from_records(readings, columns=fields)
            parts.append(pd.concat([values, weather.astype(float)], axis=1))

    for column in ["origin_at", "result_at", "received_at", "first_valid", "last_valid"]:
        runs[column] = pd.to_datetime(runs[column], format="ISO8601", utc=True)
    values = pd.concat(parts, ignore_index=True)
    values["valid_at"] = pd.to_datetime(values["valid_at"], format="ISO8601", utc=True)
    if runs[["origin_at", "received_at"]].isna().any().any() or values[POINT].isna().any().any():
        raise ValueError("예보 지점·모델 기준·수신·대상 시각 누락")
    return runs, values


def check_coordinates(runs):
    """현재 지도에 연결할 때만 저장 당시의 지점 번호·좌표와 대조한다."""
    coordinates = station_coordinates()
    for saved in runs["stations"].unique():
        if json.loads(saved) != coordinates:
            raise ValueError("현재 지도와 다른 예보 지점이 있습니다. 당시 좌표와 변경 시점을 확인하세요.")


def select_forecasts(runs, values, requests):
    """지점·대상 시각마다 요청 시점에 알 수 있던 최신 한 판을 붙인다. 미수신도 남긴다."""
    if requests[REQUEST].isna().any().any() or requests.duplicated(REQUEST).any():
        raise ValueError("지점·예보 대상·판단 시각이 비었거나 중복됩니다.")
    if not requests["as_of"].lt(requests["valid_at"]).all():
        raise ValueError("판단 시각보다 미래인 대상 시각을 지정하세요.")

    # 결과 생성이 미확인이면 수신 전에는 절대 쓰지 않고, 원래 result_at은 비워 둔다.
    metadata = runs[["run_id", "origin_at", "result_at", "received_at"]].copy()
    metadata["available_at"] = metadata[["origin_at", "result_at", "received_at"]].max(axis=1)
    history = values[POINT + ["run_id"] + FEATURES].merge(
        metadata, on="run_id", validate="many_to_one"
    )

    # 우선순위는 모델 기준 → 같은 기준의 정정 수신 → 같은 시각의 저장 순서다.
    history = history.sort_values(["origin_at", "received_at", "run_id"], ignore_index=True)
    history["priority"] = history.index
    history = history.sort_values(["available_at", "priority"])
    # 늦게 온 구형 모델이 이미 확보한 신형 모델을 덮어쓰지 않도록 한다.
    best = history.groupby(POINT)["priority"].cummax()
    updates = history.loc[history["priority"].eq(best)].drop(columns="priority")

    # 같은 지점·대상 시각 안에서 판단 시각과 같거나 그보다 앞선 마지막 갱신만 고른다.
    ordered = requests.assign(request_order=range(len(requests))).sort_values("as_of")
    result = pd.merge_asof(
        ordered, updates, by=POINT, left_on="as_of", right_on="available_at", direction="backward"
    )
    result = result.sort_values("request_order", ignore_index=True).drop(columns="request_order")
    result["run_id"] = result["run_id"].astype("Int64")
    if not result[REQUEST].equals(requests[REQUEST].reset_index(drop=True)):
        raise ValueError("예보 연결 전후에 요청이 달라졌습니다.")
    for column in ["origin_at", "result_at", "received_at"]:
        if result[column].gt(result["as_of"]).any():
            raise ValueError(f"판단 시각 뒤의 예보가 섞였습니다. {column}")
    return result
