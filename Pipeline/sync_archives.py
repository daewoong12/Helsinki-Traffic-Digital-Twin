"""EC2에서 마감한 날짜를 PC의 압축본과 원본 폴더에 동기화한다."""
import logging
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone

from Config.settings import DATA, SOURCES
from Storage.archive import (
    ARCHIVE, MANIFEST, ERRORS, read_manifest, raw_directory,
    snapshot, staging_directory, verify_archive, verify_contents,
)
from Storage.sync import archive_inventory, check_file, download_bundle

# 두 자료가 모두 EC2에서 압축되기 시작한 UTC 날짜입니다.
FIRST_DAY = date(2026, 12, 16)


def sync_one(index, source, day):
    key = f"./{source}/{day}"
    if f"{key}/{MANIFEST}" not in index or f"{key}/{ARCHIVE}" not in index:
        raise ValueError("EC2 압축본 또는 검증 목록이 아직 없습니다.")
    digest = index[f"{key}/{MANIFEST}"]
    size = int(index[f"{key}/{ARCHIVE}"])
    bundle = DATA / "archive" / source / str(day)
    # PC 원본 경로는 Storage/archive.py에 정의된 공통 함수로 정합니다.
    raw_folder = raw_directory(DATA, source, day)

    # 임시 폴더에서 검증을 통과한 경우에만 날짜 폴더를 확정합니다.
    if not bundle.exists():
        with staging_directory(bundle, size) as temporary:
            download_bundle(source, day, temporary)
            check_file(temporary / MANIFEST, digest)
            manifest = verify_archive(temporary, expected=(source, day))
        action = "다운로드"
    else:
        check_file(bundle / MANIFEST, digest)
        manifest = read_manifest(bundle, expected=(source, day))
        action = "기존"

    # 이미 받은 압축본만 있어도 인터넷 재전송 없이 복구합니다.
    files = manifest["files"]
    if not raw_folder.exists():
        verify_contents(bundle / ARCHIVE, files, raw_folder)
        logging.info("복구 완료 | %s | %s", source, day)
    else:
        # 기존 원본은 목록과 용량을 확인합니다. 전체 해시 검사는 Validation.check_raw에서 합니다.
        states = snapshot(raw_folder, set(files))
        if any(states[name][0] != files[name]["bytes"] for name in files):
            raise ValueError(f"원본 크기 불일치 | {raw_folder}")
    return action


def main():
    log_dir = DATA / "archive"
    log_dir.mkdir(parents=True, exist_ok=True)
    handlers = [logging.FileHandler(log_dir / "sync.log", encoding="utf-8")]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(message)s")
    logging.info("동기화 시작")
    try:
        index = archive_inventory()
    except (OSError, ValueError, subprocess.SubprocessError):
        logging.exception("EC2 목록 조회 실패")
        return 1

    # 서버 압축에 여유를 두고 한국 오전 9시 30분부터 전날을 포함합니다.
    end = (datetime.now(timezone.utc) - timedelta(minutes=30)).date()
    day = FIRST_DAY
    counts = {"다운로드": 0, "기존": 0, "실패": 0}
    while day < end:
        for source in SOURCES:
            try:
                action = sync_one(index, source, day)
                counts[action] += 1
                if action == "다운로드":
                    logging.info("다운로드 완료 | %s | %s", source, day)
            except (*ERRORS, subprocess.SubprocessError) as error:
                logging.error("실패 | %s | %s | %s", source, day, error)
                counts["실패"] += 1
        day += timedelta(days=1)

    logging.info("다운로드 %d | 기존 %d | 실패 %d",
                 counts["다운로드"], counts["기존"], counts["실패"])
    return int(counts["실패"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
