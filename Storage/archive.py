"""UTC 마감 파일을 압축하고 저장 당시의 목록만으로 확인하거나 복구한다."""
import gzip
import hashlib
import json
import os
import re
import shutil
import stat
import tarfile
import zlib
from contextlib import contextmanager, nullcontext
from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from Config.settings import MESSAGE_SOURCE, SOURCES, station_ids
from Storage.message_archive import check_message, empty_day_checks, message_names, message_paths, validate_empty_day

# 1판에는 관측소 목록이 없었다. 당시의 규격만 보존하고 새 백업은 목록을 함께 기록한다.
LEGACY_COUNTS = {"ring1": 10, "road_weather": 5}
ARCHIVE = "raw.tar.gz"
MANIFEST = "manifest.json"
# PC에서 가공 전 원본을 읽고 쓰는 프로그램은 이 폴더 이름을 공유한다.
RAW_FOLDER = "raw"
ERRORS = (OSError, ValueError, TypeError, KeyError, EOFError, tarfile.TarError, zlib.error)


def expected_names(data_dir, source, day):
    return {SOURCES[source].filename(number, day) for number in station_ids(source, data_dir)}


def file_state(path):
    # 링크와 비정상 파일을 거부하고 압축 도중 교체·수정된 파일을 추적한다.
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or not info.st_size:
        raise ValueError(f"비어 있거나 일반 파일이 아닙니다. {path}")
    return info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino


def snapshot(folder, names, *, pattern="*.jsonl"):
    # PC의 날짜 폴더에는 해당 묶음만 있어야 한다. EC2에서는 여러 날짜 중 하루를 고른다.
    actual = {path.name for path in folder.glob(pattern)}
    if actual != names:
        raise ValueError(f"누락 {sorted(names - actual)} | 예상 밖 {sorted(actual - names)}")
    return {name: file_state(folder / name) for name in sorted(names)}


def measure(stream, *, identity=None, output=None, message=None):
    """바이트를 바꾸지 않고 줄 수, 크기, 내용 비교값을 한 번에 계산한다."""
    digest = hashlib.sha256()
    size = lines = 0
    for line in stream:
        lines += 1
        if not line.endswith(b"\n"):
            raise ValueError(f"쓰기가 끝나지 않은 {lines}번째 줄")
        if message:
            check_message(json.loads(line), *message)
        if identity:
            field, station, day = identity
            record = json.loads(line)
            received = datetime.fromisoformat(record["received_at"])
            if (str(record[field]) != station or received.tzinfo is None
                    or received.astimezone(timezone.utc).date() != day):
                raise ValueError(f"원본의 관측소 또는 UTC 수신 날짜 불일치 | {station} | {lines}줄")
        digest.update(line)
        size += len(line)
        if output is not None:
            output.write(line)
    return {"bytes": size, "lines": lines, "sha256": digest.hexdigest()}


def archive_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@contextmanager
def staging_directory(target, needed):
    """같은 파일시스템에서 검증한 폴더만 한 번에 공개한다. 기존 폴더는 보존한다."""
    target.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(target):
        raise FileExistsError(f"기존 경로를 덮어쓰지 않습니다. {target}")
    free = shutil.disk_usage(target.parent).free
    if free < needed:
        raise OSError(f"임시 공간 부족 | 필요 {needed:,}바이트 | 여유 {free:,}바이트")
    with TemporaryDirectory(dir=target.parent, prefix=".work-") as temporary:
        staging = Path(temporary) / "ready"
        staging.mkdir()
        yield staging
        if os.path.lexists(target):
            raise FileExistsError(f"다른 작업이 먼저 저장했습니다. {target}")
        staging.rename(target)


def read_manifest(bundle, *, expected=None):
    # 검증과 복구는 EC2 연결, 관측소 지도, 원래 JSONL 파일에 의존하지 않는다.
    if bundle.is_symlink() or {item.name for item in bundle.iterdir()} != {MANIFEST, ARCHIVE}:
        raise ValueError(f"압축본과 검증 목록 한 쌍을 확인하세요. {bundle}")
    file_state(bundle / MANIFEST)
    file_state(bundle / ARCHIVE)
    manifest = json.loads((bundle / MANIFEST).read_bytes())
    if not isinstance(manifest, dict):
        raise ValueError("검증 목록은 JSON 객체여야 합니다.")
    source_name = manifest["source"]
    day = date.fromisoformat(manifest["date"])
    # 복구·동기화·품질 검사에서 다른 날짜나 종류의 정상 묶음을 잘못 쓰지 않게 한다.
    if expected is not None and (source_name, day) != expected:
        raise ValueError(f"백업 종류 또는 날짜 불일치 | {bundle}")
    files = manifest["files"]
    version = manifest["version"]
    if type(version) is not int or not isinstance(files, dict):
        raise ValueError("검증 목록 형식 또는 파일 수 불일치")
    if source_name == MESSAGE_SOURCE:
        # 3판에서만 수집 확인 근거가 있는 빈 묶음을 허용한다.
        if version != 3 or not set(files) <= message_names(day).keys():
            raise ValueError("공지 검증 목록 버전 또는 파일명 오류")
        if not files:
            validate_empty_day(day, manifest.get("empty_checks"))
        elif "empty_checks" in manifest:
            raise ValueError("무수신 기록과 공지 원본이 함께 있습니다.")
    elif not files:
        raise ValueError("관측소 파일 목록이 비었습니다.")
    else:
        check_station_names(SOURCES[source_name], day, version, files, manifest.get("station_ids"))
    for name, details in files.items():
        if any(type(details[key]) is not int or details[key] <= 0 for key in ("bytes", "lines")):
            raise ValueError(f"크기 또는 줄 수 오류 | {name}")
    if archive_digest(bundle / ARCHIVE) != manifest["archive_sha256"]:
        raise ValueError("압축본 SHA-256 불일치")
    return manifest


def check_station_names(source, day, version, files, station_ids=None):
    if version == 1:
        if len(files) != LEGACY_COUNTS[source.name]:
            raise ValueError("이전 규격 파일 수 불일치")
    elif version == 2:
        # 현재 설정을 읽지 않아야 지점 추가 후에도 이전 날짜를 재생할 수 있다.
        numbers = station_ids
        if (not isinstance(numbers, list) or len(numbers) != len(files)
                or any(type(number) is not int or number <= 0 for number in numbers)
                or set(files) != {source.filename(str(number), day) for number in numbers}):
            raise ValueError("백업 당시 관측소와 파일 목록 불일치")
    else:
        raise ValueError(f"지원하지 않는 검증 목록 버전 | {version}")
    for name, details in files.items():
        if not re.fullmatch(rf"{source.prefix}_[0-9]+_{day}\.jsonl", name):
            raise ValueError(f"허용되지 않은 파일명 | {name}")


def write_tar(path, paths):
    # 기존 단일 파일 백업과 신규 묶음의 압축 방식을 동일하게 유지한다.
    with tarfile.open(path, "x:gz", compresslevel=6) as archive:
        for name in sorted(paths):
            archive.add(paths[name], arcname=name, recursive=False)


def verify_contents(path, files, destination=None, *, message_day=None, previous_keys=None):
    """검증한 파일만 새 폴더에 복구한다. 기존 단일 압축본 검사에도 사용한다."""
    total_bytes = sum(details["bytes"] for details in files.values())
    # 검사만 할 때는 디스크에 원본을 복제하지 않는다.
    workspace = staging_directory(destination, total_bytes) if destination else nullcontext()
    keys = set()
    with workspace as staging:
        seen = set()
        with gzip.open(path, "rb") as uncompressed:
            with tarfile.open(fileobj=uncompressed, mode="r|") as archive:
                for member in archive:
                    name = member.name
                    # 경로 탈출, 링크, 중복 항목을 막고 목록에 있는 일반 파일만 직접 쓴다.
                    if (name not in files or name in seen or not member.isfile()
                            or member.size != files[name]["bytes"]):
                        raise ValueError(f"압축 항목 오류 | {name}")
                    target = (staging / name).open("xb") if staging else nullcontext()
                    with target as output, archive.extractfile(member) as stream:
                        message = (name, message_day, keys) if message_day else None
                        if measure(stream, output=output, message=message) != files[name]:
                            raise ValueError(f"파일 검증 실패 | {name}")
                    if staging:
                        with (staging / name).open("rb") as extracted_file:
                            if measure(extracted_file) != files[name]:
                                raise ValueError(f"저장 후 검증 실패 | {name}")
                    seen.add(name)
            # gzip 끝의 손상까지 확인한다.
            while uncompressed.read(1024 * 1024):
                pass
        if seen != set(files):
            raise ValueError(f"압축 항목 누락 | {sorted(set(files) - seen)}")
        # 날짜 폴더를 확정하기 전에 이전 날짜와 같은 판본이 있는지 검사한다.
        if previous_keys is not None and keys & previous_keys:
            raise ValueError("이전 날짜와 중복된 공지 버전")
    if previous_keys is not None:
        previous_keys.update(keys)


def check_message_folder(folder, manifest, previous_keys=None):
    """이미 복구된 공지는 같은 크기의 변조와 날짜 간 중복까지 확인한다."""
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError(f"공지 원본 폴더 확인 필요 | {folder}")
    files = manifest["files"]
    snapshot(folder, set(files), pattern="*")
    keys = set()
    day = date.fromisoformat(manifest["date"])
    for name, details in files.items():
        with (folder / name).open("rb") as stream:
            if measure(stream, message=(name, day, keys)) != details:
                raise ValueError(f"복구된 공지와 백업 불일치 | {name}")
    if previous_keys is not None:
        if keys & previous_keys:
            raise ValueError("이전 날짜와 중복된 공지 버전")
        previous_keys.update(keys)
    return len(keys)


def verify_archive(bundle, destination=None, *, expected=None, previous_keys=None):
    manifest = read_manifest(bundle, expected=expected)
    message_day = date.fromisoformat(manifest["date"]) if manifest["source"] == MESSAGE_SOURCE else None
    # 같은 공지 폴더를 다시 지정하면 일치 여부만 검사한다. 불완전한 폴더는 보존한다.
    if message_day and destination and os.path.lexists(destination):
        verify_contents(bundle / ARCHIVE, manifest["files"], message_day=message_day)
        check_message_folder(destination, manifest, previous_keys)
    else:
        verify_contents(bundle / ARCHIVE, manifest["files"], destination,
                        message_day=message_day, previous_keys=previous_keys)
    return manifest


def measure_sources(paths, source, day):
    files = {}
    keys = set()
    for name, path in sorted(paths.items()):
        with path.open("rb") as stream:
            if source == MESSAGE_SOURCE:
                files[name] = measure(stream, message=(name, day, keys))
            else:
                identity = (SOURCES[source].station_field, name.split("_")[1], day)
                files[name] = measure(stream, identity=identity)
    return files


def raw_directory(data_dir, source, day):
    """PC 직접 다운로드와 품질 검사가 공유하는 UTC 날짜별 원본 경로."""
    return data_dir / RAW_FOLDER / source / day.isoformat()


def create_archive(data_dir, source, day, *, raw_folder=None):
    if day >= datetime.now(timezone.utc).date():
        raise ValueError("UTC 기준 오늘과 미래 날짜는 처리하지 않습니다.")
    # EC2는 수집 폴더를 읽고, PC에서 직접 받은 파일은 원본 폴더에서 바로 압축한다.
    folder = data_dir / "mqtt" / source if raw_folder is None else raw_folder
    bundle = data_dir / "archive" / source / day.isoformat()
    # 재실행은 당시 파일 집합을 기준으로 원본까지 다시 비교한다.
    existing = verify_archive(bundle, expected=(source, day)) if os.path.lexists(bundle) else None
    if source == MESSAGE_SOURCE:
        if raw_folder is not None:
            raise ValueError("공지 마감은 EC2의 history와 mqtt를 함께 확인합니다.")
        paths = message_paths(data_dir, day)

        def current_state():
            return {name: file_state(path) for name, path in message_paths(data_dir, day).items()}
    else:
        names = set(existing["files"]) if existing else expected_names(data_dir, source, day)
        pattern = f"{SOURCES[source].prefix}_*_{day}.jsonl" if raw_folder is None else "*.jsonl"
        paths = {name: folder / name for name in names}

        def current_state():
            return snapshot(folder, names, pattern=pattern)

    before = current_state()
    if set(paths) != set(before):
        raise ValueError("마감 대상 목록이 변경되었습니다.")
    files = measure_sources(paths, source, day)

    def check_sources():
        if current_state() != before:
            raise ValueError("작업 중 원본이 변경되어 중단합니다.")

    if existing:
        if existing["files"] != files:
            raise ValueError(f"기존 압축본과 원본 불일치 | {bundle}")
        check_sources()
        return "재사용", existing

    if source == MESSAGE_SOURCE:
        extra = {"version": 3}
        if not files:
            extra["empty_checks"] = empty_day_checks(data_dir, day)
    else:
        extra = {"version": 2, "station_ids": sorted(int(name.split("_")[1]) for name in files)}

    # 압축되지 않는 입력도 고려해 원본 크기와 tar·gzip 부가 공간을 먼저 확인한다.
    size = sum(details["bytes"] for details in files.values())
    with staging_directory(bundle, size + size // 100 + 2 * tarfile.RECORDSIZE) as staging:
        archive_path = staging / ARCHIVE
        write_tar(archive_path, paths)
        manifest = {
            **extra, "source": source, "date": day.isoformat(),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "files": files, "archive_sha256": archive_digest(archive_path),
        }
        (staging / MANIFEST).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        if verify_archive(staging) != manifest:
            raise ValueError("검증 목록 저장 결과 불일치")
        check_sources()
    return "생성", manifest
