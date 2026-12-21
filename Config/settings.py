"""관측소 목록과 파일 규격. 가져오기만 할 때는 파일이나 네트워크에 접근하지 않는다."""
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
DATA = PROJECT / "Data"
STATION_FILE = PROJECT / "Config" / "stations.json"
MAP_FILE = Path("geo") / "ring1_stations.geojson"


@dataclass(frozen=True)
class SensorSource:
    """수집기와 검사기가 같은 토픽·필드·파일명을 쓰도록 한곳에 정의한다."""
    name: str
    topic: str
    station_field: str
    prefix: str
    # 관측 메시지 사이에 긴 공백이 있는 자료만 상태 알림을 함께 받는다.
    status_topic: str | None = None

    def filename(self, station: str, day: date) -> str:
        return f"{self.prefix}_{station}_{day}.jsonl"


RING1 = SensorSource("ring1", "tms-v2", "station_id", "tms")
ROAD_WEATHER = SensorSource(
    "road_weather", "weather-v2", "weather_station_id", "weather",
    status_topic="weather-v2/status",
)
SOURCES = {source.name: source for source in (RING1, ROAD_WEATHER)}

# 교통 공지는 사건 단위다. 관측소 목록을 요구하는 SOURCES와 분리한다.
MESSAGE_TYPES = {
    "TRAFFIC_ANNOUNCEMENT": "traffic-announcements",
    "ROAD_WORK": "roadworks",
}
MESSAGE_AREA = {"xMin": 24.6, "xMax": 25.3, "yMin": 60.1, "yMax": 60.36}
MESSAGE_ROADS = {"101"}  # Kehä I의 도로 주소를 MQTT 위치 판정에도 사용한다.
MESSAGE_TOPIC = "traffic-message-v3/simple"

# 공지의 과거 발생일과 EC2에서 처음 받은 날짜가 다르다. 마감은 UTC 수신일 기준이다.
MESSAGE_SOURCE = "traffic_messages"
ARCHIVE_START = {
    **{name: date(2026, 12, 16) for name in SOURCES},
    MESSAGE_SOURCE: date(2026, 12, 17),
}

# 행사·예보는 추가 이력만, 상태가 바뀌는 기상 보완 DB는 날짜별 전체 사본을 보관한다.
GAP_SOURCE = "road_weather_gaps"
DATABASE_FILES = {
    "helsinki_calendar": "calendar.sqlite3",
    "fmi_forecast": "forecast.sqlite3",
    GAP_SOURCE: "gaps.sqlite3",
}


def archive_sources(day):
    """서버 마감과 PC 동기화가 같은 날짜에 같은 묶음을 기대하도록 한다."""
    return [name for name, first_day in ARCHIVE_START.items() if day >= first_day]


def load_stations(source, path=None):
    """교통은 번호, 기상은 번호와 명칭을 읽어 MQTT에서 사용할 문자열 키로 통일한다."""
    if source not in SOURCES:
        raise ValueError(f"알 수 없는 자료 종류 | {source}")
    settings = json.loads((path or STATION_FILE).read_text(encoding="utf-8-sig"))
    entries = settings[source]
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"{source} 관측소 목록이 비어 있거나 잘못되었습니다.")
    stations = {}
    for entry in entries:
        if source == ROAD_WEATHER.name:
            if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not entry["name"].strip():
                raise ValueError(f"기상 지점 이름을 확인하세요. {entry}")
            number, label = entry.get("id"), entry["name"]
        else:
            number, label = entry, str(entry)
        if type(number) is not int or number <= 0 or str(number) in stations:
            raise ValueError(f"{source} 잘못되거나 중복된 관측소 번호 | {number}")
        stations[str(number)] = label
    return stations


def check_map(points, stations):
    # 숫자 개수만 맞는 다른 도로 지도가 섞이지 않도록 번호까지 비교한다.
    numbers = [str(point["properties"]["id"]) for point in points]
    actual = set(numbers)
    expected = set(stations)
    if len(actual) != len(numbers) or actual != expected:
        raise ValueError(f"지도 중복 또는 불일치 | 누락 {sorted(expected - actual)} | 추가 {sorted(actual - expected)}")


def read_ring1_map(data_dir=DATA):
    points = json.loads((data_dir / MAP_FILE).read_text(encoding="utf-8-sig"))["features"]
    check_map(points, load_stations(RING1.name))
    return points


def station_ids(source, data_dir=DATA):
    # 교통은 지도와 대조하고 기상은 지정한 지점 목록을 바로 사용한다.
    if source == RING1.name:
        return sorted(str(point["properties"]["id"]) for point in read_ring1_map(data_dir))
    return sorted(load_stations(source))
