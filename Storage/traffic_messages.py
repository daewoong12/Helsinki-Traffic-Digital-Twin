"""교통 공지를 최초 수신 경로와 UTC 날짜별로 보존하고 재시작 시 중복을 검사한다."""
import json
import os
from collections import Counter
from datetime import UTC, datetime
from threading import Lock

from Config.settings import MESSAGE_TYPES


def message_type(feature):
    # API와 MQTT에서 같은 종류를 소문자·공백 또는 대문자·밑줄로 표기한다.
    kind = feature["properties"]["situationType"].upper().replace(" ", "_")
    if kind not in MESSAGE_TYPES:
        raise ValueError(f"알 수 없는 공지 종류 | {kind}")
    return kind


def utc_time(value):
    timestamp = datetime.fromisoformat(value)
    if timestamp.tzinfo is None:
        raise ValueError(f"시간대 누락 | {value}")
    return timestamp.astimezone(UTC)


def version_key(feature):
    # 시각 표기가 Z 또는 +00:00이어도 같은 버전은 한 번만 센다.
    info = feature["properties"]
    situation = info["situationId"]
    version = info["version"]
    if not isinstance(situation, str) or not situation.strip() or not str(version).isdecimal():
        raise ValueError("사건 번호 또는 버전 확인 필요")
    return situation, int(version), utc_time(info["versionTime"])


class MessageStore:
    def __init__(self, data):
        self.folders = {channel: data / channel / "traffic_messages"
                        for channel in ("mqtt", "history")}
        self.last_run = self.folders["history"] / "last_success.txt"
        self.lock = Lock()
        self.seen = set()
        self.known = set()
        self.channels = Counter()
        self.kinds = Counter()

        # 두 경로의 모든 날짜를 다시 읽어 재시작 후에도 동일한 버전을 건너뛴다.
        for channel, folder in self.folders.items():
            for path in sorted(folder.glob("messages_*.jsonl")):
                self._read(path, channel)

    def _remember(self, key, channel, kind):
        self.seen.add(key)
        self.known.add(key[0])
        self.channels[channel] += 1
        self.kinds[kind] += 1

    def _read(self, path, channel):
        with path.open(encoding="utf-8") as stream:
            for line_number, line in enumerate(stream, 1):
                try:
                    if not line.endswith("\n"):
                        raise ValueError("미완성 줄")
                    record = json.loads(line)
                    received = utc_time(record["received_at"])
                    if not record["origin"] or path.name != f"messages_{received:%Y-%m-%d}.jsonl":
                        raise ValueError("출처 또는 UTC 수신 날짜 불일치")
                    key = version_key(record["feature"])
                    if key in self.seen:
                        raise ValueError(f"중복 버전 | {key}")
                    self._remember(key, channel, message_type(record["feature"]))
                except (KeyError, TypeError, ValueError, AttributeError) as error:
                    raise ValueError(f"{path} | {line_number}줄 | {error}") from error

    def save(self, feature, received, channel, origin):
        key = version_key(feature)
        kind = message_type(feature)
        received = received.astimezone(UTC)
        # API와 MQTT가 동시에 도착해도 중복 확인과 쓰기를 나눠 실행하지 않는다.
        with self.lock:
            if key in self.seen:
                return False
            folder = self.folders[channel]
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"messages_{received:%Y-%m-%d}.jsonl"
            record = {"received_at": received.isoformat(), "origin": origin, "feature": feature}
            line = json.dumps(record, ensure_ascii=False, allow_nan=False)
            with path.open("a", encoding="utf-8", newline="\n") as output:
                output.write(line + "\n")
                output.flush()
                os.fsync(output.fileno())
            self._remember(key, channel, kind)
            return True

    def completed(self, until):
        # 중단되면 이전 기준 시각을 유지한다. 이 파일에는 API 조회 상한을 기록한다.
        self.last_run.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.last_run.with_suffix(".tmp")
        temporary.write_text(until.isoformat(), encoding="utf-8")
        temporary.replace(self.last_run)

    def summary(self):
        with self.lock:
            return (f"사건 {len(self.known)}개 | 버전 {len(self.seen)}건 | "
                    f"API {self.channels['history']}건 | MQTT {self.channels['mqtt']}건 | "
                    f"교통 공지 {self.kinds['TRAFFIC_ANNOUNCEMENT']}건 | 공사 {self.kinds['ROAD_WORK']}건")
