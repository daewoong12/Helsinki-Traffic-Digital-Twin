"""20~29번 노트북의 공지 원본 읽기, 도로 주소 대조와 시점별 판본 선택."""

import json
from datetime import date

import pandas as pd

from Analysis import ring1_data as ring
from Analysis import road_weather, weather_traffic
from Config.settings import ARCHIVE_START, DATA, MESSAGE_ROADS, MESSAGE_SOURCE, RING1
from Storage.archive import check_message_folder, raw_directory, read_manifest
from Storage.tms_history import HISTORY, read_stations
from Storage.traffic_messages import message_type, utc_time, version_key

# 수신 순서는 과거 이력 조회 결과에 따라 뒤집힐 수 있다. 발표 순서로 비교한다.
VERSION_KEY = ["situationId", "versionTime", "version"]
TRAFFIC = "TRAFFIC_ANNOUNCEMENT"
REPORT_NAMES = {
    "preliminary accident report": "사고 속보",
    "accident report": "사고 공지",
    "general": "일반 돌발",
    "ended": "종료",
    "retracted": "철회",
}


def inventory():
    """빈 날도 검증 목록에서 확인한다. PC의 원본과 복구용 묶음을 더하지 않는다."""
    archive = DATA / "archive" / MESSAGE_SOURCE
    folders = [DATA / "raw" / MESSAGE_SOURCE, archive]
    days = {date.fromisoformat(path.name) for folder in folders
            for path in folder.glob("????-??-??") if path.is_dir()}
    if not days:
        raise FileNotFoundError("Data/raw/traffic_messages와 해당 날짜의 백업을 확인하세요.")

    paths, daily = [], []
    seen = set()
    # 수집 시작일부터 마지막 복구일까지 중간에 날짜 폴더가 통째로 빠져도 발견한다.
    first = min(min(days), ARCHIVE_START[MESSAGE_SOURCE])
    for day in pd.date_range(first, max(days)).date:
        folder = raw_directory(DATA, MESSAGE_SOURCE, day)
        bundle = archive / str(day)
        if not bundle.is_dir() or not folder.is_dir():
            raise FileNotFoundError(f"{day} 공지 원본 또는 묶음 누락. 0건으로 처리할 수 없습니다.")
        manifest = read_manifest(bundle, expected=(MESSAGE_SOURCE, day))
        count = check_message_folder(folder, manifest, seen)
        files = manifest["files"]
        paths.extend(folder / name for name in sorted(files))
        daily.append({"수신일 (UTC)": day, "파일 수": len(files), "판본 수": count,
                      "확인 결과": "원본 일치" if count else "조회 확인 · 신규 저장 없음"})
    if not paths:
        raise ValueError("검증한 기간에 저장된 공지 판본이 없습니다. 실제 사건 수는 미확인입니다.")
    return pd.DataFrame(daily), paths


def announcement(properties):
    """언어별 본문이 여러 개여도 판본 한 개를 한 번만 센다."""
    items = properties.get("announcements") or []
    for item in items:
        if str(item.get("language")).lower() == "fi":
            return item
    return items[0] if items else {}


def road_address(item):
    """공지 전체와 각 공사 단계에 적힌 두 끝의 주소를 같은 기준으로 읽는다."""
    details = item.get("locationDetails") or {}
    location = details.get("roadAddressLocation") or {}
    primary = location.get("primaryPoint") or {}
    secondary = location.get("secondaryPoint") or {}
    first = primary.get("roadAddress") or {}
    second = secondary.get("roadAddress") or {}

    # 제목의 교차로 이름만으로 101번 도로라고 판단하지 않는다.
    roads = {str(point["road"]) for point in (first, second) if point.get("road") is not None}
    scope = "다른 도로" if roads else "도로 미확인"
    if roads & MESSAGE_ROADS:
        scope = "대상 도로"
    return {
        "road": first.get("road"), "roadSection": first.get("roadSection"), "distance": first.get("distance"),
        "secondary_road": second.get("road"), "secondary_section": second.get("roadSection"),
        "secondary_distance": second.get("distance"), "has_secondary": bool(secondary),
        "place": (primary.get("alertCLocation") or {}).get("name"),
        "secondary_place": (secondary.get("alertCLocation") or {}).get("name"),
        "notice_direction": location.get("direction"),
        "directionDescription": location.get("directionDescription"), "scope": scope,
    }


def version_row(record):
    """도로 주소와 발표·수신·적용 시각을 분리한다. 없는 값은 0으로 채우지 않는다."""
    feature = record["feature"]
    properties = feature["properties"]
    situation, version, issued = version_key(feature)
    item = announcement(properties)
    period = item.get("timeAndDuration") or {}
    report = properties.get("trafficAnnouncementType")
    return {
        "situationId": situation, "version": version, "versionTime": issued,
        "situationType": properties["situationType"], "kind": message_type(feature),
        "trafficAnnouncementType": report,
        "report": REPORT_NAMES.get(str(report).lower().replace("_", " "), "기타·미확인"),
        "releaseTime": properties.get("releaseTime"), "received_at": record["received_at"],
        "dataUpdatedTime": properties.get("dataUpdatedTime"), "origin": record["origin"],
        "language": item.get("language"), "title": item.get("title"),
        "startTime": period.get("startTime"), "endTime": period.get("endTime"),
        "estimatedDuration": period.get("estimatedDuration"), "earlyClosing": item.get("earlyClosing"),
        "feature_names": tuple(part.get("name") for part in item.get("features") or []),
        "comment": item.get("comment"), "geometry_type": (feature.get("geometry") or {}).get("type"),
        **road_address(item),
    }


def read_versions(paths=None, *, include_work=False):
    """파일명과 줄 번호로 원본을 되찾을 수 있는 판본 표를 만든다."""
    if paths is None:
        _, paths = inventory()
    rows = []
    for path in paths:
        with path.open(encoding="utf-8") as stream:
            for number, line in enumerate(stream, start=1):
                record = json.loads(line)
                row = version_row(record)
                # 기존 공지 분석은 큰 위치 좌표와 단계 목록을 메모리에 남기지 않는다.
                if include_work and row["kind"] == "ROAD_WORK":
                    feature = record["feature"]
                    item = announcement(feature["properties"])
                    row["roadWorkPhases"] = item.get("roadWorkPhases") or []
                    row["geometry"] = feature.get("geometry")
                row["source_file"] = path.name
                row["line_number"] = number
                row["channel"] = "MQTT" if path.name.startswith("mqtt_") else "API"
                rows.append(row)
    versions = pd.DataFrame(rows)
    for column in ["road", "roadSection", "distance", "secondary_road", "secondary_section", "secondary_distance"]:
        versions[column] = versions[column].astype("Int64")
    for column in ["received_at", "releaseTime", "dataUpdatedTime", "startTime", "endTime"]:
        # 시간대가 없는 문자열을 임의로 UTC로 간주하지 않는다.
        values = [utc_time(value) if pd.notna(value) else pd.NaT for value in versions[column]]
        versions[column] = pd.to_datetime(values, utc=True)
    if versions.duplicated(VERSION_KEY).any() or versions["endTime"].lt(versions["startTime"]).any():
        raise ValueError("공지 판본 중복 또는 시작보다 빠른 종료 시각을 확인하세요.")
    # 최초 발표 시각까지 확인되지 않으면 사후 분석에는 남기되 당시 재생에서는 보류한다.
    clocks = ["releaseTime", "versionTime", "received_at"]
    versions["available_at"] = versions[clocks].max(axis=1, skipna=False)
    return versions.sort_values(VERSION_KEY, ignore_index=True)


def traffic_notices():
    """공사와 교통 공지가 섞인 원본에서 교통 공지의 모든 판본을 남긴다."""
    versions = read_versions()
    return versions.loc[versions["kind"].eq(TRAFFIC)].copy()


def traffic_grid():
    """14~16일처럼 공지보다 먼저 모은 교통도 포함한다. 판단 시각 이후의 수신은 제외한다."""
    days = road_weather.days_for(RING1)
    grid = weather_traffic.traffic_grid(days, wait_seconds=0)
    if grid.duplicated(ring.KEYS).any() or grid["traffic_received_at"].gt(grid["as_of"]).any():
        raise ValueError("교통 시간표 중복 또는 마감 이후 수신")
    return grid


def view(table, columns):
    """계산 표의 원래 열과 UTC 시각을 보존하고 화면용 복사본만 바꾼다."""
    labels = {
        "channel": "경로", "situationId": "사건 번호", "version": "판",
        "report": "공지 종류", "releaseTime": "최초 발표", "versionTime": "판본 발표",
        "received_at": "실제 수신", "startTime": "적용 시작", "endTime": "기재 종료",
        "available_at": "사용 가능", "first_seen": "최초 확보", "as_of": "판단 시각", "state": "당시 상태",
        "road": "도로", "roadSection": "구간", "distance": "구간 내 위치 (m)",
        "secondary_distance": "다른 끝 (m)", "place": "지점", "secondary_place": "다른 끝 지점",
        "notice_direction": "방향 코드", "directionDescription": "방향 설명",
        "station_id": "관측소", "station": "지점명", "position": "주소상 위치",
        "direction": "센서 방향", "direction1": "1방향 목적지", "direction2": "2방향 목적지",
        "speed": "속도 (km/h)", "flow": "교통량 (대/h)", "feature_names": "상황 원문",
        "in_period": "기간 안 (건)", "unknown_end": "종료 미상 (건)", "ids": "후보 사건 번호",
        "phase": "시기", "traffic_measured_at": "교통 측정", "reason": "비교 판정",
        "line_number": "줄", "source_file": "파일명", "geometry_type": "위치 형식",
    }
    result = table[columns].copy()
    for column in columns:
        if isinstance(result[column].dtype, pd.DatetimeTZDtype):
            result[column] = result[column].dt.tz_convert(ring.HELSINKI).dt.strftime("%Y-%m-%d %H:%M:%S")
            labels[column] = labels.get(column, column) + " (헬싱키)"
    if "version" in result:
        result["version"] = result["version"].astype("Int64")
    return result.rename(columns=labels)


def station_addresses():
    """지도·설정·과거 지점 번호를 대조하고 도로 주소 순으로 관측소를 배치한다."""
    read_stations()
    points = json.loads((HISTORY / "stations" / "metadata.json").read_bytes())["features"]
    rows = []
    for point in points:
        properties = point["properties"]
        address = properties["roadAddress"]
        rows.append({
            "station_id": properties["id"], "station": properties["name"],
            "road": address["roadNumber"], "roadSection": address["roadSection"],
            "distance": address["distanceFromRoadSectionStart"],
            "direction1": properties["direction1Municipality"],
            "direction2": properties["direction2Municipality"],
        })
    stations = pd.DataFrame(rows)
    if stations[["road", "roadSection", "distance"]].isna().any().any():
        raise ValueError("관측소의 도로 주소가 빠졌습니다. 지점 상세 자료를 확인하세요.")
    return stations.sort_values(["road", "roadSection", "distance"], ignore_index=True)


def station_candidates(notices, stations, keys=VERSION_KEY):
    """같은 도로에서 주소 범위 안과 양옆의 관측소를 찾는다. 영향 방향은 부여하지 않는다."""
    rows = []
    for notice in notices.loc[notices["scope"].eq("대상 도로")].itertuples(index=False):
        if pd.isna(notice.road) or pd.isna(notice.roadSection) or pd.isna(notice.distance):
            continue
        start = stop = (notice.roadSection, notice.distance)
        if notice.has_secondary:
            # 다른 도로까지 이어지거나 주소가 불완전한 경우 한 점으로 축소하지 않는다.
            if (pd.isna(notice.secondary_road) or notice.secondary_road != notice.road
                    or pd.isna(notice.secondary_section) or pd.isna(notice.secondary_distance)):
                continue
            start, stop = sorted([start, (notice.secondary_section, notice.secondary_distance)])
        # 구간 번호가 다를 때 미터 값을 서로 빼지 않고 주소 순서만 비교한다.
        same_road = stations.loc[stations["road"].eq(notice.road)]
        positions = {(site.roadSection, site.distance) for site in same_road.itertuples()}
        before = max((point for point in positions if point < start), default=None)
        after = min((point for point in positions if point > stop), default=None)
        for site in same_road.itertuples():
            point = (site.roadSection, site.distance)
            if start <= point <= stop:
                location = "범위 안"
            elif point == before:
                location = "작은 주소 쪽"
            elif point == after:
                location = "큰 주소 쪽"
            else:
                continue
            # 공지 한 판본에 여러 단계가 있으면 단계 번호까지 남겨 서로 섞이지 않게 한다.
            identity = [getattr(notice, column) for column in keys]
            rows.append(identity + [site.station_id, location])
    return pd.DataFrame(rows, columns=keys + ["station_id", "position"])


def replay(notices, times):
    """사건별로 각 판단 시점까지 발표·수신된 최신 판본을 하나만 고른다."""
    times = pd.DatetimeIndex(times).unique().sort_values()
    if times.tz is None:
        raise ValueError("판단 시각에 시간대를 지정하세요.")
    eligible = notices.dropna(subset=["available_at"]).sort_values(VERSION_KEY, ascending=False)
    parts = []
    for _, history in eligible.groupby("situationId"):
        # 최신 발표부터 차례로 채운다. 뒤늦게 받은 옛 판본이 새 판본을 덮지 못한다.
        remaining = times
        for notice in history.itertuples(index=False):
            known = remaining[remaining >= notice.available_at]
            if len(known):
                parts.append(pd.DataFrame({"as_of": known, "situationId": notice.situationId,
                                           "versionTime": notice.versionTime, "version": notice.version}))
                remaining = remaining[remaining < notice.available_at]
    if not parts:
        return notices.iloc[:0].assign(as_of=times[:0], state=pd.Series(dtype="str"))
    keys = pd.concat(parts, ignore_index=True)
    chosen = keys.merge(notices, on=VERSION_KEY, validate="many_to_one")
    if chosen.duplicated(["situationId", "as_of"]).any() or chosen["available_at"].gt(chosen["as_of"]).any():
        raise ValueError("사건별 중복 선택 또는 미래 판본 사용")
    # 종료·철회도 먼저 선택한 뒤 해석한다. 이전 속보를 다시 적용하지 않는다.
    chosen["state"] = "공지 기간 안"
    chosen.loc[chosen["endTime"].isna(), "state"] = "종료 시각 미상"
    chosen.loc[chosen["as_of"].ge(chosen["endTime"]), "state"] = "공지 기간 경과"
    chosen.loc[chosen["as_of"].lt(chosen["startTime"]), "state"] = "적용 전"
    chosen.loc[chosen["startTime"].isna(), "state"] = "시작 미상"
    closing = chosen["earlyClosing"].astype("string").str.lower()
    chosen.loc[chosen["report"].eq("종료") | closing.eq("closed"), "state"] = "종료 공지"
    chosen.loc[chosen["report"].eq("철회") | closing.isin(["canceled", "cancelled"]), "state"] = "철회 공지"
    return chosen.sort_values(["as_of", "situationId"], ignore_index=True)
