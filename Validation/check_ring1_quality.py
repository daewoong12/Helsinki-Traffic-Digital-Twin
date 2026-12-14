import argparse
import json
import math
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

project_root = Path(__file__).resolve().parents[1]
data_folder = project_root / "Data" / "mqtt" / "ring1"
map_path = project_root / "Data" / "geo" / "ring1_stations.geojson"
korea_time = timezone(timedelta(hours=9))

# 실측 주기와 비교할 임시 점검 기준입니다. 공백만으로 장비 고장이나 기록 유실을 확정하지 않습니다.
gap_multiplier = 2


def get_check_time():
    """실행 시각을 한 번만 정해 관측소 10곳에 똑같이 적용합니다."""
    parser = argparse.ArgumentParser(description="Kehä I 전체 관측소의 최근 24시간 수집 품질을 검사합니다.")
    parser.add_argument("--at", help="한국 시각으로 검사 종료 시각을 지정합니다. 생략하면 현재 시각입니다.")
    options = parser.parse_args()
    if not options.at:
        return datetime.now(timezone.utc)

    # 과거 기록의 당시 상태를 재현할 때도 같은 계산을 사용합니다.
    try:
        check_time = datetime.fromisoformat(options.at)
    except ValueError:
        parser.error('예시와 같이 입력하세요. --at "2026-12-14 17:17:00"')
    if check_time.tzinfo is None:
        check_time = check_time.replace(tzinfo=korea_time)
    return check_time.astimezone(timezone.utc)


def display_time(seconds):
    """초 단위 시각을 한국 시각으로 바꿉니다. 자정 전후를 구분하도록 날짜도 붙입니다."""
    return datetime.fromtimestamp(seconds, korea_time).strftime("%m-%d %H:%M:%S")


def read_station(station_id, check_time):
    """관측소 한 곳의 파일을 읽습니다. 센서 번호가 같아도 다른 관측소와 섞이지 않습니다."""
    start_time = check_time - timedelta(hours=24)
    records_by_sensor = defaultdict(list)
    counts = Counter()

    # 파일명은 UTC(협정 세계시) 기준입니다. 최근 24시간은 어제와 오늘 파일에 걸칠 수 있습니다.
    for file_date in (start_time.date(), check_time.date()):
        file_path = data_folder / f"tms_{station_id}_{file_date}.jsonl"
        if not file_path.is_file():
            continue

        with file_path.open("rb") as source_file:
            for line_number, line in enumerate(source_file, start=1):
                # 수집기가 마지막 줄을 아직 다 쓰지 않았으면 다음 검사에서 읽습니다.
                if not line.endswith(b"\n"):
                    counts["pending"] += 1
                    break
                try:
                    record = json.loads(line)
                    received_at = datetime.fromisoformat(record["received_at"])
                    if received_at.tzinfo is None:
                        raise ValueError("수신 시각에 시간대가 없습니다.")
                    # 검사 시각 이후에 받은 데이터가 과거 결과에 섞이지 않게 합니다.
                    if not start_time <= received_at < check_time:
                        continue

                    sensor_id = record["sensor_id"]
                    data = record["data"]
                    if record["station_id"] != station_id or type(sensor_id) is not int:
                        raise ValueError("관측소 또는 센서 번호를 확인하세요.")
                    if record["topic"] != f"tms-v2/{station_id}/{sensor_id}":
                        raise ValueError("MQTT 주제와 관측소·센서 번호가 다릅니다.")
                    if type(data["time"]) not in (int, float) or not math.isfinite(data["time"]):
                        raise ValueError("원천 시각이 올바르지 않습니다.")
                    datetime.fromtimestamp(data["time"], timezone.utc)
                    if "end" in data:
                        if type(data["end"]) not in (int, float) or not math.isfinite(data["end"]):
                            raise ValueError("집계 종료 시각이 올바르지 않습니다.")
                        datetime.fromtimestamp(data["end"], timezone.utc)
                    value = data["value"]
                    if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):
                        raise ValueError("측정값 형식을 확인하세요.")
                except (KeyError, TypeError, ValueError, OverflowError, OSError) as error:
                    counts["invalid"] += 1
                    if counts["invalid"] <= 3:
                        print(f"확인 필요 | {file_path.name} {line_number}행 | {error}")
                    continue

                # 딕셔너리의 키는 센서 번호, 값은 (수신 시각, 측정 정보) 쌍의 목록입니다.
                records_by_sensor[sensor_id].append((received_at.timestamp(), data))
                counts["records"] += 1

    return records_by_sensor, counts


def check_sensor(station_id, sensor_id, records, check_time):
    """센서 하나의 과거 갱신 공백과 검사 시점의 최신성을 별도로 계산합니다."""
    source_times = set()
    received_times = []
    delays = []
    window_ends = []
    null_count = 0

    for received_time, data in records:
        # 새 메시지가 와도 집계 구간이 그대로일 수 있어서 세 시각을 따로 보관합니다.
        source_times.add(data["time"])
        received_times.append(received_time)
        delays.append(received_time - data["time"])
        if "end" in data:
            window_ends.append(data["end"])
        if data["value"] is None:  # 0은 실제로 받은 숫자이므로 결측으로 세지 않습니다.
            null_count += 1

    # 1. 늦게 도착한 기록이 있어도 가장 최근 시각은 각각의 최댓값입니다.
    last_source_time = max(source_times)
    last_received_time = max(received_times)
    source_age = check_time.timestamp() - last_source_time
    receipt_age = check_time.timestamp() - last_received_time

    # 2. 고유한 원천 시각끼리 비교합니다. 같은 시각에 다시 온 메시지는 갱신 1회로 봅니다.
    sorted_times = sorted(source_times)
    intervals = []
    for index in range(1, len(sorted_times)):
        intervals.append(sorted_times[index] - sorted_times[index - 1])

    gaps = []
    interval_text = "간격 계산 보류"
    gap_text = "공백 판정 보류"
    status = "자료 부족"
    if intervals:
        typical_interval = median(intervals)
        interval_text = f"중앙값 {typical_interval:g}초 | 최대 {max(intervals):g}초"

    # 간격 두 개(서로 다른 시각 세 개) 이상일 때부터 임시 기준을 적용합니다.
    if len(intervals) >= 2:
        threshold = typical_interval * gap_multiplier
        for index, duration in enumerate(intervals):
            if duration >= threshold:
                gaps.append((sorted_times[index], sorted_times[index + 1], duration))
        gap_text = f"공백 {len(gaps)}회"

        # 3. 지금도 오래된 상태인지, 과거에 공백이 있었지만 갱신이 재개됐는지 구분합니다.
        if source_age < 0:
            status = "원천 시각 확인"
        elif receipt_age >= threshold:
            status = "장시간 미수신"
        elif source_age >= threshold:
            status = "원천 갱신 지연"
        elif gaps:
            status = "갱신 재개"
        else:
            status = "최근 갱신"

    # 고정 집계 데이터는 실제 집계 종료 시각도 표시합니다. 최신 메시지가 새 집계를 뜻하진 않습니다.
    window_text = f" | 집계 종료 {display_time(max(window_ends))}" if window_ends else ""
    label = f"{station_id}/{sensor_id}"
    print(f"{label} | {status} | {len(records)}건 | {gap_text} | {interval_text}")
    print(f"  원천 갱신 {display_time(last_source_time)} ({source_age:.0f}초 전)"
          f" | EC2 수신 {display_time(last_received_time)} ({receipt_age:.0f}초 전)")
    print(f"  수신 지연 중앙값 {median(delays):.2f}초 | null {null_count}건{window_text}")
    for start, end, duration in gaps:
        print(f"  공백 {display_time(start)} → {display_time(end)} | {duration:g}초")
    return status, len(gaps), null_count


def main():
    check_time = get_check_time()
    start_time = check_time - timedelta(hours=24)
    print(f"검사 범위 (한국 시각) {display_time(start_time.timestamp())}부터 "
          f"{display_time(check_time.timestamp())} 직전까지")

    # 수집기와 같은 지도에서 전체 관측소를 가져와 파일이 없는 곳도 표시합니다.
    with map_path.open(encoding="utf-8-sig") as map_file:
        points = json.load(map_file)["features"]
    station_ids = sorted({int(point["properties"]["id"]) for point in points})
    if not station_ids:
        raise SystemExit("지도에서 관측소를 찾지 못했습니다.")

    totals = Counter()
    statuses = Counter()
    for station_id in station_ids:
        records_by_sensor, counts = read_station(station_id, check_time)
        totals.update(counts)
        if not records_by_sensor:
            print(f"\n관측소 {station_id} | 검사 기간에 유효한 수신 기록 없음")
            continue
        totals["stations"] += 1
        print(f"\n관측소 {station_id} | {counts['records']:,}건 | 센서 {len(records_by_sensor)}종")

        # 한 번이라도 수신된 모든 센서를 검사합니다. 한 번도 수신되지 않은 번호는 별도 목록이 필요합니다.
        for sensor_id, records in sorted(records_by_sensor.items()):
            status, gap_count, null_count = check_sensor(station_id, sensor_id, records, check_time)
            statuses[status] += 1
            totals["pairs"] += 1
            totals["gaps"] += gap_count
            totals["nulls"] += null_count

    print(f"\n수신 관측소 {totals['stations']}/{len(station_ids)}곳 | 수신 조합 {totals['pairs']}개"
          f" | 전체 {totals['records']:,}건")
    print(f"센서별 공백 합계 {totals['gaps']}회 | null {totals['nulls']}건"
          f" | 형식 오류 {totals['invalid']}건 | 끝줄 보류 {totals['pending']}건")
    print(" | ".join(f"{status} {count}개" for status, count in sorted(statuses.items())))


if __name__ == "__main__":
    main()
