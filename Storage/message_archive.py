"""수신일별 교통 공지의 원본 경로, 버전 및 무수신 근거를 확인한다."""
import json
import os
import re
import subprocess
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from Config.settings import MESSAGE_SOURCE, MESSAGE_TOPIC
from Storage.traffic_messages import message_type, utc_time, version_key


def message_names(day):
    # 두 원본은 이름이 같다. 압축 안에서만 수신 경로를 앞에 붙여 충돌을 막는다.
    return {f"{channel}_messages_{day}.jsonl": channel for channel in ("history", "mqtt")}


def message_paths(data_dir, day):
    paths = {}
    for name, channel in message_names(day).items():
        path = data_dir / channel / MESSAGE_SOURCE / f"messages_{day}.jsonl"
        if os.path.lexists(path):
            paths[name] = path
    return paths


def check_message(record, name, day, keys):
    """수집기와 똑같이 사건 번호, 버전, UTC 발표 시각을 하나의 키로 본다."""
    try:
        if utc_time(record["received_at"]).date() != day:
            raise ValueError(f"공지 UTC 수신일 불일치 | {name}")
        feature = record["feature"]
        kind = message_type(feature)
        origin = record["origin"]
        if name.startswith("mqtt_"):
            valid = origin == f"{MESSAGE_TOPIC}/{kind}"
        else:
            url = urlsplit(origin)
            valid = (url.scheme == "https" and url.netloc == "tie.digitraffic.fi"
                     and url.path.startswith("/api/traffic-message/"))
        if not valid:
            raise ValueError(f"공지 출처 불일치 | {name}")
        key = version_key(feature)
    except (AttributeError, KeyError, TypeError) as error:
        raise ValueError(f"공지 형식 오류 | {name}") from error
    if key in keys:
        raise ValueError(f"중복 공지 버전 | {key}")
    keys.add(key)


def validate_empty_day(day, checks):
    # 평소 30분 간격으로 완료된다. 자정 양쪽 끝을 포함해 90분을 넘는 공백은 확인을 보류한다.
    if not isinstance(checks, list) or not checks or not all(isinstance(value, str) for value in checks):
        raise ValueError("공지가 없는 날의 API 성공 기록이 없습니다.")
    start = datetime.combine(day, datetime.min.time(), timezone.utc)
    end = start + timedelta(days=1)
    times = [utc_time(value) for value in checks]
    if times != sorted(set(times)) or times[0] < start or times[-1] >= end:
        raise ValueError("공지 API 성공 기록 날짜 또는 순서 오류")
    boundaries = [start, *times, end]
    if any(later - earlier > timedelta(minutes=90) for earlier, later in zip(boundaries, boundaries[1:])):
        raise ValueError("공지 수집 확인 필요 | API 성공 기록에 90분 초과 공백")


def empty_day_checks(data_dir, day):
    # last_success.txt는 다음 조회가 끝나면 바뀐다. 해당 날짜의 성공 이력도 별도로 확인한다.
    marker = data_dir / "history" / MESSAGE_SOURCE / "last_success.txt"
    last = utc_time(marker.read_text(encoding="utf-8").strip())
    try:
        result = subprocess.run(
            ["journalctl", "-u", "traffic-messages.service", "-o", "cat", "--no-pager",
             "--since", f"{day} 00:00:00 UTC", "--until", f"{day + timedelta(days=1)} 01:30:00 UTC"],
            check=True, capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
    except subprocess.SubprocessError as error:
        raise ValueError("공지 수집 서비스의 성공 기록을 확인할 수 없습니다.") from error

    # 파일 자체가 유실된 날을 0건으로 표시하지 않도록 이전 마감 총계와 비교한다.
    previous = {"history": 0, "mqtt": 0}
    for manifest in (data_dir / "archive" / MESSAGE_SOURCE).glob("????-??-??/manifest.json"):
        if manifest.parent.name < day.isoformat():
            for name, details in json.loads(manifest.read_bytes())["files"].items():
                previous[name.split("_", 1)[0]] += details["lines"]

    checks = set()
    for line in result.stdout.splitlines():
        match = re.search(r"^API 완료 \| UTC \S+ ~ (\S+) .*?\| API (\d+)건 \| MQTT (\d+)건", line)
        if not match:
            continue
        timestamp = utc_time(match[1])
        if timestamp.date() == day:
            if (int(match[2]), int(match[3])) != (previous["history"], previous["mqtt"]):
                raise ValueError("누적 공지 건수 불일치 | 원본 또는 이전 백업 누락 확인 필요")
            checks.add(timestamp.isoformat())
    checks = sorted(checks)
    validate_empty_day(day, checks)
    if last < utc_time(checks[-1]) or last > datetime.now(timezone.utc):
        raise ValueError("공지 마지막 API 성공 시각 확인 필요")
    return checks
