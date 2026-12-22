"""PC에서 마감한 차량 이력을 받고, 원본을 바꾸지 않고 방향별 5분 보완표를 갱신한다."""
import argparse
import csv
import hashlib
import json
import logging
import sys
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta
from io import StringIO
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from Config.settings import DATA, RING1
from Pipeline.download_tms_history import prepare_stations, process_file
from Pipeline.prepare_tms_history import OUTPUT
from Storage.archive import file_state
from Storage.tms_history import HELSINKI, HISTORY, csv_name, read_stations
from Validation.check_ring1_gaps import (
    MOVING, collect_updates, direction_windows, gap_details, hourly_report, read_passages, utc_text,
)

KOREA = ZoneInfo("Asia/Seoul")
ONE_DAY = timedelta(days=1)
TABLE = OUTPUT / "ring1_5min.csv"
COLUMNS = ("station_id", "direction", "start_utc", "end_utc", "source", "mean_speed_kmh",
           "mqtt_flow_vph", "fixed_vehicle_count", "measured_at", "received_at",
           "mqtt_reason", "csv_status", "assessment", "calculated_at")


def release_day(now):
    # 한국 16:30 회차에서 헬싱키 전날 자료를 받는다. 자정 뒤 로그인도 직전 회차부터 잇는다.
    local = now.astimezone(KOREA)
    last_run = datetime.combine(local.date(), time(16, 30), KOREA)
    if local < last_run:
        last_run -= ONE_DAY
    return last_run.astimezone(HELSINKI).date() - ONE_DAY


def download_missing(stations, start, end):
    # PC가 꺼졌거나 공개가 늦은 날까지 다시 찾는다. 이미 확정된 폴더는 재요청하지 않는다.
    failed = downloaded = records = 0
    day = end
    while day >= start:
        for station in stations:
            if day < station.first_day or (HISTORY / str(day) / str(station.station_id)).is_dir():
                continue
            status, count = process_file(station, day, verify_only=False)
            if status in ("신규", "재검증") and count:
                downloaded += int(status == "신규")
                records += count
                logging.info("통과 기록 | %s %s %s %d행", day, station.station_id, status, count)
            else:
                failed += 1
                logging.warning("미확보 | %s %s %s", day, station.station_id, status)
        day -= ONE_DAY
    logging.info("헬싱키 %s ~ %s | 신규 %d개 %d행 | 미확보 %d개", start, end, downloaded, records, failed)
    return failed


def analysis_rows(stations, moving, receipts, windows, passages, assessments):
    # 실시간 이동 평균과 사후 계산한 고정 평균은 출처로 구분하고 교통량 단위는 열도 분리한다.
    calculated = datetime.now(UTC).isoformat()
    for number, direction, start, stamp, reason in direction_windows(stations, moving, windows):
        row = dict.fromkeys(COLUMNS)
        row.update(station_id=number, direction=direction, start_utc=utc_text(start),
                   end_utc=utc_text(start + 300), source="missing", mqtt_reason=reason,
                   calculated_at=calculated)
        if stamp is not None:
            speed, flow = MOVING[direction]
            # 두 센서가 모두 실제로 도착한 가장 이른 시각을 보존한다.
            received = max(receipts[number, sensor, stamp] for sensor in (speed, flow))
            row.update(source="mqtt", mean_speed_kmh=moving[number, speed][stamp],
                       mqtt_flow_vph=moving[number, flow][stamp],
                       measured_at=datetime.fromtimestamp(stamp, UTC).isoformat(),
                       received_at=datetime.fromtimestamp(received, UTC).isoformat())
        else:
            status, assessment, count, mean, fetched = gap_details(
                number, direction, start, passages, assessments)
            row.update(csv_status=status, assessment=assessment)
            if assessment == "fixed_only":
                if not fetched or count <= 0 or not isfinite(mean):
                    raise ValueError(f"보완 근거 누락 | {number} {direction} {utc_text(start)}")
                # 과거 차량 기록이 실제로 공개·확보되기 전에는 예측 입력으로 쓰면 안 된다.
                row.update(source="tms_fixed", mean_speed_kmh=round(mean, 6),
                           fixed_vehicle_count=int(count), received_at=fetched)
        yield row


def week_blocks(days):
    # 주 경계의 늦은 수신과 시차를 확인하기 위해 앞뒤 하루도 읽되, 출력 구간은 겹치지 않는다.
    for index in range(0, len(days), 7):
        context = days[max(0, index - 1):index + 8]
        start = datetime.combine(days[index], time.min, UTC)
        yield context, int(start.timestamp()), int((start + timedelta(days=7)).timestamp())


def input_digest(days, stations):
    # 보관 작업과 같은 파일 크기·시각·식별자를 사용한다. 바뀐 주만 본문과 검증 목록을 대조한다.
    states = [str(days), str(stations)]
    for day in days:
        folder = DATA / "raw" / RING1.name / str(day)
        manifest = DATA / "archive" / RING1.name / str(day) / "manifest.json"
        for path in sorted(folder.glob("*.jsonl")):
            states.append((path.name, file_state(path)))
        if manifest.exists():
            states.append((str(day), file_state(manifest)))
    # 헬싱키 자정은 UTC 기준 전날 저녁이다. 다음 현지 날짜의 파일도 변경 감시에 포함한다.
    for day in [*days, days[-1] + ONE_DAY]:
        for station in stations:
            folder = HISTORY / str(day) / str(station.station_id)
            if folder.exists():
                path = folder / (csv_name(station, day) + ".gz")
                states.append((path.name, file_state(path), file_state(folder / "manifest.json")))
    return hashlib.sha256(json.dumps(states).encode()).hexdigest()


def build_block(days, start, stop, stations):
    receipts = {}
    _, _, moving, fixed, common = collect_updates(days, stations, False, received_times=receipts)
    passages = read_passages(stations, common)
    _, _, assessments = hourly_report(stations, fixed, common, passages)
    windows = range(max(common.start, start), min(common.stop, stop), 300)
    buffer = StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=COLUMNS, lineterminator="\n")
    counts = Counter()
    for row in analysis_rows(stations, moving, receipts, windows, passages, assessments):
        writer.writerow(row)
        counts[row["source"]] += 1
    if not windows or counts.total() != len(windows) * len(stations) * len(MOVING):
        raise ValueError(f"관측소·방향·5분 구간 수 불일치 | {utc_text(start)}")
    return buffer.getvalue().encode("utf-8"), dict(counts)


def update_table(days, stations, table, *, rebuild=False):
    # 보완표 한 곳만 사용한다. 색인은 재계산을 줄이기 위한 값으로 없어도 원본에서 다시 만들 수 있다.
    table.parent.mkdir(parents=True, exist_ok=True)
    index = table.with_suffix(".index.json")
    previous = {}
    if not rebuild and table.exists() and index.exists():
        previous = json.loads(index.read_bytes())
    blocks = {}
    totals = Counter()
    with TemporaryDirectory(dir=table.parent) as temporary:
        staged = Path(temporary) / table.name
        staged_index = Path(temporary) / index.name
        with staged.open("wb") as destination:
            destination.write((",".join(COLUMNS) + "\n").encode())
            for context, start, stop in week_blocks(days):
                key = utc_text(start)
                digest = input_digest(context, stations)
                saved = previous.get(key)
                content = None
                if saved and saved["inputs"] == digest:
                    # 이전 보완표의 해당 부분까지 일치할 때만 그대로 사용한다.
                    with table.open("rb") as source:
                        source.seek(saved["offset"])
                        candidate = source.read(saved["size"])
                    if hashlib.sha256(candidate).hexdigest() == saved["sha256"]:
                        content, counts = candidate, saved["counts"]
                if content is None:
                    logging.info("분석 시작 | %s ~ %s (주변 수신일 포함)", context[0], context[-1])
                    content, counts = build_block(context, start, stop, stations)
                    if input_digest(context, stations) != digest:
                        raise ValueError("분석 중 원본이 바뀌었습니다. 다음 회차에서 다시 확인합니다.")
                totals.update(counts)
                blocks[key] = dict(inputs=digest, offset=destination.tell(), size=len(content),
                                   sha256=hashlib.sha256(content).hexdigest(), counts=counts)
                destination.write(content)
        # 중간 실패 시 기존 보완표를 유지한다. 표와 색인의 교체 사이에 중단돼도 해시로 검출한다.
        staged_index.write_text(json.dumps(blocks, indent=2), encoding="utf-8")
        staged.replace(table)
        staged_index.replace(index)
    logging.info("방향별 5분 %d개 | 실시간 %d | 통과 이력 보완 %d | 미확인 %d",
                 totals.total(), totals["mqtt"], totals["tms_fixed"], totals["missing"])
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="네트워크 없이 PC에 있는 파일만 사용")
    parser.add_argument("--rebuild", action="store_true", help="기존 색인을 사용하지 않고 전 기간 재계산")
    options = parser.parse_args()
    HISTORY.mkdir(parents=True, exist_ok=True)
    handlers = [logging.FileHandler(HISTORY / "sync.log", encoding="utf-8")]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, handlers=handlers, format="%(asctime)s %(levelname)s %(message)s")
    logging.info("차량 이력 동기화 시작 | 오프라인 %s", options.offline)
    try:
        now = datetime.now(UTC)
        available = sorted({date.fromisoformat(path.name) for section in ("raw", "archive")
                            for path in (DATA / section / RING1.name).glob("????-??-??") if path.is_dir()})
        if not available or available[-1] >= now.date():
            raise ValueError("PC의 마감된 UTC 수신 날짜를 확인하세요.")
        if not options.offline:
            prepare_stations()
        stations = read_stations()
        failed = 0
        if not options.offline:
            start = datetime.combine(available[0], time.min, UTC).astimezone(HELSINKI).date()
            failed = download_missing(stations, start, release_day(now))
        # 뒤늦게 공개된 일부 파일은 반영하되, PC 원본 날짜가 통째로 빠지면 공백으로 오판하지 않는다.
        if len(available) != (available[-1] - available[0]).days + 1:
            raise ValueError("PC에 중간 수신일이 없습니다. Traffic-Archive-Sync 로그를 확인하세요.")
        update_table(available, stations, TABLE, rebuild=options.rebuild)
        if not options.offline and available[-1] < (now - timedelta(minutes=30)).date() - ONE_DAY:
            logging.warning("PC의 최신 교통 마감본 대기 중 | 현재 %s", available[-1])
            return 1
        return int(bool(failed))
    except Exception:
        # 콘솔 없는 Windows 예약 작업에서도 실패 원인과 종료 코드를 남긴다.
        logging.exception("차량 이력 동기화 실패")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
