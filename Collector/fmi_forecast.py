"""핀란드 기상청 HARMONIE 지상 예보를 모델 실행 시각별로 가져온다."""
import json
import math
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from Config.settings import read_ring1_map

MODEL = "harmonie_scandinavia_surface"
BASE = "https://opendata.fmi.fi"
QUERY = "fmi::forecast::harmonie::surface::"
# 기본 기상 항목과 교통 분석에 필요한 시간 강수량·눈·강수 형태 등을 같이 요청한다.
FIELDS = (
    "Pressure", "GeopHeight", "Temperature", "DewPoint", "Humidity",
    "WindDirection", "WindSpeedMS", "WindUMS", "WindVMS", "PrecipitationAmount",
    "TotalCloudCover", "LowCloudCover", "MediumCloudCover", "HighCloudCover",
    "RadiationGlobal", "RadiationGlobalAccumulation", "RadiationNetSurfaceLWAccumulation",
    "RadiationNetSurfaceSWAccumulation", "RadiationSWAccumulation", "Visibility",
    "WindGust", "Precipitation1h", "SnowDepth", "Snow1h", "PrecipitationForm",
    "WeatherSymbol3", "CAPE", "PotentialPrecipitationForm",
)


def station_coordinates():
    # GeoJSON은 경도·위도, FMI는 위도·경도 순서다. 설정과 지도 ID는 공통 함수에서 대조한다.
    stations = {}
    for point in read_ring1_map():
        longitude, latitude = point["geometry"]["coordinates"][:2]
        if not (59 <= latitude <= 71 and 19 <= longitude <= 32):
            raise ValueError("핀란드 지점 좌표와 위경도 순서를 확인하세요.")
        stations[str(point["properties"]["id"])] = [latitude, longitude]
    if not stations:
        raise ValueError("대상 지점 없음")
    return stations


def utc_time(text):
    # 시계열 요청의 tz=UTC를 명시하므로 시차 표시가 없는 XML 형식도 UTC로 읽는다.
    value = datetime.fromisoformat(text)
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


def read_metadata(session, query, **options):
    response = session.get(BASE + "/wfs", params={
        "service": "WFS", "version": "2.0.0", "request": "GetFeature",
        "storedquery_id": QUERY + query, **options
    }, timeout=(10, 60))
    response.raise_for_status()
    root = ET.fromstring(response.content)
    members = root.findall("{*}member")
    if not members or str(len(members)) != root.get("numberReturned"):
        raise ValueError(f"FMI 예보 목록 비어 있음 또는 개수 불일치 | {query}")
    for member in members:
        procedure = member.find(".//{*}procedure")
        if procedure is None or not procedure.get("{http://www.w3.org/1999/xlink}href", "").endswith("/" + MODEL):
            raise ValueError("예보 모델 불일치")
        origin = utc_time(member.findtext(".//{*}parameter//{*}timePosition"))
        yield origin, member


def download_runs(stations):
    # 전체 격자 파일은 받지 않고 공개 중인 모델의 시작·종료 시각만 읽는다.
    coordinates = [f"{lat},{lon}" for lat, lon in stations.values()]
    retry = Retry(total=3, backoff_factor=2, status_forcelist=(429, 500, 502, 503, 504))
    with requests.Session() as session:
        session.headers["User-Agent"] = "TrafficTwin/FMI-forecast 1.0"
        session.mount("https://", HTTPAdapter(max_retries=retry))
        windows = {}
        for origin, member in read_metadata(session, "grid"):
            start = utc_time(member.findtext(".//{*}phenomenonTime//{*}beginPosition"))
            end = utc_time(member.findtext(".//{*}phenomenonTime//{*}endPosition"))
            if not origin <= start < end or end - start > timedelta(days=10):
                raise ValueError(f"FMI 대상 시각 범위 오류 | {origin}")
            windows[origin] = (start, end)

        # 지점 예보의 결과 생성 시각만 사용한다. 과거 판에 최신 판의 생성 시각을 붙이지 않는다.
        results = {origin: utc_time(item.findtext(".//{*}resultTime//{*}timePosition"))
                   for origin, item in read_metadata(session, "point::multipointcoverage",
                                                     latlon=coordinates, parameters="Temperature")}
        if max(windows) not in results:
            raise ValueError("격자와 지점 예보 갱신 시점이 다름. 재시도 필요")

        # 새 판부터 확정한다. 이전 판이 공개 목록에서 사라져도 새 판을 보존한다.
        for origin in sorted(windows, reverse=True):
            start, end = windows[origin]
            response = session.get(BASE + "/timeseries", params={
                "producer": MODEL, "format": "json", "tz": "UTC", "timeformat": "xml",
                "precision": "full", "latlons": ",".join(coordinates),
                "origintime": origin.strftime("%Y%m%d%H%M"),
                "starttime": start.strftime("%Y%m%d%H%M"), "endtime": end.strftime("%Y%m%d%H%M"),
                "timestep": 60, "param": ",".join(("utctime", "origintime", "latitude", "longitude", *FIELDS)),
            }, timeout=(10, 75))
            response.raise_for_status()
            received = datetime.now(UTC)
            result = results.get(origin)
            if origin > received or (result and not origin <= result <= received):
                raise ValueError("모델 실행·결과 생성·수신 시각 순서 오류")
            yield {
                "model": MODEL, "origin_at": origin.isoformat(),
                "result_at": result.isoformat() if result else None,
                "received_at": received.isoformat(), "first_valid": start.isoformat(),
                "last_valid": end.isoformat(), "url": response.url,
            }, response.content


def decode_forecast(raw, metadata, stations, fields=FIELDS):
    # 행 순서를 신뢰하지 않고 지도 좌표에 유일하게 맞는 관측소를 찾는다.
    start = utc_time(metadata["first_valid"])
    end = utc_time(metadata["last_valid"])
    step = timedelta(hours=1)
    if end <= start or end - start > timedelta(days=10) or (end - start) % step:
        raise ValueError("예보 시간 간격 오류")
    hours = (end - start) // step + 1
    items = json.loads(raw)
    if not isinstance(items, list) or len(items) != len(stations) * hours:
        raise ValueError(f"예보 지점·시각 개수 불일치 | 예상 {len(stations) * hours}행")
    records = {}
    for item in items:
        # full 정밀도 응답의 위·경도는 소수점 넷째 자리까지 반올림될 수 있다.
        matches = [station for station, (lat, lon) in stations.items()
                   if abs(item["latitude"] - lat) <= 0.00006 and abs(item["longitude"] - lon) <= 0.00006]
        if len(matches) != 1:
            raise ValueError(f"지점 미확인 또는 중복 | {matches}")
        valid = utc_time(item["utctime"])
        if utc_time(item["origintime"]) != utc_time(metadata["origin_at"]):
            raise ValueError("다른 모델 실행 시각이 섞임")
        key = int(matches[0]), valid.isoformat()
        if key in records or not start <= valid <= end or (valid - start) % step:
            raise ValueError(f"예보 시간 중복 또는 범위 오류 | {key}")
        values = {field: item[field] for field in fields}
        # 결측은 null로 둔다. 0 mm나 영하 기온과 구분한다.
        if all(value is None for value in values.values()) or any(
            value is not None and (type(value) not in (float, int) or not math.isfinite(value))
            for value in values.values()
        ):
            raise ValueError(f"비어 있거나 잘못된 예보 | {key}")
        records[key] = json.dumps(values, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return [(station, valid, values) for (station, valid), values in sorted(records.items())]
