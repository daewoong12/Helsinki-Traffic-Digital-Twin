"""31~34번에서 PC에 복구된 헬싱키 행사·장소·달력을 읽고 비교한다."""

from contextlib import closing
import json
import sqlite3

import numpy as np
import pandas as pd
from pyproj import Geod

from Analysis import ring1_data as ring
from Analysis.weather_traffic import traffic_points
from Config.settings import DATA, DATABASE_FILES

DATABASE = DATA / "raw" / "helsinki_calendar" / DATABASE_FILES["helsinki_calendar"]
SLOT = ["station_id", "as_of"]


def read_history(kind):
    """한 행에 한 판본. 본문 전체를 메모리에 쌓지 않고 필요한 항목만 남긴다."""
    if kind not in {"event", "place", "calendar"}:
        raise ValueError(f"자료 종류를 확인하세요. {kind}")
    query = """
        SELECT sequence, item_id, received_at, payload
        FROM history WHERE kind = ? ORDER BY sequence
    """
    rows = []
    # 파일이 없는 PC에서 빈 데이터베이스가 생기지 않게 읽기 전용으로 연다.
    with closing(sqlite3.connect(DATABASE.as_uri() + "?mode=ro", uri=True)) as database:
        for sequence, item_id, received_at, payload in database.execute(query, (kind,)):
            body = json.loads(payload)
            if item_id != body["id"]:
                raise ValueError(f"저장 번호와 본문 번호가 다릅니다. {sequence}")
            row = {"sequence": sequence, "item_id": item_id, "received_at": received_at}
            if kind == "calendar":
                rows.append({**row, **body})
                continue

            names = body.get("name") or {}
            row["name"] = names.get("fi") or names.get("en") or names.get("sv")
            for field in ["last_modified_time", "deleted", "replaced_by"]:
                row[field] = body.get(field)
            if kind == "event":
                for field in ["type_id", "event_status", "date_published", "start_time",
                              "end_time", "super_event_type", "maximum_attendee_capacity"]:
                    row[field] = body.get(field)
                row["location"] = (body.get("location") or {}).get("@id")
                row["parent"] = (body.get("super_event") or {}).get("@id")
                row["child_count"] = len(body.get("sub_events") or [])
            else:
                row["location"] = body["@id"]
                position = body.get("position") or {}
                coordinates = position.get("coordinates") or []
                # 위치가 없거나 점이 아닌 장소를 (0, 0)으로 바꾸지 않는다.
                row["longitude"], row["latitude"] = (
                    coordinates[:2] if position.get("type") == "Point" and len(coordinates) >= 2
                    else (None, None)
                )
            rows.append(row)

    if not rows:
        raise ValueError(f"{kind} 자료가 없습니다. PC 복구본을 확인하세요.")
    table = pd.DataFrame(rows)
    clocks = ["received_at"]
    if kind != "calendar":
        clocks.append("last_modified_time")
    if kind == "event":
        clocks.append("date_published")
    for column in clocks:
        table[column] = utc_clock(table[column])
    # 공개 목록에서 읽었어도 원천의 발표·수정 시각이 나중이면 그때까지 보류한다.
    table["available_at"] = table[clocks].max(axis=1)
    if table["received_at"].isna().any():
        raise ValueError("판본 최초 수신 시각 누락")
    if kind == "event":
        for field in ["start", "end"]:
            raw = table[field + "_time"]
            # 날짜만 기록된 일정에는 임의로 자정이나 종료 시각을 부여하지 않는다.
            table[field + "_at"] = utc_clock(raw.mask(raw.str.fullmatch(r"\d{4}-\d{2}-\d{2}")))
        table["role"] = np.select(
            [table["super_event_type"].notna() | table["child_count"].gt(0),
             table["parent"].notna()], ["대표", "개별 회차"], default="단독"
        )
        table.loc[table["deleted"], "role"] = "삭제"
    return table


def utc_clock(values):
    """시차가 명시된 시각만 UTC로 변환한다. 원본의 빈칸은 NaT로 유지한다."""
    text = values.astype("string")
    if not text.dropna().str.contains(r"(?:Z|[+-]\d{2}:?\d{2})$").all():
        raise ValueError(f"시간대가 빠진 시각을 확인하세요. {values.name}")
    return pd.to_datetime(text, format="ISO8601", utc=True).dt.as_unit("us")


def latest(history):
    """SQLite latest와 동일하게 번호별 마지막 저장본을 고른다."""
    return history.sort_values("sequence").drop_duplicates("item_id", keep="last").copy()


def schedule_reason(events):
    """정확한 시작과 끝이 있는 일정의 사용 여부. 겹치는 사유는 위에서부터 하나만 센다."""
    return pd.Series(np.select([
        events["deleted"] | events["replaced_by"].notna(),
        events["event_status"].eq("EventCancelled"),
        events["event_status"].eq("EventPostponed"),
        ~events["event_status"].isin(["EventScheduled", "EventRescheduled"]),
        events["role"].eq("대표"),
        events["start_at"].isna() | events["end_at"].isna(),
        events["end_at"].le(events["start_at"]),
        events["end_at"] - events["start_at"] > pd.Timedelta(days=1),
    ], ["삭제·대체", "취소", "연기", "상태 미확인", "대표 일정", "시각 불충분",
        "시작·종료 순서 오류", "24시간 초과"], default="비교 후보"), index=events.index)


def place_distances(places):
    """장소 각 판본과 지도 전체를 대조한다. 삭제·대체 뒤에는 예전 좌표를 사용하지 않는다."""
    stations = traffic_points()
    valid = (places["longitude"].between(23, 27) & places["latitude"].between(59, 62)
             & ~places["deleted"] & places["replaced_by"].isna())
    if not (stations["traffic_lon"].between(23, 27) & stations["traffic_lat"].between(59, 62)).all():
        raise ValueError("교통 관측소의 경도·위도 순서를 확인하세요.")
    pairs = places.loc[valid, ["sequence", "longitude", "latitude"]].merge(stations, how="cross")
    # WGS84 지구 타원체 위 두 점 사이의 거리다. 주행 거리나 진입 방향은 알 수 없다.
    _, _, metres = Geod(ellps="WGS84").inv(
        pairs["longitude"].to_numpy(), pairs["latitude"].to_numpy(),
        pairs["traffic_lon"].to_numpy(), pairs["traffic_lat"].to_numpy(),
    )
    pairs["distance_km"] = metres / 1000
    pairs = pairs.sort_values(["sequence", "distance_km", "station_id"])
    pairs["rank"] = pairs.groupby("sequence").cumcount() + 1
    nearest = pairs.loc[pairs["rank"].eq(1), ["sequence", "station_id", "distance_km"]]
    # 보류된 장소도 남겨야 나중에 삭제 사실을 재생할 수 있다.
    mapped = places.merge(nearest, on="sequence", how="left", validate="one_to_one")
    mapped["station_id"] = mapped["station_id"].astype("Int64")
    return mapped, pairs


def calendar_grid(traffic, calendar):
    """사후 비교용 달력. 5분 칸 시작의 헬싱키 날짜로 연결하고 미확인 날짜를 보존한다."""
    days = latest(calendar).rename(columns={"item_id": "local_day", "received_at": "calendar_received_at"})
    columns = ["local_day", "name", "weekday", "weekend", "holiday", "special_eve",
               "before_holiday", "after_holiday", "calendar_received_at"]
    grid = traffic.assign(local_day=traffic["start_local"].dt.strftime("%Y-%m-%d"))
    grid = grid.merge(days[columns], on="local_day", how="left", validate="many_to_one")
    grid["day_type"] = np.select(
        [grid["weekday"].isna(), grid["holiday"].eq(True), grid["special_eve"].eq(True),
         grid["weekend"].eq(True)],
        ["달력 미확인", "공휴일", "특별 전날", "주말"], default="평일",
    )
    if grid.duplicated(ring.KEYS).any() or len(grid) != len(traffic):
        raise ValueError("달력 결합 전후의 교통 행을 확인하세요.")
    return grid


def event_slots(events, places, times, *, replay, radius_km=1, minutes=30):
    """행사와 5분 칸의 관계만 만든다. 같은 칸의 여러 행사는 교통표 밖에서 보존한다."""
    margin = pd.Timedelta(minutes=minutes)
    if replay:
        # 취소·이전·시간 변경도 이전 판본을 끝낸다. 후보만 고른 뒤 다음 시각을 찾으면 안 된다.
        versions = events.sort_values("sequence").copy()
        versions["next_at"] = versions.groupby("item_id")["available_at"].shift(-1)
        if versions["next_at"].lt(versions["available_at"]).any():
            raise ValueError("행사 판본의 공개·수신 순서를 확인하세요.")
        sites = places.sort_values("sequence")
        if sites.groupby("location")["available_at"].diff().lt(pd.Timedelta(0)).any():
            raise ValueError("장소 판본의 공개·수신 순서를 확인하세요.")
    else:
        versions = latest(events)
        sites = latest(places)
        if not sites["location"].is_unique:
            raise ValueError("현재 장소의 참조 주소 중복")

    # 장소 변경 전후의 후보를 모두 남기고 실제 시점의 거리 판정은 결합 후 한 번 더 한다.
    nearby = sites.loc[sites["distance_km"].le(radius_km), "location"]
    usable = (schedule_reason(versions).eq("비교 후보") & versions["location"].isin(nearby)
              & (versions["start_at"] - margin).lt(times[-1])
              & (versions["end_at"] + margin).ge(times[0]))
    rows = []
    for event in versions.loc[usable].itertuples(index=False):
        periods = [
            ("시작 전", event.start_at - margin, event.start_at),
            ("예정 중", event.start_at, event.end_at),
            ("종료 후", event.end_at, event.end_at + margin),
        ]
        for period, start, end in periods:
            # 왼쪽 경계는 빼고 오른쪽 끝은 포함해 정각을 한 번만 센다.
            ends = times[times.searchsorted(start, "right"):times.searchsorted(end, "right")]
            if replay:
                ends = ends[ends >= event.available_at]
                if pd.notna(event.next_at):
                    ends = ends[ends < event.next_at]
            for as_of in ends:
                rows.append((event.item_id, event.sequence, event.location, event.available_at,
                             as_of, period, start, end))

    slots = pd.DataFrame(rows, columns=[
        "event_id", "sequence", "location", "available_at", "as_of", "period", "period_start", "period_end"
    ])
    slots["as_of"] = pd.to_datetime(slots["as_of"], utc=True).dt.as_unit("us")
    sites = sites[["location", "available_at", "station_id", "distance_km", "sequence"]].rename(
        columns={"available_at": "place_available_at", "sequence": "place_sequence"}
    )
    if replay and not slots.empty:
        # 수신 순서로 이전 장소만 찾는다. 삭제된 판본을 먼저 제거하면 옛 위치가 되살아난다.
        joined = pd.merge_asof(
            slots.sort_values("as_of"), sites.sort_values(["place_available_at", "place_sequence"]),
            left_on="as_of", right_on="place_available_at", by="location", direction="backward",
        )
        if (joined["available_at"].gt(joined["as_of"]) |
                joined["place_available_at"].gt(joined["as_of"])).any():
            raise ValueError("미래에 받은 행사 또는 장소가 섞였습니다.")
    else:
        joined = slots.merge(sites, on="location", how="left", validate="many_to_one" if not replay else None)
    result = joined.loc[joined["distance_km"].le(radius_km)].copy()
    if result.duplicated(["event_id", "as_of"]).any():
        raise ValueError("같은 행사·시각에 판본이나 장소가 둘 이상입니다.")
    return result
