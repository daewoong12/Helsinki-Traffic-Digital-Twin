"""차량 통과 원본을 전수 검사하고, 방향별 고정 5분 구간과 품질표를 만든다."""
import argparse
import hashlib
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from Config.settings import DATA
from Storage.tms_history import HELSINKI, HISTORY, days_between, read_csv_bytes, read_stations

# Fintraffic의 열 순서 그대로 읽는다. 소수 초의 단위는 추정하지 않고 시·분으로 구간을 정한다.
COLUMNS = ["tms_number", "year", "day_number", "hour", "minute", "second", "fraction",
           "length_m", "lane", "direction", "vehicle_class", "speed_kmh", "faulty",
           "total_time", "interval", "queue_start"]
OUTPUT = DATA / "processed" / "tms"


def daily_grid(day):
    # 핀란드 현지 자정에서 다음 자정까지 실제로 지나간 시간을 기준으로 한다.
    times = pd.date_range(day, day + timedelta(days=1), freq="5min", inclusive="left", tz=HELSINKI)
    minutes = times.hour * 60 + times.minute
    grid = pd.DataFrame({
        "window_start_local": times.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "window_start_utc": times.tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ"),
        "window_end_utc": (times + pd.Timedelta(minutes=5)).tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ"),
        "minute_of_day": minutes,
        "ambiguous": minutes.duplicated(keep=False),
    })
    # 양방향 모두 행을 만들어 두어 통과 기록이 없는 시간도 확인할 수 있다.
    return pd.concat([grid.assign(direction=direction) for direction in (1, 2)], ignore_index=True)


def summarize(content, grid, *, include_lanes=False):
    # 한 번에 한 관측소의 하루만 메모리로 읽는다. 기록 한 줄은 차량 한 번의 검지다.
    types = {name: "int64" for name in COLUMNS}
    types["length_m"] = "float64"
    records = pd.read_csv(BytesIO(content), sep=";", header=None, names=COLUMNS, dtype=types)
    if (len(records) != content.count(b"\n") or not isinstance(records.index, pd.RangeIndex)
            or not records["faulty"].isin([0, 1]).all()):
        raise ValueError("차량 원본 열 또는 오류 표시 형식이 다릅니다.")
    lines = content.splitlines()
    repeated = len(lines) - len(set(lines))

    # 08:03 → 자정부터 483분 → 480분(08:00). 시간대가 모호한 레코드는 두 번 세지 않는다.
    minute = records["hour"] * 60 + records["minute"]
    bucket = (minute // 5) * 5
    valid_time = (records["hour"].between(0, 23) & records["minute"].between(0, 59)
                  & records["second"].between(0, 59) & bucket.isin(grid["minute_of_day"]))
    ambiguous = bucket.isin(grid.loc[grid["ambiguous"], "minute_of_day"])
    valid_point = valid_time & records["direction"].isin([1, 2])
    flagged = records["faulty"].eq(1)
    # 이륜차(8)와 대형 화물차(9)도 실제 정상 표시된 행이 있으므로 보존한다.
    in_range = (records["lane"].ge(1) & records["vehicle_class"].between(1, 9)
                & records["length_m"].between(1, 39.8, inclusive="right")
                & records["speed_kmh"].between(2, 198))
    eligible = ~flagged & valid_point & in_range
    usable = eligible & ~ambiguous

    # 잘못된 속도는 평균·대수에서 빼되, 기록 자체가 없던 구간과 구분한다.
    located = valid_point & ~ambiguous
    rows = pd.DataFrame({"minute_of_day": bucket, "direction": records["direction"],
                         "speed_kmh": records["speed_kmh"].where(usable)})
    grouped = (rows.loc[located].groupby(["minute_of_day", "direction"])["speed_kmh"]
               .agg(raw_count="size", valid_vehicle_count="count", mean_speed_kmh="mean"))
    result = grid.join(grouped, on=["minute_of_day", "direction"], validate="many_to_one")
    result["status"] = np.select(
        [result["ambiguous"], result["raw_count"].isna(), result["valid_vehicle_count"].eq(0)],
        ["ambiguous_time", "no_record", "excluded_only"], default="ok")
    if int(result["valid_vehicle_count"].sum()) != int(usable.sum()):
        raise ValueError("원본 유효 건수와 5분별 합계가 일치하지 않습니다.")
    if include_lanes:
        # 공백 검증에서만 같은 필터를 통과한 차량을 차로별로 세고 기존 분석표 형식은 유지한다.
        lane_counts = {}
        by_lane = records.loc[usable].groupby([bucket[usable], "direction", "lane"]).size()
        for (minute, direction, lane), count in by_lane.items():
            lane_counts.setdefault((minute, direction), {})[int(lane)] = int(count)
        result["lane_counts"] = [
            lane_counts.get((minute, direction), {})
            for minute, direction in zip(result["minute_of_day"], result["direction"])
        ]
    quality = dict(raw_rows=len(records), flagged_rows=int(flagged.sum()),
                   invalid_rows=int((~flagged & ~(valid_point & in_range)).sum()),
                   ambiguous_rows=int((eligible & ambiguous).sum()), used_rows=int(usable.sum()),
                   repeated_lines=repeated, sha256=hashlib.sha256(content).hexdigest())
    return result, quality


def prepare_day(station, day, grid, history=HISTORY, *, include_lanes=False):
    folder = history / str(day) / str(station.station_id)
    summary = dict(local_day=str(day), station_id=station.station_id, tms_number=station.tms_number,
                   file_status="ok", expected_windows=len(grid), usable_windows=0)
    if day < station.first_day:
        summary.update(file_status="before_start", expected_windows=0)
        return None, summary
    if not folder.exists():
        # 누락 파일을 차량 0대로 계산하면 야간 패턴과 혼잡률이 왜곡된다.
        summary.update(file_status="missing_file")
        table = grid.assign(raw_count=np.nan, valid_vehicle_count=np.nan, mean_speed_kmh=np.nan,
                            status="missing_file")
    else:
        content = read_csv_bytes(folder, station, day)
        table, quality = summarize(content, grid, include_lanes=include_lanes)
        summary.update(quality, usable_windows=int(table["status"].eq("ok").sum()))
    table.insert(0, "station_id", station.station_id)
    table = table.drop(columns=["minute_of_day", "ambiguous"])
    for column in ("raw_count", "valid_vehicle_count"):
        table[column] = table[column].astype("Int64")
    return table, summary


def build(days, stations, output, history=HISTORY):
    # 중단되면 이전 결과를 보존한다. 전체 날짜 계산을 마친 뒤에만 결과를 교체한다.
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output) as temporary:
        table_path = Path(temporary) / "traffic_5min.csv"
        report_path = Path(temporary) / "coverage.csv"
        reports = []
        with table_path.open("w", encoding="utf-8", newline="") as destination:
            for index, day in enumerate(days, 1):
                grid = daily_grid(day)
                tables = []
                for station in stations:
                    table, report = prepare_day(station, day, grid, history)
                    reports.append(report)
                    if table is not None:
                        tables.append(table)
                if tables:
                    daily = pd.concat(tables, ignore_index=True)
                    if daily.duplicated(["station_id", "direction", "window_start_utc"]).any():
                        raise ValueError(f"5분 구간 중복 | {day}")
                    daily.to_csv(destination, header=destination.tell() == 0, index=False, float_format="%.6f")
                if index % 10 == 0 or index == len(days):
                    print(f"검사 {index}/{len(days)}일 | {day}", flush=True)
        coverage = pd.DataFrame(reports).convert_dtypes()
        coverage.to_csv(report_path, index=False)
        if not table_path.stat().st_size:
            raise ValueError("해당 기간에 운영 중인 관측소가 없습니다.")
        table_path.replace(output / table_path.name)
        report_path.replace(output / report_path.name)
    return coverage


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument("--end", required=True, type=date.fromisoformat)
    options = parser.parse_args()
    days = days_between(options.start, options.end)
    output = OUTPUT / f"{days[0]}_{days[-1]}"
    coverage = build(days, read_stations(), output)
    print("결과", output)
    print("관측소·날짜별 파일", coverage["file_status"].value_counts().to_dict())
    print(coverage.select_dtypes("number").drop(columns=["station_id", "tms_number"]).sum().to_string())
    return int(coverage["file_status"].eq("missing_file").any())


if __name__ == "__main__":
    raise SystemExit(main())
