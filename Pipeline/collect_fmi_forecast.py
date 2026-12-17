"""EC2의 핀란드 기상청 지점 예보 수집과 읽기 전용 검증 명령."""
import argparse
import json
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime

from Collector.fmi_forecast import FIELDS, decode_forecast, download_runs, station_coordinates, utc_time
from Storage.forecast_history import DATABASE, open_database, read_run, save_run


def collect(database, stations):
    latest_end = None
    for metadata, raw in download_runs(stations):
        records = decode_forecast(raw, metadata, stations)
        if latest_end is None:
            latest_end = utc_time(metadata["last_valid"])
            if latest_end <= datetime.now(UTC):
                raise ValueError("미래 예보가 없습니다.")
        added = save_run(database, metadata, stations, FIELDS, raw, records)
        print("모델", metadata["origin_at"], "|", len(stations), "곳", len(records), "행",
              "| 새 판본" if added else "| 기존 판본 유지")
    if latest_end is None:
        raise ValueError("예보 응답 없음")
    print("수집 완료", DATABASE)


def check(database, stations, all_runs=False):
    # 평소에는 최근 두 판을 원본에서 재구성하고, --all은 전체 이력을 검증한다.
    if database.execute("PRAGMA quick_check").fetchone()[0] != "ok" or database.execute(
        "PRAGMA foreign_key_check"
    ).fetchone():
        raise ValueError("데이터베이스 무결성 확인 필요")
    runs = database.execute("SELECT run_id FROM forecast_runs ORDER BY origin_at DESC, run_id DESC").fetchall()
    if not runs:
        raise ValueError("저장한 예보가 없습니다.")
    total = database.execute("SELECT count(*) FROM forecast_values").fetchone()[0]
    print("누적 판본", len(runs), "| 전체", total, "행")
    for index, (run_id,) in enumerate(runs if all_runs else runs[:2]):
        info, raw, original, records = read_run(database, run_id)
        fields = json.loads(info["fields"])
        if decode_forecast(raw, info, original, fields) != records:
            raise ValueError(f"원본 복구 불일치 | {run_id}")
        if index == 0 and (stations != original or utc_time(info["last_valid"]) <= datetime.now(UTC)):
            raise ValueError("최신 판본의 대상 지점 또는 남은 예보 기간 확인 필요")
        print("모델 기준", info["origin_at"], "| 결과 생성", info["result_at"] or "미확인",
              "| 최초 수신", info["received_at"])
        print("대상", info["first_valid"], "~", info["last_valid"], "|", len(original), "곳",
              len(records), "행", len(fields), "항목 | 원본 일치")
        missing = dict.fromkeys(fields, 0)
        for _, _, readings in records:
            for field, value in json.loads(readings).items():
                missing[field] += int(value is None)
        print("결측 행 수", {name: count for name, count in missing.items() if count})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="조회 없이 SQLite 원본과 저장값 대조")
    parser.add_argument("--all", action="store_true", help="--check에서 과거 판본까지 모두 검사")
    parser.add_argument("--check-config", action="store_true", help="지도와 관측소 설정만 대조")
    args = parser.parse_args()
    if args.all and not args.check:
        parser.error("--all은 --check와 함께 사용하세요.")
    stations = station_coordinates()
    if args.check_config:
        print("FMI 예보", len(stations), "곳", sorted(stations), "|", len(FIELDS), "항목")
    elif args.check:
        with closing(sqlite3.connect(DATABASE.as_uri() + "?mode=ro", uri=True)) as database:
            check(database, stations, args.all)
    else:
        if not sys.platform.startswith("linux"):
            parser.error("수집은 EC2에서 실행하세요. PC에서는 --check-config로 확인할 수 있습니다.")
        import fcntl
        # 수동 명령과 타이머가 겹쳐도 동일한 배치는 하나만 실행한다.
        DATABASE.parent.mkdir(parents=True, exist_ok=True)
        with (DATABASE.parent / "collect.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SystemExit("이미 FMI 예보 수집 중입니다.")
            with closing(open_database()) as database:
                collect(database, stations)


if __name__ == "__main__":
    main()
