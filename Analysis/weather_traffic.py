"""18·19번의 위치 비교와 관측 시각 정렬. 실행 전에 파일이나 네트워크에 접근하지 않는다."""
import json

import numpy as np
import pandas as pd
from pyproj import Geod

from Analysis import ring1_data as ring
from Analysis import ring1_quality
from Analysis import road_weather as road
from Config.settings import DATA, RING1, read_ring1_map
from Validation.check_raw import station_files


def weather_points():
    """PC에 고정한 좌표가 없는 환경에서만 공식 지점 상세 주소를 조회한다."""
    path = DATA / "geo" / "road_weather_stations.geojson"
    names = road.station_names()
    if path.is_file():
        features = json.loads(path.read_bytes())["features"]
    else:
        from Collector.api_client import fetch_json
        features = []
        for number in names:
            _, feature = fetch_json(f"weather/v2/stations/{number}", "weather-mapping")
            props = feature["properties"]
            props["roadNumber"] = props["roadAddress"]["roadNumber"]
            features.append(feature)
    rows = []
    for point in features:
        props = point["properties"]
        longitude, latitude = point["geometry"]["coordinates"][:2]
        rows.append((props["id"], props["roadNumber"], longitude, latitude))
    result = pd.DataFrame(rows, columns=[road.STATION, "road_number", "weather_lon", "weather_lat"])
    if set(result[road.STATION]) != set(names) or not result[road.STATION].is_unique:
        raise ValueError("기상 좌표와 Config/stations.json의 번호를 대조하세요.")
    result["weather_station"] = result[road.STATION].map(names)
    return result


def traffic_points():
    """Kehä I 교통 지도에 저장된 순서를 따라 경도와 위도를 읽는다."""
    rows = []
    for point in read_ring1_map():
        props = point["properties"]
        longitude, latitude = point["geometry"]["coordinates"][:2]
        rows.append((props["id"], props["name"], longitude, latitude))
    return pd.DataFrame(rows, columns=["station_id", "station", "traffic_lon", "traffic_lat"])


def station_distances(traffic, weather):
    """WGS84 타원체 위 최단 거리. 도로를 따라 주행한 거리는 아니다."""
    pairs = traffic.merge(weather, how="cross")
    for prefix in ("traffic", "weather"):
        # 좌표 순서가 뒤집힌 경우와 엉뚱한 지역의 좌표를 검사한다.
        if not (pairs[prefix + "_lon"].between(23, 27) & pairs[prefix + "_lat"].between(59, 62)).all():
            raise ValueError(f"{prefix} 좌표의 범위와 경도·위도 순서를 확인하세요.")
    _, _, metres = Geod(ellps="WGS84").inv(
        pairs["traffic_lon"].to_numpy(), pairs["traffic_lat"].to_numpy(),
        pairs["weather_lon"].to_numpy(), pairs["weather_lat"].to_numpy(),
    )
    pairs["distance_km"] = metres / 1000
    pairs = pairs.sort_values(["station_id", "distance_km", road.STATION], ignore_index=True)
    pairs["rank"] = pairs.groupby("station_id").cumcount() + 1
    pairs["same_road"] = pairs["road_number"].eq(101)
    return pairs


def common_days():
    """01~11번의 고정 기간을 바꾸지 않고 두 원본이 모두 마감된 날짜만 선택한다."""
    days = sorted(set(road.days_for(RING1)) & set(road.days_for()))
    if not days:
        raise ValueError("교통과 기상이 함께 저장된 UTC 날짜가 없습니다.")
    return days


def traffic_grid(days, wait_seconds):
    """교통 원본은 한 번에 한 파일씩 읽고 핵심 센서만 남겨 PC 메모리를 아낀다."""
    expected = set(ring.station_names())
    bounds = {}
    parts = []
    for day in days:
        paths = station_files(DATA, RING1, day)
        if set(paths) != expected:
            raise ValueError(f"{day} 교통 관측소 불일치")
        start = pd.Timestamp(day, tz="UTC")
        for number, path in paths.items():
            table = ring.read_station_file(number, path)
            if not table["received_at"].between(start, start + pd.Timedelta(days=1), inclusive="left").all():
                raise ValueError(f"수신일 불일치 {path.name}")
            fresh = table.loc[~table["retained"]]
            if fresh.empty:
                raise ValueError(f"신규 측정이 없는 파일 {path.name}")
            # 첫날·마지막 날 일부만 받은 구간을 모든 지점에서 공통으로 제외한다.
            first, last = fresh["received_at"].min(), fresh["received_at"].max()
            if number in bounds:
                first = min(first, bounds[number][0])
                last = max(last, bounds[number][1])
            bounds[number] = (first, last)
            parts.append(fresh.loc[fresh["sensor_id"].isin(ring.METRICS)].copy())
    first = max(t[0] for t in bounds.values()).ceil("5min")
    last = min(t[1] for t in bounds.values()).floor("5min")
    times = pd.date_range(first, last, freq="5min", inclusive="right")
    if times.empty:
        raise ValueError("교통 관측소들의 공통 5분 구간이 없습니다.")
    grid = pd.MultiIndex.from_product([sorted(expected), sorted(ring.MOVING), times], names=ring.KEYS)
    readings = ring.select_readings(pd.concat(parts, ignore_index=True))
    # 07번과 같이 마감 전 도착한 메시지만 펼친다. 이후에 온 값이 이전 결정을 바꾸지 않는다.
    deadline = readings["measured_at"].dt.floor("5min") + ring.STEP + pd.Timedelta(seconds=wait_seconds)
    timely = readings.loc[readings["received_at"].le(deadline)]
    snapshots = ring.make_snapshots(timely)
    states = ring1_quality.replay(grid.to_frame(index=False), snapshots, seconds=wait_seconds)
    columns = ring.KEYS + ["decision_at", "start_local", "local_hour", "measured_at", "last_received_at"] + ring.VALUES
    return states[columns].rename(columns={"measured_at": "traffic_measured_at",
                                           "last_received_at": "traffic_received_at"})


def weather_grid(raw, fields, wait_seconds):
    """같은 5분 칸, 마감 내 수신, 항목별 최신 측정. 더 오래된 칸에서 끌어오지 않는다."""
    selected = raw.loc[raw["sensor_id"].isin(fields) & ~raw["retained"]].copy()
    selected["as_of"] = selected["measured_at"].dt.floor("5min") + ring.STEP
    deadline = selected["as_of"] + pd.Timedelta(seconds=wait_seconds)
    timely = selected.loc[selected["received_at"].le(deadline)].copy()
    if timely["received_at"].lt(timely["measured_at"]).any():
        raise ValueError("측정 전 수신된 기상 기록을 확인하세요.")
    if timely.duplicated(road.KEY).any():
        versions = timely.groupby(road.KEY)["data_value"].nunique(dropna=False)
        if versions.gt(1).any():
            raise ValueError("기상 측정값 충돌. 14번에서 대조하세요.")
        timely = timely.sort_values("received_at").drop_duplicates(road.KEY)
    group = [road.STATION, "as_of"]
    latest = timely.sort_values("measured_at").drop_duplicates(group + ["sensor_id"], keep="last")
    latest["field"] = latest["sensor_id"].map(fields)
    # 한 지점의 센서들이 다른 시각을 보낼 수 있어 각 값의 측정·수신 시각을 보존한다.
    parts = []
    for source, suffix in [("data_value", ""), ("measured_at", "_measured_at"), ("received_at", "_received_at")]:
        wide = latest.pivot(index=group, columns="field", values=source).reindex(columns=list(fields.values()))
        if suffix:
            for field in wide:
                wide[field] = pd.to_datetime(wide[field], utc=True)
        parts.append(wide.add_suffix(suffix))
    result = pd.concat(parts, axis=1).rename_axis(columns=None).reset_index()
    if np.isinf(result[list(fields.values())].to_numpy(dtype=float)).any():
        raise ValueError("기상 측정값에 무한대가 있습니다.")
    return result
