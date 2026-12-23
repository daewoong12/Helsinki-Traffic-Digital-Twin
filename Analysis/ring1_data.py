"""Kehä I 분석 노트북의 공통 입력. 가져오기만 할 때 파일을 읽거나 요청하지 않는다."""

from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.json as arrow_json

from Config.settings import DATA, PROJECT, RING1, read_ring1_map
from Validation.check_raw import station_files
from Validation.check_ring1_gaps import MOVING

# 날짜는 EC2의 UTC 수신일이다. 날짜를 바꾸면 해당 노트북의 커널을 다시 시작한다.
START_DAY, END_DAY = "2026-12-14", "2026-12-20"
HELSINKI = "Europe/Helsinki"
STEP = pd.Timedelta(minutes=5)
PAIR = ["station_id", "direction"]
KEYS = PAIR + ["as_of"]
VALUES = ["speed", "flow", "speed_ratio"]
REPORTS = DATA / "processed" / "tms" / "gaps" / f"{START_DAY}_{END_DAY}"

# 속도와 교통량은 기존 공백 검사와 같은 센서 번호를 쓴다.
METRICS = {number: name for pair in MOVING.values()
           for number, name in zip(pair, ("speed", "flow"))}
METRICS.update({5158: "speed_ratio", 5161: "speed_ratio"})
DIRECTIONS = {"INCREASING_DIRECTION": 1, "DECREASING_DIRECTION": 2}
PERCENT_IDS = {5058, 5061, 5064, 5067, 5068, 5071, 5158, 5161, 5164, 5168}


def station_names():
    """지도에서 이름을 읽는다. read_ring1_map이 설정의 관측소 번호까지 대조한다."""
    points = read_ring1_map()
    return {point["properties"]["id"]: point["properties"]["name"] for point in points}


def input_files():
    """백업이 있으면 기존 검증기를 통해 각 파일의 내용도 대조한다."""
    expected = set(station_names())
    files = {}
    for day in pd.date_range(START_DAY, END_DAY).date:
        paths = station_files(DATA, RING1, day)
        if set(paths) != expected:
            raise ValueError(f"{day} 관측소 불일치 | 지도와 원본을 확인하세요.")
        files[day] = paths
    if not files:
        raise ValueError("UTC 수신일의 시작과 끝을 확인하세요.")
    return files


def read_station_file(station_id: int, path: Path):
    """JSON 한 줄당 한 행. 경로와 1부터 시작하는 줄 번호로 원본을 찾는다."""
    # 전체 일주일을 Python 딕셔너리로 보관하지 않고 파일 하나씩 필요한 열만 읽는다.
    schema = pa.schema([
        ("station_id", pa.int64()), ("sensor_id", pa.int64()),
        ("received_at", pa.string()), ("retained", pa.bool_()),
        ("data", pa.struct([("time", pa.int64()), ("value", pa.float64()),
                            ("start", pa.int64()), ("end", pa.int64())])),
    ])
    options = arrow_json.ParseOptions(explicit_schema=schema, unexpected_field_behavior="ignore")
    table = arrow_json.read_json(path, parse_options=options).flatten().to_pandas()
    table.columns = table.columns.str.replace(".", "_", regex=False)
    if table.empty or not table["station_id"].eq(station_id).all():
        raise ValueError(f"빈 파일 또는 관측소 불일치 | {path.name}")
    table["received_at"] = pd.to_datetime(table["received_at"], format="ISO8601", utc=True)
    if table[["sensor_id", "received_at", "data_time", "retained"]].isna().any().any():
        raise ValueError(f"센서 번호·시각·보관 여부를 확인하세요 | {path.name}")
    table["source_file"] = path.name
    table["line_number"] = table.index + 1
    return table


def read_traffic(files=None):
    """다른 노트북의 실행 상태에 의존하지 않고 동일한 기간을 읽는다."""
    if files is None:
        files = input_files()
    tables = []
    for day, paths in files.items():
        for station_id, path in paths.items():
            table = read_station_file(station_id, path)
            midnight = pd.Timestamp(day, tz="UTC")
            if not table["received_at"].between(midnight, midnight + pd.Timedelta(days=1),
                                                inclusive="left").all():
                raise ValueError(f"파일 날짜와 UTC 수신일 불일치 | {path.name}")
            tables.append(table)
    return pd.concat(tables, ignore_index=True)


def sensor_catalog():
    """Fintraffic / Digitraffic tms/v1/sensors의 2026-12-23 명세 4열을 사용한다."""
    catalog = pd.read_csv(PROJECT / "Config" / "tms_sensors.csv")
    catalog = catalog.rename(columns={"id": "sensor_id", "name": "sensor_name",
                                      "unit": "api_unit", "direction": "api_direction"})
    if not catalog["sensor_id"].is_unique:
        raise ValueError("센서 명세에서 번호가 중복됐습니다.")
    # 별표 단위는 명세에서 비율임을 확인한 항목에만 %를 붙인다.
    catalog["unit"] = catalog["api_unit"].replace({"kpl/h": "대/h", "***": "미확인"})
    catalog.loc[catalog["sensor_id"].isin(PERCENT_IDS), "unit"] = "%"
    catalog["metric"] = catalog["sensor_id"].map(METRICS)
    catalog["direction"] = catalog["api_direction"].map(DIRECTIONS).astype("Int64")
    return catalog


def select_readings(traffic):
    """핵심 6종을 추리고, 측정 시각과 수신 시각을 서로 다른 열로 보존한다."""
    catalog = sensor_catalog()
    info = catalog.loc[catalog["metric"].notna(), ["sensor_id", "direction", "metric", "unit"]]
    if set(info["sensor_id"]) != set(METRICS) or info["direction"].isna().any():
        raise ValueError("방향별 속도·교통량·속도비 센서 명세를 확인하세요.")
    selected = traffic["sensor_id"].isin(METRICS) & ~traffic["retained"]
    columns = ["station_id", "sensor_id", "data_time", "received_at", "data_value",
               "source_file", "line_number"]
    readings = traffic.loc[selected, columns].merge(info, on="sensor_id", validate="many_to_one")
    readings["direction"] = readings["direction"].astype(int)
    readings["measured_at"] = pd.to_datetime(readings["data_time"], unit="s", utc=True)
    identity = PAIR + ["measured_at", "metric"]
    if readings.duplicated(identity).any():
        raise ValueError("동일한 방향·시각·지표가 중복됩니다. 원본 파일과 줄 번호를 대조하세요.")
    return readings


def make_snapshots(readings):
    """한 측정 시각을 한 행으로 만든다. 서로 다른 시각의 항목을 섞지 않는다."""
    keys = PAIR + ["measured_at"]
    wide = readings.pivot(index=keys, columns="metric", values="data_value")
    wide = wide.reindex(columns=VALUES)
    wide["last_received_at"] = readings.groupby(keys)["received_at"].max()
    snapshots = wide.rename_axis(columns=None).reset_index()
    snapshots["as_of"] = snapshots["measured_at"].dt.floor("5min") + STEP
    return snapshots.sort_values("measured_at", ignore_index=True)


def make_grid(traffic, *, common=True):
    """측정이 없는 방향도 포함한다. 공통 범위는 핵심 센서가 아닌 모든 실수신으로 정한다."""
    names = station_names()
    start = pd.Timestamp(START_DAY, tz="UTC")
    end = pd.Timestamp(END_DAY, tz="UTC") + pd.Timedelta(days=1)
    if common:
        fresh = traffic.loc[~traffic["retained"]]
        bounds = fresh.groupby("station_id")["received_at"].agg(["min", "max"])
        if set(bounds.index) != set(names):
            raise ValueError("보관본을 제외한 수신이 없는 관측소가 있습니다.")
        start = bounds["min"].max().ceil("5min")
        end = bounds["max"].min().floor("5min")
    if start >= end:
        raise ValueError("모든 관측소에서 겹치는 5분 구간이 없습니다.")
    times = pd.date_range(start, end, freq="5min", inclusive="right")
    grid = pd.MultiIndex.from_product([sorted(names), sorted(MOVING), times], names=KEYS)
    return grid.to_frame(index=False)


def prepare():
    """필요한 두 표만 반환하고 원본 7일치의 메모리를 놓는다."""
    traffic = read_traffic()
    return make_grid(traffic), make_snapshots(select_readings(traffic))
