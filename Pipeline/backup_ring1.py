"""기존 교통 원본 다운로드 및 단일 압축 파일 명령. 공통 압축·검사 규칙을 사용한다."""
import argparse
import logging
import os
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

# 기존 파일 실행 명령과 프로젝트 루트의 python -m 명령을 모두 지원한다.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Config.settings import DATA, RING1
from Storage.archive import ERRORS, expected_names, measure_sources, verify_contents, write_tar
from Storage.sync import download_missing, publish_file, server_hashes

BACKUP_DIR = DATA / "mqtt"
RAW_DIR = BACKUP_DIR / RING1.name


def read_arguments():
    # EC2 수집기와 동일한 UTC 기준으로 오늘 날짜를 구한다.
    today = datetime.now(timezone.utc).date()

    # 터미널에서 전달한 옵션을 읽는 도구를 생성한다.
    parser = argparse.ArgumentParser(description=__doc__)

    # 날짜를 입력하지 않으면 UTC 기준 어제 날짜를 사용한다.
    parser.add_argument(
        "--date",
        type=date.fromisoformat,
        default=today - timedelta(days=1),
        help="백업할 UTC 날짜 YYYY-MM-DD. 생략하면 UTC 어제"
    )

    # 다운로드하지 않고 기존 파일만 검사하는 옵션
    parser.add_argument(
        "--check",
        action="store_true",
        help="기존 원본과 압축본만 검사한다. 다운로드와 로그 파일 기록은 생략한다."
    )

    options = parser.parse_args()

    # 아직 수집 중인 날짜와 미래 날짜는 백업하지 않는다.
    if options.date >= today:
        parser.error(
            "UTC 기준 오늘은 아직 수집 중입니다. 지난 날짜만 선택하세요."
        )

    return options


def backup(day, check_only):
    names = expected_names(BACKUP_DIR.parent, RING1.name, day)
    hashes = server_hashes(day, names)
    logging.info("UTC %s | EC2 관측소 %d곳 확인", day, len(names))
    download_missing(day, hashes, check_only, RAW_DIR)

    # 기존 단일 압축본도 새 백업과 같은 원본 날짜·관측소·파일 검사를 거친다.
    files = measure_sources(RAW_DIR, RING1.name, day, sorted(names))
    if any(files[name]["sha256"] != hashes[name] for name in files):
        raise ValueError("검증 중 원본이 변경되었습니다.")
    destination = BACKUP_DIR / f"ring1_{day}.tar.gz"
    if os.path.lexists(destination):
        if destination.is_symlink() or not destination.is_file():
            raise ValueError(f"일반 압축 파일을 확인하세요. {destination}")
        logging.info("기존 압축본 검사 | %s", destination.name)
        verify_contents(destination, files)
    elif check_only:
        raise ValueError(f"압축본이 없습니다. {destination.name}")
    else:
        with TemporaryDirectory(dir=BACKUP_DIR, prefix=".archive-") as temporary:
            candidate = Path(temporary) / destination.name
            write_tar(candidate, RAW_DIR, names)
            verify_contents(candidate, files)
            publish_file(candidate, destination)
        logging.info("새 압축본 저장 | %s", destination.name)
    for name, details in files.items():
        logging.info("복구 일치 | %s | %s줄", name, f"{details['lines']:,}")
    rows = sum(details["lines"] for details in files.values())
    size = sum(details["bytes"] for details in files.values())
    saved_percent = (1 - destination.stat().st_size / size) * 100
    logging.info("검증 완료 | UTC %s | %d개 | %s줄 | %.2f%% 감소",
                 day, len(names), f"{rows:,}", saved_percent)


def main():
    options = read_arguments()
    handlers = [logging.StreamHandler()]
    # --check는 PC의 원본·압축본·로그를 그대로 둔다.
    if not options.check:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(BACKUP_DIR / "backup_ring1.log", encoding="utf-8"))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=handlers)
    try:
        backup(options.date, options.check)
    except (*ERRORS, subprocess.SubprocessError) as error:
        logging.error("실패 | UTC %s | %s", options.date, error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
