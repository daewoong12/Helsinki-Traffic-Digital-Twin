"""FMI 과거 기상 관측을 보관하고 예측 시점보다 앞선 값만 연결합니다."""
import hashlib
import json
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'Data/validation_20261208/weather'
PARAMETERS = ['t2m', 'rh', 'ws_10min', 'r_1h']
NS = {'b': 'http://xml.fmi.fi/schema/wfs/2.0'}


def parse_weather(body):
    rows = []
    for element in ET.fromstring(body).findall('.//b:BsWfsElement', NS):
        rows.append((element.findtext('b:Time', namespaces=NS),
                     element.findtext('b:ParameterName', namespaces=NS),
                     float(element.findtext('b:ParameterValue', namespaces=NS))))
    if not rows:
        raise ValueError('FMI 응답에 기상 관측이 없습니다.')
    frame = pd.DataFrame(rows, columns=['time', 'parameter', 'value'])
    frame['time'] = pd.to_datetime(frame['time'], utc=True, errors='raise')
    if frame.duplicated(['time', 'parameter']).any():
        raise ValueError('한 관측소 요청에서 같은 시각/항목이 중복됐습니다.')
    return frame.pivot(index='time', columns='parameter', values='value').sort_index()


def attach_weather(origins, weather):
    # 과거 아카이브에는 당시 도착 시간이 없어 60분 지연을 가정합니다. 운영 SLA 검증은 별도입니다.
    left = pd.DataFrame({'origin': pd.DatetimeIndex(pd.to_datetime(origins, utc=True)).as_unit('ns'), 'row': np.arange(len(origins))})
    right = weather.copy().rename(columns=lambda c: 'weather_' + c)
    right.index = pd.DatetimeIndex(pd.to_datetime(right.index, utc=True)).as_unit('ns')
    right['weather_observed_at'] = right.index
    right['assumed_available_at'] = right.index + pd.Timedelta(hours=1)
    joined = pd.merge_asof(left.sort_values('origin'), right.reset_index(drop=True).sort_values('assumed_available_at'),
                           left_on='origin', right_on='assumed_available_at', direction='backward',
                           tolerance=pd.Timedelta(hours=2))
    joined = joined.sort_values('row').reset_index(drop=True)
    joined['weather_age_minutes'] = (joined['origin'] - joined['weather_observed_at']).dt.total_seconds() / 60
    return joined.drop(columns=['origin', 'row', 'assumed_available_at'])


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    start = pd.Timestamp('2026-08-31T00:00:00Z')
    stop = pd.Timestamp('2026-12-01T00:00:00Z')
    cursor, frames, manifest = start, [], []
    with requests.Session() as session:
        while cursor < stop:
            end = min(cursor + pd.Timedelta(days=7), stop)
            target = OUT / f'kaisaniemi_{cursor.date()}_{(end-pd.Timedelta(hours=1)).date()}.xml'
            params = {'service': 'WFS', 'version': '2.0.0', 'request': 'getFeature',
                      'storedquery_id': 'fmi::observations::weather::simple', 'fmisid': '100971',
                      'parameters': ','.join(PARAMETERS), 'timestep': '60',
                      'starttime': cursor.isoformat(), 'endtime': (end-pd.Timedelta(hours=1)).isoformat()}
            url = requests.Request('GET', 'https://opendata.fmi.fi/wfs', params=params).prepare().url
            cached = target.exists()
            if cached:
                body = target.read_bytes()
            else:
                for attempt in range(3):
                    try:
                        response = session.get(url, timeout=(15, 90))
                        response.raise_for_status()
                        body = response.content
                        parse_weather(body)
                        target.write_bytes(body)
                        break
                    except (requests.RequestException, ValueError, ET.ParseError):
                        if attempt == 2:
                            raise
                        time.sleep(2 * (attempt + 1))
            frame = parse_weather(body)
            if frame.index.min() < cursor or frame.index.max() >= end:
                raise ValueError('FMI 응답 시간이 요청 범위를 벗어났습니다.')
            frames.append(frame)
            manifest.append({'file': target.name, 'url': url, 'cached': cached,
                             'retrieved_utc': datetime.now(timezone.utc).isoformat(),
                             'sha256': hashlib.sha256(body).hexdigest(), 'hours_returned': len(frame)})
            (OUT / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
            print(f'Weather chunks: {len(frames)}, through {end.date()}', flush=True)
            cursor = end
    frame = pd.concat(frames).reindex(pd.date_range(start, stop, freq='h', inclusive='left'))[PARAMETERS]
    if frame.index.has_duplicates:
        raise ValueError('기상 집계 시각이 중복됐습니다.')
    ranges = {'t2m': (-70, 60), 'rh': (0, 100), 'ws_10min': (0, 100), 'r_1h': (0, 500)}
    outliers = {}
    for key, (low, high) in ranges.items():
        bad = frame[key].notna() & ~frame[key].between(low, high)
        outliers[key] = int(bad.sum())
        frame.loc[bad, key] = np.nan
    frame.to_parquet(OUT / 'weather_hourly.parquet')
    summary = {'station_id': 100971, 'name': 'Helsinki Kaisaniemi', 'coordinates': [24.94459, 60.17523],
               'start_utc': start.isoformat(), 'end_exclusive_utc': stop.isoformat(), 'expected_hours': len(frame),
               'finite_hours': {p: int(frame[p].notna().sum()) for p in PARAMETERS},
               'missing_percent': {p: float(frame[p].isna().mean()*100) for p in PARAMETERS},
               'out_of_range': outliers, 'units': {'t2m':'degC','rh':'%','ws_10min':'m/s','r_1h':'mm'},
               'limitations': ['지역 기상 대리값이며 도로 표면 상태를 직접 측정하지 않음',
                               '당시 발표·수정·전송 이력은 없음. 모델 결합 시 관측 후 60분 지연 가정']}
    (OUT / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
