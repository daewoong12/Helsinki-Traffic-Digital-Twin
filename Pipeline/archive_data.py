"""마감된 교통·기상·공지 원본을 날짜별로 압축하고 두 파일만으로 검증·복구한다.

프로젝트 최상위 폴더에서 가상환경 Python으로 실행한다.
  python -m Pipeline.archive_data create ring1 --date 2026-12-15
  python -m Pipeline.archive_data create road_weather --since 2026-12-16
  python -m Pipeline.archive_data verify Data/archive/ring1/2026-12-15
  python -m Pipeline.archive_data restore Data/archive/ring1/2026-12-15 Data/raw/ring1/2026-12-15

create는 실행한 컴퓨터의 Data/mqtt에서 읽고 공지는 Data/history도 읽는다. verify와 restore에는
같은 날짜의 raw.tar.gz와 manifest.json 두 파일이 있는 폴더를 지정한다.
"""

import argparse
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

# 기존 파일 실행 명령과 프로젝트 루트의 python -m 명령을 모두 지원한다.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Config.settings import ARCHIVE_START, DATA, DATABASE_FILES
from Storage.archive import ERRORS, create_archive, verify_archive
from Storage.sqlite_archive import verify_database_bundle


def report(action, manifest):
    if "empty_checks" in manifest:
        action += f" | 신규 공지 없음 (API 성공 {len(manifest['empty_checks'])}회)"
    files = manifest["files"]
    lines = sum(details["lines"] for details in files.values())
    size = sum(details["bytes"] for details in files.values())
    print(f"{action} | {manifest['source']} | UTC {manifest['date']} | "
          f"{len(files)}개 | {lines:,}줄 | {size:,}바이트")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="UTC 마감일 압축 또는 기존 묶음 대조")
    create.add_argument("source", choices=ARCHIVE_START)
    create.add_argument("--data-dir", type=Path, default=DATA)
    dates = create.add_mutually_exclusive_group(required=True)
    dates.add_argument("--date", type=date.fromisoformat, help="한 날짜 YYYY-MM-DD")
    dates.add_argument("--since", type=date.fromisoformat, help="이 날짜부터 UTC 어제까지 처리")
    check = commands.add_parser("verify", help="두 파일만으로 압축본 검사")
    check.add_argument("bundle", type=Path)
    restore = commands.add_parser("restore", help="새 폴더로 복구 후 다시 검사")
    restore.add_argument("bundle", type=Path)
    restore.add_argument("destination", type=Path, help="새 폴더. 공지는 기존 폴더도 대조 가능")
    args = parser.parse_args()

    if args.command != "create":
        try:
            output = args.destination if args.command == "restore" else None
            if args.bundle.parent.name in DATABASE_FILES:
                if output:
                    raise ValueError("SQLite는 PC에서 python -B -m Pipeline.sync_archives --offline-databases 로 최초 사본부터 복구하세요.")
                print(f"SQLite 검증 완료 | {args.bundle} | {verify_database_bundle(args.bundle)}")
                return 0
            report("복구 완료" if output else "검증 완료", verify_archive(args.bundle, output))
            return 0
        except (*ERRORS, sqlite3.Error) as error:
            print(f"실패 | {args.bundle} | {error}", file=sys.stderr)
            return 1

    # 누락된 날짜가 있어도 다른 마감일은 보관한다. 실패한 날짜는 종료 코드로 알린다.
    first = args.date or args.since
    last = args.date or datetime.now(timezone.utc).date() - timedelta(days=1)
    if first > last:
        print("마감된 날짜가 없습니다.", file=sys.stderr)
        return 1
    failed = False
    for offset in range((last - first).days + 1):
        day = first + timedelta(days=offset)
        try:
            report(*create_archive(args.data_dir, args.source, day))
        except ERRORS as error:
            print(f"실패 | {args.source} | UTC {day} | {error}", file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
