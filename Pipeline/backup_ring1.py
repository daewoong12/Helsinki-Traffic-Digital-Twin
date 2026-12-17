"""EC2 교통 원본을 직접 받아도 PC의 표준 복구·백업 경로를 사용한다."""
import argparse
import logging
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

# 기존 파일 실행 명령과 프로젝트 루트의 python -m 명령을 모두 지원한다.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Config.settings import DATA, RING1
from Storage.archive import (
    ARCHIVE, ERRORS, create_archive, expected_names, raw_directory, read_manifest, snapshot, verify_contents,
)
from Storage.sync import download_missing, server_hashes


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


def backup(day, check_only, *, data_dir=DATA):
    # 직접 내려받아도 압축본을 복구했을 때와 같은 날짜 폴더를 사용한다.
    folder = raw_directory(data_dir, RING1.name, day)
    bundle = data_dir / "archive" / RING1.name / str(day)
    existing = read_manifest(bundle, expected=(RING1.name, day)) if bundle.exists() else None
    if existing:
        names = set(existing["files"])
    elif check_only:
        raise ValueError(f"압축본이 없습니다. {bundle}")
    else:
        names = expected_names(data_dir, RING1.name, day)

    hashes = server_hashes(day, names)
    logging.info("UTC %s | EC2 관측소 %d곳 확인", day, len(names))
    if existing:
        if any(existing["files"][name]["sha256"] != hashes[name] for name in names):
            raise ValueError("EC2 원본과 기존 압축본이 다릅니다. 기존 파일을 보존합니다.")
        # 한 번 풀면서 검사와 복구를 함께 한다. --check에서는 파일을 쓰지 않는다.
        destination = folder if not check_only and not folder.exists() else None
        verify_contents(bundle / ARCHIVE, existing["files"], destination)
    download_missing(day, hashes, check_only, folder)
    if existing:
        snapshot(folder, names)
    else:
        _, existing = create_archive(data_dir, RING1.name, day, raw_folder=folder)
        if any(existing["files"][name]["sha256"] != hashes[name] for name in names):
            raise ValueError("검증 중 원본이 변경되었습니다.")
    rows = sum(details["lines"] for details in existing["files"].values())
    logging.info("검증 완료 | UTC %s | %d개 | %s줄 | %s", day, len(names), f"{rows:,}", folder)


def main():
    options = read_arguments()
    handlers = [logging.StreamHandler()]
    # --check는 PC의 원본·압축본·로그를 그대로 둔다.
    if not options.check:
        log_dir = DATA / "archive"
        log_dir.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_dir / "backup_ring1.log", encoding="utf-8"))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=handlers)
    try:
        backup(options.date, options.check)
    except (*ERRORS, subprocess.SubprocessError) as error:
        logging.error("실패 | UTC %s | %s", options.date, error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
