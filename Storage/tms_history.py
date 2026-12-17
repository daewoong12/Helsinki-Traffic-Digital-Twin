"""차량별 CSV 원본과 출처를 관측소·현지 날짜별로 보관한다."""
import gzip
import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from Config.settings import DATA, read_ring1_map
from Storage.archive import staging_directory

HISTORY = DATA / "history" / "tms"
HELSINKI = ZoneInfo("Europe/Helsinki")
API = "https://tie.digitraffic.fi/api/tms/v1"
CREDIT = "Source: Fintraffic / digitraffic.fi, CC BY 4.0"


@dataclass(frozen=True)
class Station:
    station_id: int
    tms_number: int
    first_day: date
    direction1: str
    direction2: str


def read_stations(history=HISTORY):
    # 실시간 ID와 과거 파일 번호는 서로 다를 수 있으므로 두 출처를 함께 확인한다.
    mapping = {point["properties"]["id"]: point["properties"]["tmsNumber"]
               for point in read_ring1_map()}
    listed = json.loads((history / "stations" / "metadata.json").read_bytes())
    stations = []
    for item in listed["features"]:
        fields = item["properties"]
        start = datetime.fromisoformat(fields["startTime"])
        stations.append(Station(fields["id"], fields["tmsNumber"], start.astimezone(HELSINKI).date(),
                                fields["direction1Municipality"], fields["direction2Municipality"]))
    if (len(stations) != len(mapping) or len({item.tms_number for item in stations}) != len(mapping)
            or {item.station_id: item.tms_number for item in stations} != mapping):
        raise ValueError("공식 관측소 목록과 현재 지도 번호가 일치하지 않습니다.")
    return sorted(stations, key=lambda item: item.station_id)


def days_between(start, end):
    # 오늘은 일부만 기록됐을 수 있어 현지 자정이 지난 날짜만 요청한다.
    if start > end or end >= datetime.now(HELSINKI).date():
        raise ValueError("시작일부터 헬싱키 어제까지의 마감 날짜를 지정하세요.")
    return [start + timedelta(days=offset) for offset in range((end - start).days + 1)]


def csv_name(station, day):
    # tm_yday가 윤년을 포함해 1월 1일부터 며칠째인지 계산한다.
    return f"lamraw_{station.tms_number}_{day.year % 100}_{day.timetuple().tm_yday}.csv"


def file_info(station, day, content):
    name = csv_name(station, day)
    prefix = f"{station.tms_number};{day.year % 100};{day.timetuple().tm_yday};".encode("ascii")
    row_count = content.count(b"\n")
    # 빈 응답, 잘린 전송, 다른 날짜·지점이 섞인 응답을 정상 파일로 확정하지 않는다.
    if (not content.startswith(prefix) or not content.endswith(b"\n")
            or content.count(b"\n" + prefix) != row_count - 1 or content.count(b";") != 15 * row_count):
        raise ValueError(f"원본의 번호·날짜·16열·끝줄 확인 필요 | {name}")
    return dict(station_id=station.station_id, tms_number=station.tms_number, local_date=str(day),
                url=f"{API}/history/raw/{name}", source=CREDIT, rows=row_count, size=len(content),
                sha256=hashlib.sha256(content).hexdigest())


def read_csv_bytes(folder, station, day):
    # 행 위치가 바뀌지 않도록 원본 바이트를 그대로 풀어서 저장 시점의 해시와 비교한다.
    manifest = json.loads((folder / "manifest.json").read_bytes())
    received = datetime.fromisoformat(manifest.pop("received_at"))
    with gzip.open(folder / (csv_name(station, day) + ".gz"), "rb") as source:
        content = source.read()
    if received.tzinfo is None or file_info(station, day, content) != manifest:
        raise ValueError(f"원본 검증 목록 불일치 | {folder}")
    return content


def save_csv(folder, station, day, content):
    manifest = file_info(station, day, content)
    manifest["received_at"] = datetime.now(timezone.utc).isoformat()
    # 검증이 끝난 CSV와 목록 두 파일을 동시에 공개하고 기존 폴더는 덮어쓰지 않는다.
    with staging_directory(folder, len(content) + 65536) as staging:
        path = staging / (csv_name(station, day) + ".gz")
        path.write_bytes(gzip.compress(content, compresslevel=3, mtime=0))
        (staging / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        if read_csv_bytes(staging, station, day) != content:
            raise ValueError(f"압축 복구 불일치 | {path}")
    return manifest["rows"]
