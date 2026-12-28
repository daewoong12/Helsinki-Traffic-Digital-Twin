"""15~19번 노트북이 함께 쓰는 읽기 전용 도로 기상 입력. 불러올 때는 자료를 읽지 않는다."""
import json
from datetime import date

import numpy as np
import pandas as pd
import pyarrow.json as arrow_json

from Config.settings import DATA, PROJECT, ROAD_WEATHER, load_stations
from Validation.check_raw import station_files

STATION = "weather_station_id"
PAIR = [STATION, "sensor_id"]
KEY = PAIR + ["measured_at"]
HELSINKI = "Europe/Helsinki"
STEP = pd.Timedelta(minutes=5)


def station_names():
    """설정 파일의 번호를 JSONL과 같은 정수로 맞춘다."""
    return {int(number): name for number, name in load_stations(ROAD_WEATHER.name).items()}


def days_for(source=ROAD_WEATHER):
    """PC에서 복구한 첫날과 마지막 날 사이에 통째로 누락된 날짜도 찾는다."""
    folder = DATA / "raw" / source.name
    days = sorted(date.fromisoformat(path.name) for path in folder.glob("????-??-??") if path.is_dir())
    if not days:
        raise FileNotFoundError(f"마감 원본부터 복구하세요. {folder}")
    expected = pd.date_range(days[0], days[-1]).date.tolist()
    if days != expected:
        raise ValueError(f"{source.name} 원본이 빠진 날짜 {sorted(set(expected) - set(days))}")
    return days


def definitions():
    """고정한 공식 코드표로 같은 기간을 다시 분석해도 같은 뜻이 나오게 한다."""
    path = PROJECT / "Config" / "road_weather_sensors.json"
    metadata = json.loads(path.read_text(encoding="utf-8"))
    catalog = pd.DataFrame(metadata["sensors"]).rename(
        columns={"id": "sensor_id", "name": "sensor_name", "unit": "api_unit"}
    )
    codes = pd.DataFrame(metadata["codes"])
    if catalog["sensor_id"].duplicated().any() or codes.duplicated(["sensor_id", "data_value"]).any():
        raise ValueError("공식 센서 또는 코드 키가 중복됐습니다.")
    if not codes["sensor_id"].isin(catalog["sensor_id"]).all():
        raise ValueError("센서 목록에 없는 상태 코드가 있습니다.")
    return catalog, codes


def read_weather(days=None, sensor_ids=None):
    """원본을 한 파일씩 검사한다. 번호 필터를 적용해도 원본 줄 번호는 유지한다."""
    days = days_for() if days is None else days
    names = station_names()
    columns = PAIR + ["received_at", "retained", "data.time", "data.value"]
    tables = []
    for day in days:
        paths = station_files(DATA, ROAD_WEATHER, day)
        if set(paths) != set(names):
            raise ValueError(f"{day} 관측소 불일치. 저장 당시 설정을 확인하세요.")
        for station_id, path in paths.items():
            table = arrow_json.read_json(path).flatten().select(columns).to_pandas()
            table = table.rename(columns={"data.time": "data_time", "data.value": "data_value"})
            table["received_at"] = pd.to_datetime(table["received_at"], format="ISO8601", utc=True)
            start = pd.Timestamp(day, tz="UTC")
            in_day = table["received_at"].between(start, start + pd.Timedelta(days=1), inclusive="left")
            if table.empty or not table[STATION].eq(station_id).all() or not in_day.all():
                raise ValueError(f"빈 파일 또는 관측소·수신 날짜 오류 | {path.name}")
            if table[PAIR + ["data_time", "retained"]].isna().any().any():
                raise ValueError(f"센서·측정 시각·보관 여부 누락 | {path.name}")
            if sensor_ids is not None:
                table = table.loc[table["sensor_id"].isin(sensor_ids)].copy()
            table["source_file"] = path.name
            table["line_number"] = table.index + 1
            tables.append(table)
    result = pd.concat(tables, ignore_index=True)
    result["measured_at"] = pd.to_datetime(result["data_time"], unit="s", utc=True)
    return result


def unique_measurements(raw):
    """패턴 분석용. 값 충돌을 임의로 해소하지 않고 첫 수신만 남긴다."""
    records = raw.loc[~raw["retained"]].sort_values("received_at")
    repeated = records.duplicated(KEY, keep=False)
    if repeated.any():
        counts = records.loc[repeated].groupby(KEY)["data_value"].nunique(dropna=False)
        if counts.gt(1).any():
            raise ValueError(f"같은 측정에 값 충돌 {counts.gt(1).sum()}건. 14번 원본 추적부터 하세요.")
    records = records.drop_duplicates(KEY, keep="first")
    return records.loc[np.isfinite(records["data_value"])].reset_index(drop=True)


def chart_style():
    """PC의 한국어 글꼴을 사용하고 그래프의 축과 배경을 통일한다."""
    import matplotlib as mpl
    from matplotlib import font_manager
    installed = {font.name for font in font_manager.fontManager.ttflist}
    for name in ["Malgun Gothic", "Noto Sans CJK KR", "NanumGothic", "AppleGothic"]:
        if name in installed:
            mpl.rcParams["font.family"] = [name, "DejaVu Sans"]
            break
    mpl.rcParams.update({
        "axes.unicode_minus": False, "figure.dpi": 110, "font.size": 10,
        "axes.spines.top": False, "axes.spines.right": False, "axes.edgecolor": "#bac8d2",
        "axes.titleweight": "bold", "axes.titlelocation": "left", "axes.titlepad": 12,
        "axes.labelcolor": "#364c61", "text.color": "#183349", "axes.axisbelow": True,
        "xtick.color": "#405468", "ytick.color": "#405468", "grid.color": "#dce5ec",
    })
