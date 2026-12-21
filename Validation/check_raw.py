"""PC의 Data/raw에서 날짜별 원본과 SQLite 복구 결과를 읽기 전용으로 검사한다."""
import argparse
import json
import math
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import median

# 기존 파일 실행 명령과 프로젝트 루트의 python -m 명령을 모두 지원한다.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Config.settings import ARCHIVE_START, DATA, DATABASE_FILES, MESSAGE_SOURCE, SOURCES, load_stations
from Storage.archive import (
    ERRORS, RAW_FOLDER, archive_digest, check_message_folder, raw_directory, read_manifest, snapshot,
)
from Storage.sqlite_archive import database_state, read_only
from Storage.sqlite_sync import database_bundles

korea_time = timezone(timedelta(hours=9))

# 실측 주기와 비교할 임시 점검 기준입니다. 공백만으로 장비 고장이나 기록 유실을 확정하지 않습니다.
gap_multiplier = 2


def read_arguments(source):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DATA, help="프로젝트의 Data 폴더")
    if source is None:
        parser.add_argument("--source", choices=[*ARCHIVE_START, *DATABASE_FILES],
                            help="생략하면 모든 자료를 검사합니다.")
    else:
        parser.set_defaults(source=source.name)
    period = parser.add_mutually_exclusive_group()
    period.add_argument("--date", type=date.fromisoformat, help="UTC 수신 날짜 YYYY-MM-DD")
    period.add_argument("--at", type=datetime.fromisoformat, help="직전 24시간의 종료 시각. 시간대 생략 시 한국 시각")
    parser.add_argument("--sensors", action="store_true", help="관측소와 센서별 상세 결과를 표시합니다.")
    options = parser.parse_args()
    if options.source in DATABASE_FILES and (options.at or options.date):
        parser.error("SQLite는 누적 DB를 검사합니다. --date와 --at을 빼고 실행하세요.")
    if options.at and options.source == MESSAGE_SOURCE:
        parser.error("공지는 UTC 수신일 기준입니다. --date YYYY-MM-DD를 사용하세요.")
    return options


def periods(data_dir, source_name, options):
    # --at은 기존 교통 검사와 동일하게 종료 시각을 제외한다.
    if options.at:
        end = options.at if options.at.tzinfo else options.at.replace(tzinfo=korea_time)
        yield end.astimezone(timezone.utc)
        return

    # 백업만 있고 복구가 빠진 날짜도 찾는다. 수집을 시작하기 전의 기상 자료는 생성하지 않는다.
    days = set()
    for section in (RAW_FOLDER, "archive"):
        for path in (data_dir / section / source_name).glob("????-??-??"):
            if path.is_dir():
                days.add(date.fromisoformat(path.name))
    if options.date:
        days.intersection_update({options.date})
    for day in sorted(days):
        yield datetime.combine(day + timedelta(days=1), datetime.min.time(), timezone.utc)


def station_files(data_dir, source, day):
    """PC에 저장한 원본을 백업 당시의 파일 목록과 대조한다."""
    folder = raw_directory(data_dir, source.name, day)
    bundle = data_dir / "archive" / source.name / str(day)
    if not folder.is_dir():
        raise ValueError(f"원본 폴더 없음 | {folder}")

    if bundle.exists():
        manifest = read_manifest(bundle, expected=(source.name, day))
        # 1판과 2판 모두 파일명에 백업 당시의 관측소 번호가 있다.
        files = manifest["files"]
    else:
        print(f"백업 없음 | {folder} | 현재 설정으로 검사하며 원본 일치 여부는 미확인")
        files = {source.filename(number, day): None for number in load_stations(source.name)}

    snapshot(folder, set(files))
    paths = {}
    for name, details in files.items():
        path = folder / name
        if details and archive_digest(path) != details["sha256"]:
            raise ValueError(f"백업과 내용 불일치 | {path}")
        paths[int(name.split("_")[1])] = path
    return paths


def display_time(seconds):
    """초 단위 시각을 한국 시각으로 바꿉니다. 자정 전후를 구분하도록 날짜도 붙입니다."""
    return datetime.fromtimestamp(seconds, korea_time).strftime("%m-%d %H:%M:%S")


def read_station(source, station_id, files, check_time, *, skip_retained=False):
    """관측소 한 곳의 파일을 읽습니다. 센서 번호가 같아도 다른 관측소와 섞이지 않습니다."""
    start_time = check_time - timedelta(hours=24)
    records_by_sensor = defaultdict(list)
    counts = Counter()

    # 조회 범위가 UTC 자정을 넘으면 각 날짜에 속한 파일을 한 번씩 읽는다.
    for file_date, file_path in files:
        with file_path.open("rb") as source_file:
            for line_number, line in enumerate(source_file, start=1):
                # 마감된 파일에서 끝나지 않은 줄은 오류로 집계합니다.
                if not line.endswith(b"\n"):
                    counts["pending"] += 1
                    break
                try:
                    record = json.loads(line)
                    received_at = datetime.fromisoformat(record["received_at"])
                    if received_at.tzinfo is None:
                        raise ValueError("수신 시각에 시간대가 없습니다.")
                    if received_at.astimezone(timezone.utc).date() != file_date:
                        raise ValueError("파일 날짜와 UTC 수신 날짜가 다릅니다.")
                    # 검사 시각 이후에 받은 데이터가 과거 결과에 섞이지 않게 합니다.
                    if not start_time <= received_at < check_time:
                        continue

                    sensor_id = record["sensor_id"]
                    data = record["data"]
                    if record[source.station_field] != station_id or type(sensor_id) is not int:
                        raise ValueError("관측소 또는 센서 번호를 확인하세요.")
                    if record["topic"] != f"{source.topic}/{station_id}/{sensor_id}":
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
                    # 재접속 때 브로커가 보내는 보관본은 새 갱신으로 계산하지 않는다.
                    if skip_retained and record.get("retained"):
                        counts["retained"] += 1
                        continue
                except (KeyError, TypeError, ValueError, OverflowError, OSError) as error:
                    counts["invalid"] += 1
                    if counts["invalid"] <= 3:
                        print(f"확인 필요 | {file_path.name} {line_number}행 | {error}")
                    continue

                # 딕셔너리의 키는 센서 번호, 값은 (수신 시각, 측정 정보) 쌍의 목록입니다.
                records_by_sensor[sensor_id].append((received_at.timestamp(), data))
                counts["records"] += 1

    return records_by_sensor, counts


def check_sensor(station_id, sensor_id, records, check_time, detailed):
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

    if not detailed:
        return status, len(gaps), null_count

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


def check_period(data_dir, source, end, detailed):
    start = end - timedelta(days=1)
    # 종료 시각이 자정이면 다음 날짜 파일을 열지 않는다.
    days = {start.date(), (end - timedelta(microseconds=1)).date()}
    by_station = defaultdict(list)
    for day in sorted(days):
        for station, path in station_files(data_dir, source, day).items():
            by_station[station].append((day, path))

    totals = Counter()
    statuses = Counter()
    for station, files in sorted(by_station.items()):
        readings, counts = read_station(source, station, files, end)
        totals.update(counts)
        if not readings:
            print(f"관측소 {station} | 검사 기간에 유효한 수신 기록 없음")
            continue
        totals["stations"] += 1
        if detailed:
            print(f"관측소 {station} | {counts['records']:,}건 | 센서 {len(readings)}종")

        # 출력 여부와 관계없이 모든 관측소의 모든 수신 센서를 검사한다.
        for sensor, records in sorted(readings.items()):
            status, gap_count, null_count = check_sensor(station, sensor, records, end, detailed)
            statuses[status] += 1
            totals["pairs"] += 1
            totals["gaps"] += gap_count
            totals["nulls"] += null_count

    if detailed:
        print(" | ".join(f"{label} {count}개" for label, count in sorted(statuses.items())))
    print(f"{source.name} | UTC {start.date()} | 수신 관측소 {totals['stations']}/{len(by_station)}곳"
          f" | 수신 조합 {totals['pairs']}개 | 전체 {totals['records']:,}건")
    print(f"  센서별 공백 합계 {totals['gaps']:,}회 | null {totals['nulls']}건"
          f" | 형식 오류 {totals['invalid']}건 | 끝줄 미완성 {totals['pending']}건")
    # 갱신 공백은 조사할 신호다. 파일 손상이나 필수 관측소 누락과 구분한다.
    valid = (totals["stations"] == len(by_station) and not totals["invalid"] and not totals["pending"])
    return totals["records"], valid


def main(source=None):
    options = read_arguments(source)
    # --at은 연속 24시간 센서 검사다. 기본 전체 검사에는 일별 공지까지 포함한다.
    sources = [options.source] if options.source else list(SOURCES if options.at else ARCHIVE_START)
    if not options.source and not options.at and not options.date:
        sources.extend(DATABASE_FILES)
    message_keys = set()
    print("PC 검사 경로 |", options.data_dir / RAW_FOLDER)
    checked = failed = total = 0
    for selected in sources:
        if selected in DATABASE_FILES:
            # 날짜별 파일을 합친 결과가 최신 검증 목록의 모든 행과 일치해야 한다.
            target = options.data_dir / RAW_FOLDER / selected / DATABASE_FILES[selected]
            if not options.source and not target.exists() and not (options.data_dir / "archive" / selected).exists():
                continue
            checked += 1
            try:
                bundles, _ = database_bundles(options.data_dir, selected)
                with closing(read_only(target)) as database:
                    actual = database_state(database, selected)
                if actual != bundles[-1]["state"]:
                    raise ValueError("SQLite 원본과 마감 목록 불일치")
                counts = {name: details["rows"] for name, details in actual["tables"].items()}
                # 모델 판본은 메타데이터이므로 지점별 값 행 수와 중복 합산하지 않는다.
                total += counts.get("history", counts.get("forecast_values", counts.get("gaps", 0)))
                print(f"{selected} | {bundles[-1]['period']} | {counts} | SQLite 원본 일치")
            except (*ERRORS, sqlite3.Error) as error:
                print(f"검사 실패 | {selected} | {error}")
                failed += 1
            continue
        for end in periods(options.data_dir, selected, options):
            checked += 1
            if options.at:
                print(f"한국 시각 {display_time(end.timestamp() - 86400)}부터 "
                      f"{display_time(end.timestamp())} 직전까지")
            try:
                if selected == MESSAGE_SOURCE:
                    day = end.date() - timedelta(days=1)
                    bundle = options.data_dir / "archive" / selected / str(day)
                    folder = raw_directory(options.data_dir, selected, day)
                    manifest = read_manifest(bundle, expected=(selected, day))
                    count = check_message_folder(folder, manifest, message_keys)
                    print(f"{selected} | UTC {day} | 공지 {count}건 | 중복 0건 | 원본 일치")
                    valid = True
                else:
                    count, valid = check_period(options.data_dir, SOURCES[selected], end,
                                                options.sensors or bool(options.at))
                total += count
                failed += int(not valid)
            except ERRORS as error:
                print(f"검사 실패 | {selected} | {error}")
                failed += 1
    if not checked:
        print("검사할 자료 없음 | 복구할 자료 종류와 UTC 날짜를 확인하세요.", options.date or "")
        return 1
    print(f"검사 {checked}묶음 | 전체 {total:,}건 | 실패 {failed}묶음")
    return int(failed > 0)


if __name__ == "__main__":
    raise SystemExit(main())
