"""26~29번 공사 분석. 공지 판본, 작업 단계, 제한 항목, 예정 시간대를 따로 다룬다."""

from datetime import datetime, time, timedelta

import pandas as pd

from Analysis import traffic_incidents as incidents
from Analysis.ring1_data import HELSINKI
from Storage.traffic_messages import utc_time

# 같은 단계가 수정본마다 다시 등장하므로 단계 번호 하나로 합치지 않는다.
PHASE_KEY = incidents.VERSION_KEY + ["phase_id"]
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
LANE_TYPES = {
    "single lane closed": "한 차로 폐쇄",
    "multiple lanes closed": "복수 차로 폐쇄",
    "narrow lanes": "차로 폭 축소",
    "single carriageway closed": "한쪽 차도 폐쇄",
    "road closed": "도로 폐쇄",
}


def read_works():
    """모든 도로의 공사 판본을 보존해야 도로 변경과 취소도 재생할 수 있다."""
    versions = incidents.read_versions(include_work=True)
    works = versions.loc[versions["kind"].eq("ROAD_WORK")].copy()
    if works.empty:
        raise ValueError("저장된 공사 판본이 없습니다. 공지 수신 기간을 확인하세요.")
    works["phase_count"] = works["roadWorkPhases"].map(len)
    closing = works["earlyClosing"].astype("string").str.lower()
    works["closing"] = closing.map({"closed": "조기 종료", "canceled": "취소", "cancelled": "취소"})
    works.loc[closing.isna(), "closing"] = "조기 종료·취소 표기 없음"
    works["closing"] = works["closing"].fillna("종료 코드 확인 필요")
    return works


def restriction_type(restriction):
    """원문의 대소문자·밑줄 차이만 통일한다. 제한 종류를 부분 문자열로 찾지 않는다."""
    return str(restriction.get("type") or "").lower().replace("_", " ")


def phase_table(works):
    """단계별 자체 주소와 기간을 읽는다. 단계가 없는 판본은 works에만 남긴다."""
    rows = []
    for work in works.itertuples(index=False):
        for phase in work.roadWorkPhases:
            period = phase.get("timeAndDuration") or {}
            restrictions = phase.get("restrictions") or []
            kinds = [restriction_type(item) for item in restrictions]
            # 차로 폭 축소와 차도 전체 폐쇄에서 폐쇄 차로 수를 추론하지 않는다.
            lanes = [LANE_TYPES[kind] for kind in kinds if kind in LANE_TYPES]
            speeds = []
            for item in restrictions:
                detail = item.get("restriction") or {}
                if (restriction_type(item) == "speed limit" and detail.get("unit") == "km/h"
                        and detail.get("quantity") is not None):
                    speeds.append(detail["quantity"])
            rows.append({
                **{key: getattr(work, key) for key in incidents.VERSION_KEY},
                "phase_id": phase["id"], **incidents.road_address(phase),
                "phase_start": period.get("startTime"), "phase_end": period.get("endTime"),
                "startTime": work.startTime, "endTime": work.endTime,
                "workingHours": phase.get("workingHours") or [],
                "workTypes": phase.get("workTypes") or [], "severity": phase.get("severity"),
                "restrictions": restrictions, "restriction_count": len(restrictions),
                "lane_plan": " · ".join(lanes) or "차로·도로 폐쇄/축소 코드 미확인",
                "speed_limits": tuple(speeds), "comment": phase.get("comment"),
                "restrictionsLiftable": phase.get("restrictionsLiftable"),
                "earlyClosing": work.earlyClosing,
            })

    phases = pd.DataFrame(rows)
    if phases.empty:
        raise ValueError("기재된 작업 단계가 없습니다. 판본별 roadWorkPhases를 확인하세요.")
    if phases["phase_id"].isna().any() or phases.duplicated(PHASE_KEY).any():
        raise ValueError("한 판본 안의 단계 번호 누락 또는 중복")
    for column in ["road", "roadSection", "distance", "secondary_road", "secondary_section", "secondary_distance"]:
        phases[column] = phases[column].astype("Int64")
    for column in ["phase_start", "phase_end"]:
        values = [utc_time(value) if pd.notna(value) else pd.NaT for value in phases[column]]
        phases[column] = pd.to_datetime(values, utc=True)

    # 두 기간의 교집합만 고려한다. 한쪽의 끝이 없으면 임의로 보충하지 않는다.
    phases["valid_from"] = phases[["startTime", "phase_start"]].max(axis=1, skipna=False)
    phases["valid_until"] = phases[["endTime", "phase_end"]].min(axis=1, skipna=False)
    phases["period_ok"] = phases["valid_from"].lt(phases["valid_until"])
    return phases


def restriction_table(phases):
    """제한 한 항목마다 한 행. 수치가 없는 폐쇄 공지도 원문과 함께 남긴다."""
    rows = []
    for phase in phases.itertuples(index=False):
        for number, item in enumerate(phase.restrictions, start=1):
            detail = item.get("restriction") or {}
            rows.append({
                **{key: getattr(phase, key) for key in PHASE_KEY},
                "restriction_number": number, "type": item.get("type"), "kind": restriction_type(item),
                "name": detail.get("name"), "quantity": detail.get("quantity"), "unit": detail.get("unit"),
                "timeAndDuration": detail.get("timeAndDuration"), "description": detail.get("description"),
            })
    return pd.DataFrame(rows, columns=PHASE_KEY + [
        "restriction_number", "type", "kind", "name", "quantity", "unit", "timeAndDuration", "description"
    ])


def local_windows(hours, start, end, first, last):
    """요일표가 있는 경우에만 헬싱키 현지 달력으로 반복 구간을 만든다."""
    if not hours:
        # 기간 자체를 남기되 내내 작업한 것으로 해석하지 않는다.
        return [(start, end)]
    ranges = []
    # 전날 밤 시작해서 첫날 새벽에 끝나는 작업도 찾는다.
    first_day = max(start, first).tz_convert(HELSINKI).date() - timedelta(days=1)
    last_day = min(end, last).tz_convert(HELSINKI).date()
    for rule in hours:
        weekday = WEEKDAYS.index(rule["weekday"].lower())
        begin = time.fromisoformat(rule["startTime"])
        finish = time.fromisoformat(rule["endTime"])
        if begin == finish:
            raise ValueError(f"시작과 끝이 같은 작업 시간은 해석 확인 필요 | {rule}")
        day = first_day + timedelta(days=(weekday - first_day.weekday()) % 7)
        while day <= last_day:
            next_day = day + timedelta(days=int(finish < begin))
            # 자정과 서머타임 경계에서 24시간 고정 덧셈을 피한다. 애매한 시각은 오류로 알린다.
            left = pd.Timestamp(datetime.combine(day, begin)).tz_localize(HELSINKI).tz_convert("UTC")
            right = pd.Timestamp(datetime.combine(next_day, finish)).tz_localize(HELSINKI).tz_convert("UTC")
            left, right = max(left, start), min(right, end)
            if left < right and right > first and left <= last:
                ranges.append((left, right))
            day += timedelta(days=7)

    # 같은 단계 안에서만 겹치거나 맞닿은 작업 시간을 한 번 센다.
    merged = []
    for left, right in sorted(ranges):
        if merged and left <= merged[-1][1]:
            previous, previous_end = merged[-1]
            merged[-1] = (previous, max(previous_end, right))
        else:
            merged.append((left, right))
    return merged


def work_windows(phases, first, last):
    """조회 범위와 겹치는 예정 시간만 반환한다. 실제 시행 여부는 알 수 없다."""
    rows = []
    usable = phases["period_ok"] & phases["earlyClosing"].isna()
    for phase in phases.loc[usable].itertuples(index=False):
        start, end = phase.valid_from, phase.valid_until
        if end <= first or start > last:
            continue
        for left, right in local_windows(phase.workingHours, start, end, first, last):
            rows.append({
                **{key: getattr(phase, key) for key in PHASE_KEY},
                "window_start": left, "window_end": right,
                "basis": "요일 시간표" if phase.workingHours else "기간만 기재",
            })
    return pd.DataFrame(rows, columns=PHASE_KEY + ["window_start", "window_end", "basis"])
