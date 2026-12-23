"""수신 마감을 재현하고 결측 원인을 비교한다. EC2나 보완표에 쓰지 않는다."""

import pandas as pd

from Analysis.ring1_data import HELSINKI, KEYS, PAIR, STEP, VALUES

WAITS = (0, 2, 5, 10, 30)
REASONS = ["late", "not_found", "partial"]


def replay(grid, snapshots, seconds=0, *, prefer_complete=False):
    """기존의 '같은 측정 행에서 마지막으로 도착한 항목' 규칙으로 과거를 재생한다."""
    wait = pd.Timedelta(seconds=seconds)
    if pd.isna(wait) or wait < pd.Timedelta(0) or wait >= STEP:
        raise ValueError("대기 시간은 0초 이상 5분 미만으로 지정하세요.")

    # as_of는 측정 구간의 끝이다. 수신 마감만 옮긴다. 다음 구간 측정치는 쓰지 않는다.
    eligible = snapshots["last_received_at"] <= snapshots["as_of"] + wait
    candidates = snapshots.loc[eligible].sort_values("measured_at")
    if prefer_complete:
        # 완전한 행을 먼저 선택한다. 그런 행이 없으면 최신 부분 행의 실제 0도 보존한다.
        candidates = candidates.assign(complete=candidates[VALUES].notna().all(axis=1))
        candidates = candidates.sort_values(["complete", "measured_at"]).drop(columns="complete")
    chosen = candidates.drop_duplicates(KEYS, keep="last")
    table = grid.merge(chosen, on=KEYS, how="left", validate="one_to_one")
    table["wait_seconds"] = seconds
    table["decision_at"] = table["as_of"] + wait
    table["start_utc"] = table["as_of"] - STEP
    table["start_local"] = table["start_utc"].dt.tz_convert(HELSINKI)
    table["utc_day"] = table["start_utc"].dt.date
    table["local_day"] = table["start_local"].dt.date
    table["local_hour"] = table["start_local"].dt.hour

    # first_ready_at은 사후 결측 진단용이다. 선택 조건이나 모델 입력에 쓰지 않는다.
    arrival = snapshots.groupby(KEYS, as_index=False).agg(first_ready_at=("last_received_at", "min"))
    table = table.merge(arrival, on=KEYS, how="left", validate="one_to_one")
    table["no_row"] = table["measured_at"].isna()
    table["missing"] = table[VALUES].isna().any(axis=1)
    table["partial"] = table["missing"] & ~table["no_row"]
    table["zero_flow"] = table["flow"].eq(0)
    table["late"] = table["no_row"] & (table["first_ready_at"] > table["decision_at"])
    table["not_found"] = table["no_row"] & table["first_ready_at"].isna()
    if not table[REASONS].sum(axis=1).eq(table["missing"].astype(int)).all():
        raise ValueError("결측 사유가 겹치거나 누락됐습니다.")
    if (table["last_received_at"] > table["decision_at"]).any():
        raise ValueError("마감 시각보다 뒤에 도착한 행이 선택됐습니다.")
    return table


def summarize_gaps(table, group_columns):
    """시간표의 모든 행을 분모로 쓴다. 결측 유형별 합계도 함께 보여 준다."""
    result = table.groupby(group_columns, as_index=False, observed=True).agg(
        total=("as_of", "size"),
        missing_count=("missing", "sum"),
        late_count=("late", "sum"),
        not_found_count=("not_found", "sum"),
        partial_count=("partial", "sum"),
    )
    result["missing_pct"] = result["missing_count"] / result["total"] * 100
    if result["total"].sum() != len(table) or result["missing_count"].sum() != table["missing"].sum():
        raise ValueError("집계 전후의 전체 구간 수 또는 결측 합계가 다릅니다.")
    return result


def show_gaps(table):
    """계산용 열과 정밀도는 보존하고 출력할 때만 읽기 쉬운 단위로 바꾼다."""
    labels = {
        "station_id": "관측소", "station": "이름", "direction": "방향",
        "utc_day": "날짜 (UTC)", "local_day": "날짜 (헬싱키)", "local_hour": "시 (헬싱키)",
        "wait_seconds": "대기 (초)", "total": "전체 구간", "missing_count": "결측 구간",
        "late_count": "마감 후 도착", "not_found_count": "기록 못 찾음",
        "partial_count": "일부 결측", "missing_pct": "결측률 (%)",
        "recovered_count": "새로 완전해짐", "new_count": "새 결측", "policy": "행 선택 기준",
    }
    return table.rename(columns=labels).round(2)


def show_traffic(table, names):
    """기준 시각과 측정 시각을 분리한다. 표시 시각은 모두 헬싱키 현지 시각이다."""
    view = table[KEYS + ["measured_at", "wait_seconds"] + VALUES].copy()
    view.insert(1, "station", view["station_id"].map(names))
    for column in ["as_of", "measured_at"]:
        view[column] = view[column].dt.tz_convert(HELSINKI)
    return view.rename(columns={
        "station_id": "관측소", "station": "이름", "direction": "방향",
        "as_of": "기준 (헬싱키)", "measured_at": "측정 (헬싱키)", "wait_seconds": "대기 (초)",
        "speed": "평균속도 (km/h)", "flow": "교통량 (대/h)", "speed_ratio": "속도비 (%)",
    })


def gap_runs(table):
    """한 조건의 한 관측소·방향에서 5분 간격으로 이어진 결측을 한 번으로 센다."""
    if table.duplicated(KEYS).any():
        raise ValueError("한 번에 대기 시간과 행 선택 기준을 한 가지씩 넣으세요.")
    gaps = table.loc[table["missing"]].sort_values(KEYS).copy()
    # 정상 구간이 끼거나 다른 지점·방향으로 넘어가면 새 묶음을 시작한다.
    step = gaps.groupby(PAIR)["as_of"].diff()
    gaps["run"] = step.ne(STEP).cumsum()
    runs = gaps.groupby(PAIR + ["run"], as_index=False).agg(
        start=("start_utc", "min"), end=("as_of", "max"), windows=("as_of", "size"),
        late=("late", "sum"), not_found=("not_found", "sum"), partial=("partial", "sum"),
    )
    runs["minutes"] = runs["windows"] * (STEP // pd.Timedelta(minutes=1))
    # 분석 시작 또는 끝에 걸친 공백은 실제 지속 시간의 하한이다.
    runs["at_boundary"] = runs["start"].eq(table["start_utc"].min()) | runs["end"].eq(table["as_of"].max())
    if runs["windows"].sum() != len(gaps) or not (runs["end"] - runs["start"]).eq(runs["windows"] * STEP).all():
        raise ValueError("결측 구간별 합계와 지속 시간이 일치하지 않습니다.")
    return runs.drop(columns="run").sort_values("minutes", ascending=False, ignore_index=True)