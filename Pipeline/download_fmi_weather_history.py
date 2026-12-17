"""Kehä I 주변 FMI 관측 자료와 일별 통계를 원래 보고된 시각으로 보존합니다."""
import json
import math
import sys
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
import requests

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Config.settings import DATA, PROJECT

DAYS = (date(2026, 12, 14), date(2026, 12, 15))
AREA = "24.68,60.16,25.18,60.32"  # 서쪽 경도, 남쪽 위도, 동쪽 경도, 북쪽 위도
CATALOG = PROJECT / "Config" / "fmi_weather_fields.csv"
QUERIES = {
    "observations": "fmi::observations::weather::multipointcoverage",
    "daily": "fmi::observations::weather::daily::multipointcoverage",
}
SOURCE = "Finnish Meteorological Institute (CC BY 4.0)"
GML_ID = "{http://www.opengis.net/gml/3.2}id"
HREF = "{http://www.w3.org/1999/xlink}href"


def query_url(day, series, fields):
    # timestep을 생략하면 정각으로 제한하지 않고 관측소의 원래 시각을 받습니다.
    params = {
        "service": "WFS", "version": "2.0.0", "request": "GetFeature",
        "storedquery_id": QUERIES[series], "bbox": AREA,
        "parameters": ",".join(fields),
        "starttime": f"{day}T00:00:00Z", "endtime": f"{day}T23:59:59Z",
    }
    return requests.Request("GET", "https://opendata.fmi.fi/wfs", params=params).prepare().url


def download(url):
    response = requests.get(url, timeout=60)
    response.raise_for_status()
    return {
        "url": response.url,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "xml": response.content.decode("utf-8"),
    }


def station_lookup(root):
    # 위치 순서에 의존하지 않고 FMI가 준 관측소와 좌표의 참조 관계를 따라갑니다.
    points = {
        "#" + point.attrib[GML_ID]: tuple(map(float, point.findtext("{*}pos").split()))
        for point in root.findall(".//{*}Point")
    }
    locations = {}
    west, south, east, north = map(float, AREA.split(","))
    for location in root.findall(".//{*}Location"):
        reference = location.find("{*}representativePoint").attrib[HREF]
        latitude, longitude = points[reference]
        if not (south <= latitude <= north and west <= longitude <= east):
            raise ValueError(f"조회 범위를 벗어난 지점 | {reference}")
        if (latitude, longitude) in locations:
            raise ValueError(f"좌표가 겹치는 관측소 | {reference}")
        locations[latitude, longitude] = (
            location.findtext("{*}identifier"), location.findtext("{*}name")
        )
    return locations


def make_table(record, day, fields):
    root = ET.fromstring(record["xml"])
    if root.get("numberReturned") != "1" or root.get("numberMatched") != "1":
        raise ValueError(f"{day} FMI 응답이 비었거나 불완전합니다.")

    locations = station_lookup(root)
    columns = [element.attrib["name"].lower() for element in root.findall(".//{*}field")]
    if sorted(columns) != sorted(fields):
        raise ValueError(f"{day} 요청 항목과 응답 열이 일치하지 않습니다.")

    # 위치·시각과 측정값은 서로 다른 XML 태그에 같은 행 순서로 담겨 있습니다.
    positions = root.findtext(".//{*}positions", "").strip().splitlines()
    readings = root.findtext(".//{*}doubleOrNilReasonTupleList", "").strip().splitlines()
    rows = []
    for position, reading in zip(positions, readings, strict=True):
        latitude, longitude, seconds = position.split()
        coordinates = float(latitude), float(longitude)
        station, name = locations[coordinates]
        measured_at = datetime.fromtimestamp(int(seconds), timezone.utc)
        values = [float(value) for value in reading.split()]
        if measured_at.date() != day or len(values) != len(columns):
            raise ValueError(f"{day} 날짜 또는 측정 항목 수 확인 필요 | {station}")
        # NaN은 미관측입니다. 실제 0과 음수, 기상청의 상태 코드는 그대로 둡니다.
        if any(math.isinf(value) for value in values):
            raise ValueError(f"{day} 유효하지 않은 무한대 값 | {station}")
        if any(math.isfinite(value) for value in values):
            rows.append([station, name, *coordinates, measured_at, *values])

    identity = ["fmi_id", "name", "latitude", "longitude", "measured_at"]
    table = pd.DataFrame(rows, columns=identity + columns)
    if table.empty or table[identity].isna().any().any() or table.duplicated(["fmi_id", "measured_at"]).any():
        raise ValueError(f"{day} 관측소·시각 누락 또는 중복")
    table["fetched_at"] = record["fetched_at"]
    return table[identity + fields + ["fetched_at"]].sort_values(["fmi_id", "measured_at"])


def coverage_table(tables, catalog):
    # 관측 주기는 이름의 '평균 시간'과 다를 수 있어 실제 시각 차이로 확인합니다.
    rows = []
    for series, table in tables.items():
        for station, group in table.groupby("fmi_id"):
            for field in catalog[catalog.series == series].itertuples():
                times = group.loc[group[field.field].notna(), "measured_at"].sort_values()
                if times.empty:
                    continue
                gaps = times.diff().dt.total_seconds().dropna()
                counts = times.dt.date.value_counts()
                rows.append({
                    "series": series, "fmi_id": station, "name": group["name"].iloc[0],
                    "field": field.field, "description_ko": field.description_ko, "unit": field.unit,
                    "parameter_id": field.parameter_id, "first_utc": times.iloc[0], "last_utc": times.iloc[-1],
                    "min_interval_seconds": gaps.min(), "median_interval_seconds": gaps.median(),
                    **{str(day): counts.get(day, 0) for day in DAYS},
                    "valid_values": len(times),
                })
    return pd.DataFrame(rows)


def main():
    # 이 기간과 위치에서 값이 확인된 FMI 항목을 번호별로 한 번씩 요청합니다.
    catalog = pd.read_csv(CATALOG)
    if catalog.parameter_id.duplicated().any() or catalog.field.duplicated().any():
        raise ValueError("FMI 항목 번호 또는 이름 중복")
    groups = {key: catalog.loc[catalog.series == key, "field"].tolist() for key in QUERIES}
    history = DATA / "history" / "fmi_weather"
    output = DATA / "processed" / "fmi_weather"
    summary = output / "summary"
    for folder in (history, summary):
        folder.mkdir(parents=True, exist_ok=True)

    # 두 날짜를 모두 검증한 다음에만 사용자가 여는 결과 파일을 갱신합니다.
    with TemporaryDirectory(dir=history) as workspace:
        stage = Path(workspace)
        tables = {key: [] for key in groups}
        for day in DAYS:
            raw = history / f"{day}.json"
            cached = json.loads(raw.read_bytes()) if raw.exists() else {}
            record = {"source": SOURCE}
            for key, fields in groups.items():
                url = query_url(day, key, fields)
                existing = cached.get(key, {})
                if existing.get("url") == url:
                    item = existing
                else:
                    item = download(url)
                table = make_table(item, day, fields)
                record[key] = item
                tables[key].append(table)
                print(day, key, "기존" if item is existing else "다운로드",
                      "지점", table.fmi_id.nunique(), "행", len(table),
                      "측정값", table[fields].count().sum())

            if record != cached:
                (stage / raw.name).write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
            tables["observations"][-1].to_csv(stage / f"{day}.csv", index=False, encoding="utf-8-sig")

        combined = {key: pd.concat(parts, ignore_index=True) for key, parts in tables.items()}
        coverage = coverage_table(combined, catalog)
        combined["daily"].to_csv(stage / "daily.csv", index=False, encoding="utf-8-sig")
        coverage.to_csv(stage / "coverage.csv", index=False, encoding="utf-8-sig")
        print("확인된 항목", coverage.field.nunique(), "유효한 값", coverage.valid_values.sum())

        for day in DAYS:
            if (stage / f"{day}.json").exists():
                (stage / f"{day}.json").replace(history / f"{day}.json")
            (stage / f"{day}.csv").replace(output / f"{day}.csv")
        for name in ("daily.csv", "coverage.csv"):
            (stage / name).replace(summary / name)


if __name__ == "__main__":
    main()
