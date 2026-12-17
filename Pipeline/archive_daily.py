import argparse
import json
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from Config.settings import DATABASE_FILES, MESSAGE_SOURCE, SOURCES, archive_sources
from Pipeline.archive_data import report
from Storage.archive import ERRORS, create_archive, file_state
from Storage.message_archive import message_paths
from Storage.sqlite_archive import archive_database

def signature(data_dir, source, day):
    # 원본과 압축본의 이름, 크기, 수정 시각 등을 비교합니다.
    raw = data_dir / "mqtt" / source
    bundle = data_dir / "archive" / source / str(day)

    if source == MESSAGE_SOURCE:
        # API와 MQTT에 같은 이름의 원본이 있어도 두 경로의 변경을 각각 검출한다.
        paths = message_paths(data_dir, day)
    else:
        pattern = f"{SOURCES[source].prefix}_*_{day}.jsonl"
        paths = {path.name: path for path in raw.glob(pattern)}
    paths.update({path.name: path for path in bundle.iterdir()})

    return json.dumps(
        {name: file_state(path) for name, path in paths.items()},
        sort_keys=True
    )

def archive_day(data_dir, source, day):
    # 압축 폴더에는 두 파일만 허용되므로
    # 완료 기록은 별도로 둡니다.
    state = (
        data_dir
        / "archive_state"
        / source
        / f"{day}.json"
    )

    bundle = data_dir / "archive" / source / str(day)

    # 이전에 압축을 완료했고 파일 상태도 같으면 건너뜁니다.
    if state.is_file() and bundle.is_dir():
        if state.read_text(encoding="utf-8") == signature(
            data_dir, source, day
        ):
            return False

    # 처음이거나 변경된 날짜만 기존 압축·검증 기능에 맡깁니다.
    action, manifest = create_archive(
        data_dir, source, day
    )

    # 완료 상태를 기록할 폴더를 생성합니다.
    state.parent.mkdir(parents=True, exist_ok=True)

    # 기록 도중 중단되어도 완료 파일이 손상되지 않도록 합니다.
    temporary = state.with_suffix(".tmp")

    temporary.write_text(
        signature(data_dir, source, day),
        encoding="utf-8"
    )

    temporary.replace(state)

    report(action, manifest)

    return True

def main():
    parser = argparse.ArgumentParser()

    # 실제 데이터 폴더와 자동 관리 시작 날짜를 입력받습니다.
    parser.add_argument(
        "--data-dir",
        type=Path,
        required=True
    )

    parser.add_argument(
        "--start",
        type=date.fromisoformat,
        required=True
    )

    args = parser.parse_args()

    # 오늘 파일은 수집기가 쓰는 중이므로 어제까지만 처리합니다.
    today = datetime.now(timezone.utc).date()
    day = args.start

    processed = skipped = failed = 0

    while day < today:

        # 새 수집원을 시작하기 전 날짜에 빈 백업을 만들지 않는다.
        for source in archive_sources(day):

            try:
                if archive_day(args.data_dir, source, day):
                    processed += 1
                else:
                    skipped += 1

            except ERRORS as error:
                # 한 종류가 실패해도 다른 종류와 다음 날짜는 처리합니다.
                print(f"실패 | {source} | {day} | {error}")
                failed += 1

        # 다음 날짜로 이동합니다.
        day += timedelta(days=1)

    # 기존 세 수집원과 독립적으로 각 SQLite 사본을 검증한다. 한쪽 실패로 다른 백업을 막지 않는다.
    for source in DATABASE_FILES:
        try:
            created = archive_database(args.data_dir, source, today)
            processed += created
            skipped += int(not created)
        except (*ERRORS, sqlite3.Error) as error:
            print(f"SQLite 실패 | {source} | {error}")
            failed += 1

    print(
        f"처리 {processed} | "
        f"건너뜀 {skipped} | "
        f"실패 {failed}"
    )

    # 실패가 하나라도 있으면 오류 종료 코드를 반환합니다.
    return int(failed > 0)


if __name__ == "__main__":
    raise SystemExit(main())
