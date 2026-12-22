"""PC에 마감된 Kehä I 전 지점의 송신 간격, 분석 공백, 차량 이력 재계산 가능성을 검사한다."""
import argparse
import json
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from math import ceil, floor
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

import pandas as pd

from Config.settings import DATA, RING1
from Pipeline.prepare_tms_history import daily_grid, prepare_day
from Storage.archive import ERRORS, verify_archive
from Storage.tms_history import HELSINKI, HISTORY, read_stations
from Validation.check_raw import gap_multiplier, read_station, station_files

# Fintraffic TMS 센서 명세. 각 방향의 이동 5분 속도·시간당 환산량, 고정 60분 속도·대수.
MOVING = {1: (5122, 5116), 2: (5125, 5119)}
HOURLY = {1: (5056, 5054), 2: (5057, 5055)}
OUTPUT = DATA / "processed" / "tms" / "gaps"


def utc_text(seconds):
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_source(day, stations, test_restore):
    # 백업 당시 목록과 원본의 SHA-256을 먼저 비교한다. 경로 오류는 센서 미수신과 다르다.
    files = station_files(DATA, RING1, day)
    if set(files) != {station.station_id for station in stations}:
        raise ValueError(f"관측소 구성이 다릅니다. 같은 구성의 기간을 선택하세요. {day}")
    if test_restore:
        # 실제 복구는 날짜당 임시 폴더 한 곳만 사용한다. 원본 폴더에는 쓰지 않는다.
        with TemporaryDirectory() as folder:
            bundle = DATA / "archive" / RING1.name / str(day)
            verify_archive(bundle, Path(folder) / "restore", expected=(RING1.name, day))
    return files


def collect_updates(days, stations, test_restore, *, received_times=None):
    # 메모리에 원본 전체 대신 센서별 시각과 비교에 필요한 값만 남긴다.
    times = defaultdict(list)
    missing_values = Counter()
    moving = defaultdict(dict)
    fixed = defaultdict(set)
    totals = Counter()
    spans = {}
    moving_ids = {sensor for pair in MOVING.values() for sensor in pair}
    hourly_ids = {sensor for pair in HOURLY.values() for sensor in pair}
    for day in days:
        end = datetime.combine(day + timedelta(days=1), datetime.min.time(), UTC)
        files = load_source(day, stations, test_restore)
        for station, path in files.items():
            readings, counts = read_station(RING1, station, [(day, path)], end, skip_retained=True)
            if counts["invalid"] or counts["pending"]:
                raise ValueError(f"손상되거나 미완성인 원본 | {path}")
            totals.update(counts)
            for sensor, rows in readings.items():
                key = (station, sensor)
                for received, data in rows:
                    stamp, value = data["time"], data["value"]
                    # 보완표는 수신 시각이 필요하고, 진단표만 전체 센서의 갱신 간격이 필요하다.
                    if received_times is None:
                        times[key].append(stamp)
                    first, last = spans.get(station, (received, received))
                    spans[station] = min(first, received), max(last, received)
                    if value is None:
                        missing_values[key] += 1
                    elif sensor in moving_ids:
                        # 동일 시각의 값이 충돌하면 임의 선택하지 않고 비교에서 제외한다.
                        if moving[key].setdefault(stamp, value) != value:
                            moving[key][stamp] = None
                        if received_times is not None:
                            identity = station, sensor, stamp
                            received_times[identity] = min(received_times.get(identity, received), received)
                    elif sensor in hourly_ids:
                        start = data["start"]
                        if data["end"] - start != 3600 or start % 3600:
                            raise ValueError(f"고정 1시간 경계 확인 | {station} {sensor} {start}")
                        fixed[station, sensor, start].add(value)
        print(f"UTC 수신일 {day} | {len(files)}개 | 누적 {totals['records']:,}건", flush=True)

    if len(spans) != len(stations):
        raise ValueError("전체 기간에 유효한 수신이 없는 관측소가 있습니다.")
    # 부분 수집일은 모든 지점의 수신이 겹치는 완전한 5분 구간만 분석한다.
    first = max(span[0] for span in spans.values())
    last = min(span[1] for span in spans.values())
    windows = range(ceil(first / 300) * 300, floor(last / 300) * 300, 300)
    if not windows:
        raise ValueError("관측소의 공통 수신 구간이 5분보다 짧습니다.")
    print(f"공통 분석 범위 {utc_text(windows.start)} ~ {utc_text(windows.stop)} (끝 제외)"
          f" | 보관 메시지 제외 {totals['retained']:,}건")
    return times, missing_values, moving, fixed, windows


def sensor_report(times, missing_values, windows):
    # 공백은 원천 갱신이 평소보다 늦었다는 신호다. 센서별 발행 주기를 보장하지 않는다.
    summary, intervals = [], []
    for (station, sensor), stamps in sorted(times.items()):
        ticks = sorted(set(stamps))
        delays = [right - left for left, right in zip(ticks, ticks[1:])]
        usual = median(delays) if len(delays) >= 2 else None
        gaps = 0
        if usual is not None:
            for left, right in zip(ticks, ticks[1:]):
                if right - left >= gap_multiplier * usual:
                    gaps += 1
                    intervals.append((station, sensor, utc_text(left), utc_text(right), right - left, usual))
        # 고정 집계 센서도 이 수치는 집계 창 개수가 아닌 메시지 갱신 횟수다.
        covered = {int(stamp // 300) * 300 for stamp in ticks if windows.start <= stamp < windows.stop}
        summary.append((station, sensor, len(stamps), len(ticks), missing_values[station, sensor],
                        usual, max(delays, default=None), gaps, len(windows) - len(covered)))
    return (
        pd.DataFrame(summary, columns=["station_id", "sensor_id", "messages", "unique_times", "nulls",
                                       "median_seconds", "max_seconds", "gap_intervals", "empty_update_windows"]),
        pd.DataFrame(intervals, columns=["station_id", "sensor_id", "previous_utc", "next_utc",
                                         "interval_seconds", "median_seconds"]),
    )


def read_passages(stations, windows):
    # MQTT 파일은 UTC 수신일, 차량 CSV는 헬싱키 통과일이다. UTC 구간의 양 끝을 현지로 변환한다.
    day = datetime.fromtimestamp(windows.start, HELSINKI).date()
    last_day = datetime.fromtimestamp(windows.stop - 1, HELSINKI).date()
    values = {}
    while day <= last_day:
        grid = daily_grid(day)
        for station in stations:
            table, quality = prepare_day(station, day, grid, include_lanes=True)
            if table is None:
                continue
            folder = HISTORY / str(day) / str(station.station_id)
            fetched = ""
            if quality["file_status"] == "ok":
                fetched = json.loads((folder / "manifest.json").read_bytes())["received_at"]
            for row in table.itertuples(index=False):
                start = int(datetime.fromisoformat(row.window_start_utc).timestamp())
                if start in windows:
                    values[station.station_id, row.direction, start] = (
                        row.status, row.valid_vehicle_count, row.mean_speed_kmh, fetched,
                        getattr(row, "lane_counts", {}),
                    )
        day += timedelta(days=1)
    return values


def direction_windows(stations, moving, windows):
    # 진단과 보완에서 같은 공백 기준을 쓴다. 이동 5분 자료가 겹치면 마지막 완전한 한 쌍만 고른다.
    for station in stations:
        number = station.station_id
        for direction, (speed, flow) in MOVING.items():
            # 0은 유효한 수신값이다. 같은 지점·방향·시각의 속도와 환산량이 함께 있어야 한다.
            speeds = {stamp for stamp, value in moving[number, speed].items() if value is not None}
            flows = {stamp for stamp, value in moving[number, flow].items() if value is not None}
            paired = {}
            for stamp in speeds & flows:
                start = int(stamp // 300) * 300
                paired[start] = max(paired.get(start, stamp), stamp)
            speed_windows = {int(stamp // 300) * 300 for stamp in speeds}
            flow_windows = {int(stamp // 300) * 300 for stamp in flows}
            for start in windows:
                if start in paired:
                    reason = ""
                elif start not in speed_windows and start not in flow_windows:
                    reason = "both_unavailable"
                elif start not in speed_windows:
                    reason = "speed_unavailable"
                elif start not in flow_windows:
                    reason = "flow_unavailable"
                else:
                    reason = "different_times"
                yield number, direction, start, paired.get(start), reason


def gap_details(number, direction, start, passages, assessments):
    # 통과 기록의 고정 창 재계산치는 실시간 이동 창과 의미가 달라 별도 출처로 보존한다.
    status, count, mean, fetched, _ = passages.get(
        (number, direction, start), ("before_start", None, None, "", {})
    )
    use = assessments.get((number, direction), "no_hourly_check") if status == "ok" else "unavailable"
    return status, use, count if status == "ok" else None, mean if status == "ok" else None, fetched


def direction_report(stations, moving, windows, passages, assessments):
    gaps = []
    for number, direction, start, stamp, reason in direction_windows(stations, moving, windows):
        if stamp is None:
            details = gap_details(number, direction, start, passages, assessments)
            gaps.append((number, direction, utc_text(start), utc_text(start + 300), reason, *details))
    result = pd.DataFrame(gaps, columns=["station_id", "direction", "start_utc", "end_utc",
                                         "mqtt_reason", "csv_status", "assessment", "fixed_vehicle_count",
                                         "fixed_mean_speed_kmh", "csv_received_at"])
    result["fixed_vehicle_count"] = result["fixed_vehicle_count"].astype("Int64")
    return result


def hourly_report(stations, fixed, windows, passages):
    # 같은 시각 범위로 검증할 수 있는 고정 60분 지표로 재계산 오차를 따로 측정한다.
    results = []
    lane_checks = []
    assessments = {}
    first_hour = (windows.start + 3599) // 3600 * 3600
    for station in stations:
        for direction, (speed, volume) in HOURLY.items():
            comparisons = []
            for start in range(first_hour, windows.stop - 3600 + 1, 3600):
                chunks = [passages.get((station.station_id, direction, stamp))
                          for stamp in range(start, start + 3600, 300)]
                speeds = fixed[station.station_id, speed, start]
                volumes = fixed[station.station_id, volume, start]
                # 12구간 중 미확보·모호한 구간이 있거나 반복 측정이 충돌하면 비교하지 않는다.
                if (len(speeds) != 1 or len(volumes) != 1 or
                        any(not part or part[0] != "ok" for part in chunks)):
                    continue
                count = sum(part[1] for part in chunks)
                mean = sum(part[1] * part[2] for part in chunks) / count
                published_speed, published_count = next(iter(speeds)), next(iter(volumes))
                lanes = Counter()
                for part in chunks:
                    lanes.update(part[4])
                if lanes.total() != count:
                    raise ValueError("차로별 합계와 방향별 차량 수 불일치")
                comparisons.append((count - published_count, lanes))
                results.append((station.station_id, direction, utc_text(start), published_count, count,
                                published_speed, mean, abs(mean - published_speed)))
            # 같은 시간대에서 차로를 하나씩 제외해 차이가 줄어드는지 확인한다. 실제 집계는 바꾸지 않는다.
            if not comparisons:
                continue
            pair = station.station_id, direction
            assessments[pair] = "fixed_only"
            baseline = sum(abs(delta) for delta, _ in comparisons) / len(comparisons)
            for lane in sorted({lane for _, lanes in comparisons for lane in lanes}):
                errors = [abs(delta - lanes[lane]) for delta, lanes in comparisons]
                without = sum(errors) / len(errors)
                if without < baseline:
                    assessments[pair] = "review_lanes"
                lane_checks.append((*pair, lane, len(errors), baseline, without, max(errors)))
    hourly = pd.DataFrame(results, columns=["station_id", "direction", "start_utc", "mqtt_count",
                                           "csv_count", "mqtt_speed", "csv_speed", "speed_abs_error_kmh"])
    checks = pd.DataFrame(lane_checks, columns=["station_id", "direction", "lane", "hours",
                                               "mae_all", "mae_without_lane", "max_error_without_lane"])
    return hourly, checks, assessments


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat, help="첫 UTC 수신일")
    parser.add_argument("--end", type=date.fromisoformat, help="마지막 UTC 수신일 포함")
    parser.add_argument("--verify-archives", action="store_true", help="압축본을 하루씩 임시 복구하여 검증")
    options = parser.parse_args()
    try:
        available = {date.fromisoformat(folder.name) for group in ("raw", "archive")
                     for folder in (DATA / group / RING1.name).glob("????-??-??") if folder.is_dir()}
        if not available:
            raise ValueError("PC에 마감한 교통 원본이 없습니다.")
        start, end = options.start or min(available), options.end or max(available)
        if start > end:
            raise ValueError("시작일과 종료일 순서를 확인하세요.")
        days = [start + timedelta(days=offset) for offset in range((end - start).days + 1)]
        stations = read_stations()
        times, nulls, moving, fixed, windows = collect_updates(days, stations, options.verify_archives)
        summary, intervals = sensor_report(times, nulls, windows)
        passages = read_passages(stations, windows)
        hourly, checks, assessments = hourly_report(stations, fixed, windows, passages)
        gaps = direction_report(stations, moving, windows, passages, assessments)
        # 같은 기간 재실행은 분석표만 다시 만든다. 원본과 백업에는 쓰지 않는다.
        output = OUTPUT / f"{start}_{end}"
        output.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=output) as temp:
            for name, table in (("sensors", summary), ("intervals", intervals),
                                ("direction_gaps", gaps), ("hourly_check", hourly), ("lane_check", checks)):
                table.to_csv(Path(temp) / f"{name}.csv", index=False, float_format="%.6f")
            for path in Path(temp).iterdir():
                path.replace(output / path.name)
        expected = len(windows) * len(stations) * len(MOVING)
        print(f"지점 {len(stations)}곳 | 센서 ID {summary.sensor_id.nunique()}종 | 조합 {len(summary)}개"
              f" | 간격 경고 {len(intervals):,}회")
        print(f"방향별 5분 {expected:,}개 | 동시 수신 {expected-len(gaps):,} | 빈 조합 {len(gaps):,}"
              f" | 차량 이력 판정 {gaps.csv_status.value_counts().to_dict()}")
        print("고정 구간 재계산 검토", gaps.assessment.value_counts().to_dict())
        if not hourly.empty:
            same = (hourly.mqtt_count == hourly.csv_count).sum()
            print(f"고정 1시간 대수 일치 {same:,}/{len(hourly):,}"
                  f" | 속도 평균 절대 오차 {hourly.speed_abs_error_kmh.mean():.2f} km/h")
        print(f"결과 {output}")
        return 0
    except ERRORS as error:
        print(f"검사 중단 | {error}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
