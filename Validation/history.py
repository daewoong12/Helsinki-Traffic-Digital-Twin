"""Ring I의 일별 원본을 보관하고, 결측 의미를 구분해 5분으로 집계합니다."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
import gzip
import hashlib
import json
from pathlib import Path
import time

import numpy as np
import pandas as pd
import requests


PROJECT = Path(__file__).resolve().parents[1]
PRIOR = PROJECT / "Data/feasibility_helsinki_20261208/traffic"
OUT = PROJECT / "Data/validation_20261208/traffic"
SOURCE = "https://www.digitraffic.fi/en/road-traffic/lam/"
ZONE = "Europe/Helsinki"
HEADERS = {"Digitraffic-User": "TrafficTwin-Validation", "Accept-Encoding": "gzip"}
FIELDS = ["tms", "year", "ordinal", "hour", "minute", "second", "fraction", "length", "lane", "direction", "vehicle_class", "speed", "faulty", "total_time", "interval", "queue"]
COUNTERS = ["raw_rows", "duplicate_rows", "identifier_mismatch_rows", "faulty_rows", "invalid_direction_rows", "invalid_time_rows", "invalid_vehicle_rows", "speed_low_rows", "speed_high_rows", "speed_nonfinite_rows", "speed_outlier_faulty0_rows", "fraction_outside_documented_range_rows", "dst_ambiguous_rows", "valid_flow_rows", "valid_speed_rows"]


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    temporary.replace(path)


def download_day(station, day, root=OUT, prior=PRIOR):
    sid, number = station["id"], station["tms_number"]
    name = f"raw_{sid}_{day.isoformat()}.csv"
    target = root / "raw" / (name + ".gz")
    target.parent.mkdir(parents=True, exist_ok=True)
    url = f"https://tie.digitraffic.fi/api/tms/v1/history/raw/lamraw_{number}_{day.year % 100}_{day.timetuple().tm_yday}.csv"
    result = {"station_id": sid, "tms_number": number, "date": day.isoformat(), "url": url, "raw_file": str(target.relative_to(root)), "checked_utc": datetime.now(timezone.utc).isoformat()}
    try:
        if target.exists():
            with gzip.open(target, "rb") as cached:
                body = cached.read()
            result.update(status="cached", http_status=200)
        elif (prior / name).exists():
            body = (prior / name).read_bytes()
            result.update(status="reused", http_status=200, reused_from=str(prior / name))
        else:
            for attempt in range(3):
                try:
                    with requests.get(url, headers=HEADERS, timeout=(10, 60)) as response:
                        result.update(http_status=response.status_code, attempts=attempt + 1)
                        if response.status_code == 404:
                            result.update(status="missing", error="HTTP 404")
                            return result
                        if 400 <= response.status_code < 500 and response.status_code != 429:
                            result.update(status="error", error=f"HTTP {response.status_code}")
                            return result
                        response.raise_for_status()
                        if "text/html" in response.headers.get("Content-Type", "").lower():
                            raise ValueError("CSV 대신 HTML이 반환되었습니다.")
                        body = response.content
                        result.update(status="downloaded", last_modified=response.headers.get("Last-Modified"))
                        break
                except (requests.RequestException, ValueError):
                    if attempt == 2:
                        raise
                    time.sleep(2 ** attempt)
        if result["status"] != "cached":
            temporary = target.with_suffix(target.suffix + ".part")
            with gzip.open(temporary, "wb", compresslevel=1) as compressed:
                compressed.write(body)
            temporary.replace(target)
        result.update(raw_bytes=len(body), compressed_bytes=target.stat().st_size, sha256=hashlib.sha256(body).hexdigest())
    except (OSError, EOFError, requests.RequestException, ValueError) as exc:
        result.update(status="error", error=f"{type(exc).__name__}: {exc}")
    return result


def aggregate_day(path, station, day):
    start = pd.Timestamp(day).tz_localize(ZONE).tz_convert("UTC")
    end = pd.Timestamp(day + timedelta(days=1)).tz_localize(ZONE).tz_convert("UTC")
    windows = pd.date_range(start, end, freq="5min", inclusive="left").as_unit("ns")
    grid = pd.MultiIndex.from_product([[1, 2], windows], names=["direction", "window_start_utc"])
    frame = grid.to_frame(index=False)
    frame.insert(0, "station_id", station["id"])
    frame["window_end_utc"] = frame.window_start_utc + pd.Timedelta(minutes=5)
    for name in ["flow_count", "raw_record_count", "valid_speed_count"]:
        frame[name] = pd.array([pd.NA] * len(frame), dtype="Int64")
    frame["speed_kmh"] = np.nan
    frame["quality_status"] = pd.array(["missing_file"] * len(frame), dtype="string")
    stats = {key: 0 for key in COUNTERS}
    stats.update(station_id=station["id"], date=day.isoformat(), schema_ok=False)
    start_time = station.get("start_time_utc")
    before_start = bool(start_time and day < pd.Timestamp(start_time).tz_convert(ZONE).date())
    stats.update(start_time_utc=start_time, eligible_file=path is not None or not before_start)
    if path is None:
        # 시작일의 세부 운영 시각은 추정하지 않습니다. 실제 파일은 메타데이터보다 우선합니다.
        if before_start:
            frame["quality_status"] = "not_yet_started"
        return frame, stats
    try:
        data = pd.read_csv(path, sep=";", header=None, dtype="float64")
        if data.shape[1] != 16:
            raise ValueError(f"16개 열이 필요하지만 {data.shape[1]}개를 받았습니다.")
        data.columns = FIELDS
    except pd.errors.EmptyDataError:
        data = pd.DataFrame(columns=FIELDS, dtype="float64")
    except (OSError, EOFError, ValueError, pd.errors.ParserError) as exc:
        frame["quality_status"] = "invalid_file"
        stats["error"] = f"{type(exc).__name__}: {exc}"
        return frame, stats
    stats["raw_rows"] = len(data)
    identity = (data.tms == station["tms_number"]) & (data.year == day.year % 100) & (data.ordinal == day.timetuple().tm_yday)
    stats["identifier_mismatch_rows"] = int((~identity).sum())
    stats["duplicate_rows"] = int(data.duplicated().sum())
    stats["faulty_rows"] = int((data.faulty != 0).sum())
    stats["speed_low_rows"] = int((data.speed < 2).sum())
    stats["speed_high_rows"] = int((data.speed >= 199).sum())
    stats["speed_nonfinite_rows"] = int((~np.isfinite(data.speed)).sum())
    stats["speed_outlier_faulty0_rows"] = int(((data.faulty == 0) & ~data.speed.between(2, 199, inclusive="left")).sum())
    # 장비에 따라 0..999 값이 있으므로 문서의 1/100초 단위를 강제하지 않습니다.
    stats["fraction_outside_documented_range_rows"] = int((~data.fraction.between(0, 99)).sum())
    if len(data) and not identity.any():
        frame["quality_status"] = "invalid_file"
        return frame, stats
    data = data.loc[identity].drop_duplicates().copy()
    valid_time = pd.Series(True, index=data.index)
    for name, maximum in [("hour", 23), ("minute", 59), ("second", 59)]:
        valid_time &= data[name].between(0, maximum) & data[name].eq(data[name].round())
    valid_direction = data.direction.isin([1, 2])
    stats["invalid_time_rows"] = int((~valid_time).sum())
    stats["invalid_direction_rows"] = int((~valid_direction).sum())
    data = data.loc[valid_time & valid_direction].copy()
    naive = pd.Timestamp(day) + pd.to_timedelta(data.hour * 3600 + data.minute * 60 + data.second, unit="s")
    # 중복되는 현지 03시는 어느 UTC 시각인지 추정하지 않고 두 시간 모두 제외합니다.
    local = naive.dt.tz_localize(ZONE, ambiguous="NaT", nonexistent="NaT")
    stats["dst_ambiguous_rows"] = int(local.isna().sum())
    data["window_start_utc"] = local.dt.tz_convert("UTC").dt.floor("5min").dt.as_unit("ns")
    data = data.loc[data.window_start_utc.notna()].copy()
    valid_vehicle = data.lane.ge(1) & data.lane.eq(data.lane.round()) & data.vehicle_class.isin(range(1, 10)) & data.length.gt(1) & data.length.le(39.8)
    stats["invalid_vehicle_rows"] = int((~valid_vehicle).sum())
    good = data.loc[(data.faulty == 0) & valid_vehicle].copy()
    # 공식 faulty 규칙의 속도 범위입니다. 속도만 제외하며 통과 건수는 유지합니다.
    good["valid_speed"] = good.speed.where(good.speed.between(2, 199, inclusive="left"))
    stats["valid_flow_rows"] = len(good)
    stats["valid_speed_rows"] = int(good.valid_speed.notna().sum())
    keys = ["direction", "window_start_utc"]
    raw_counts = data.groupby(keys).size().reindex(grid, fill_value=0)
    counts = good.groupby(keys).size().reindex(grid, fill_value=0)
    speeds = good.groupby(keys).valid_speed.agg(["mean", "count"]).reindex(grid)
    frame["raw_record_count"] = pd.array(raw_counts.to_numpy(), dtype="Int64")
    frame["flow_count"] = pd.array(counts.to_numpy(), dtype="Int64")
    frame["valid_speed_count"] = pd.array(speeds["count"].fillna(0).to_numpy(), dtype="Int64")
    frame["speed_kmh"] = speeds["mean"].to_numpy()
    frame["quality_status"] = "no_records"
    frame.loc[frame.raw_record_count > 0, "quality_status"] = "rejected_records_only"
    frame.loc[frame.flow_count > 0, "quality_status"] = "no_valid_speed"
    frame.loc[frame.valid_speed_count > 0, "quality_status"] = "observed"
    frame.loc[frame.quality_status == "rejected_records_only", "flow_count"] = pd.NA
    local_grid = frame.window_start_utc.dt.tz_convert(ZONE).dt.tz_localize(None)
    ambiguous = local_grid.dt.tz_localize(ZONE, ambiguous="NaT", nonexistent="NaT").isna()
    frame.loc[ambiguous, "quality_status"] = "dst_ambiguous"
    frame.loc[ambiguous, ["flow_count", "raw_record_count", "valid_speed_count"]] = pd.NA
    frame["quality_status"] = frame.quality_status.astype("string")
    stats.update(schema_ok=True, bin_status_counts={str(k): int(v) for k, v in frame.quality_status.value_counts().items()})
    return frame, stats


def summarize(frame, manifest, stations):
    totals = {key: sum(item.get("quality", {}).get(key, 0) for item in manifest) for key in COUNTERS}
    available = sum(item["status"] in {"downloaded", "cached", "reused"} for item in manifest)
    not_started = sum(not item.get("quality", {}).get("eligible_file", True) for item in manifest)
    eligible_files = len(manifest) - not_started
    summaries, gaps = [], []
    for (sid, direction), group in frame.groupby(["station_id", "direction"], sort=True):
        group = group.sort_values("window_start_utc")
        status = {str(k): int(v) for k, v in group.quality_status.value_counts().items()}
        empty = group.quality_status.eq("no_records")
        runs = empty.ne(empty.shift()).fillna(True).astype("int64").cumsum()
        longest = 0
        for _, run in group[empty].groupby(runs[empty]):
            minutes = len(run) * 5
            longest = max(longest, minutes)
            if minutes >= 60:
                gaps.append({"station_id": int(sid), "direction": int(direction), "start_utc": run.window_start_utc.iloc[0].isoformat(), "end_utc": run.window_end_utc.iloc[-1].isoformat(), "minutes": minutes})
        eligible_bins = len(group) - status.get("not_yet_started", 0)
        summaries.append({
            "station_id": int(sid), "direction": int(direction), "bins": len(group),
            "eligible_bins": eligible_bins, "status_counts": status,
            "observed_speed_coverage_pct": round(100 * status.get("observed", 0) / len(group), 6),
            "observed_speed_eligible_coverage_pct": round(100 * status.get("observed", 0) / eligible_bins, 6) if eligible_bins else None,
            "no_records_pct": round(100 * status.get("no_records", 0) / len(group), 6),
            "speed_unavailable_pct": round(100 * group.speed_kmh.isna().mean(), 6),
            "longest_no_records_minutes": longest, "accepted_vehicle_count": int(group.flow_count.sum())})
    return {
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "period_start": min(item["date"] for item in manifest),
        "period_end": max(item["date"] for item in manifest),
        "station_count": len(stations), "expected_files": len(manifest),
        "available_files": available, "download_success_pct": round(100 * available / len(manifest), 6),
        "not_yet_started_files": not_started, "eligible_files": eligible_files,
        "eligible_available_files": available,
        "eligible_files_success_pct": round(100 * available / eligible_files, 6) if eligible_files else None,
        "schema_ok_files": sum(item.get("quality", {}).get("schema_ok", False) for item in manifest),
        "file_status_counts": dict(pd.Series([item["status"] for item in manifest]).value_counts().items()),
        "total_bins": len(frame),
        "bin_status_counts": {str(k): int(v) for k, v in frame.quality_status.value_counts().items()},
        "totals": totals, "station_directions": summaries,
        "no_records_runs_at_least_60min": gaps,
        "method": {
            "source_documentation": SOURCE, "timezone": ZONE,
            "preoperation_rule": "missing file only: local file date before metadata startTime local date is not_yet_started; start day remains eligible; actual data overrides metadata",
            "speed_rule": "2 <= speed < 199 km/h, documented faulty thresholds; only speed is removed, not fault-free vehicle passage",
            "flow_rule": "deduplicated rows with correct station/date/time/direction, faulty=0, lane>=1 integer, vehicle class 1..9 and 1<length<=39.8m",
            "fraction_rule": "ignored for five-minute binning; values outside documented 0..99 counted, never used to reject vehicles",
            "dst_rule": "ambiguous local clock hour excluded; both UTC folds retained as null grid rows",
            "no_records": "successful daily file with no usable-key raw record in that bin; may be no traffic, sensor gap, or upstream gap, not a sensor-failure verdict",
            "raw_record_count": "after exact 16-field duplicate removal and valid identity/time/direction, before faulty/vehicle/speed filtering",
            "speed_aggregation": "arithmetic mean of valid vehicle speeds, not distance-weighted speed",
            "counter_overlap": "row diagnostics overlap; invalid time/direction after identity and dedup, invalid vehicle after timezone resolution"}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat, default=date(2026, 9, 1))
    parser.add_argument("--end", type=date.fromisoformat, default=date(2026, 11, 30))
    parser.add_argument("--output", type=Path, default=OUT)
    parser.add_argument("--download-only", action="store_true")
    parser.add_argument("--aggregate-only", action="store_true")
    args = parser.parse_args()
    if args.end < args.start or (args.download_only and args.aggregate_only):
        parser.error("날짜 범위 또는 모드가 올바르지 않습니다.")
    stations = [row for row in json.loads((PRIOR / "station_inventory.json").read_text(encoding="utf-8"))["rows"] if row["road_number"] == 101]
    for station in stations:
        detail_path = PRIOR / f"station_{station['id']}_detail.json"
        if detail_path.exists():
            detail = json.loads(detail_path.read_text(encoding="utf-8"))
            station["start_time_utc"] = detail["properties"].get("startTime")
            station["metadata_file"] = str(detail_path.relative_to(PROJECT))
    days = [args.start + timedelta(days=i) for i in range((args.end - args.start).days + 1)]
    jobs = [(station, day) for day in days for station in stations]
    root = args.output
    root.mkdir(parents=True, exist_ok=True)
    write_json(root / "stations.json", stations)
    manifest = []
    if args.aggregate_only:
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        selected = {(s["id"], d.isoformat()) for s, d in jobs}
        manifest = [item for item in manifest if (item["station_id"], item["date"]) in selected]
        if len(manifest) != len(jobs):
            raise ValueError("집계할 파일 목록이 요청한 기간/관측소와 일치하지 않습니다.")
    else:
        # 공개 서버의 부담을 제한하고 완료된 파일마다 재시작 정보를 저장합니다.
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(download_day, station, day, root) for station, day in jobs]
            for future in as_completed(futures):
                manifest.append(future.result())
                write_json(root / "manifest.json", sorted(manifest, key=lambda x: (x["date"], x["station_id"])))
                if len(manifest) % 10 == 0 or len(manifest) == len(jobs):
                    errors = sum(item["status"] in {"missing", "error"} for item in manifest)
                    print(f"Download {len(manifest)}/{len(jobs)}, unavailable={errors}", flush=True)
    if args.download_only:
        return
    manifest.sort(key=lambda x: (x["date"], x["station_id"]))
    lookup = {station["id"]: station for station in stations}
    (root / "daily").mkdir(exist_ok=True)
    parts = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {}
        for item in manifest:
            path = root / item["raw_file"] if item["status"] in {"downloaded", "cached", "reused"} else None
            future = pool.submit(aggregate_day, path, lookup[item["station_id"]], date.fromisoformat(item["date"]))
            futures[future] = item
        for i, future in enumerate(as_completed(futures), 1):
            item = futures[future]
            frame, quality = future.result()
            item["quality"] = quality
            frame.to_parquet(root / "daily" / f"{item['station_id']}_{item['date']}.parquet", index=False)
            parts.append(frame)
            if i % 10 == 0 or i == len(manifest):
                write_json(root / "manifest.json", manifest)
                print(f"Aggregate {i}/{len(manifest)}, raw_rows={sum(p.get('quality', {}).get('raw_rows', 0) for p in manifest)}", flush=True)
    combined = pd.concat(parts, ignore_index=True).sort_values(["station_id", "direction", "window_start_utc"], ignore_index=True)
    if combined.duplicated(["station_id", "direction", "window_start_utc"]).any():
        raise ValueError("5분 집계 키가 중복되었습니다.")
    combined.to_parquet(root / "traffic_5min.parquet", index=False)
    result = summarize(combined, manifest, stations)
    write_json(root / "summary.json", result)
    print(json.dumps({k: result[k] for k in ["expected_files", "available_files", "schema_ok_files", "total_bins", "bin_status_counts", "totals"]}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
