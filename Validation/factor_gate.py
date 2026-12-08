"""Rebuild Ring I notice features and audit archive evidence for the feasibility gate."""

import argparse
from collections import Counter, defaultdict
import gzip
import io
import json
from pathlib import Path
import zipfile

import numpy as np
import pandas as pd
import shapefile

from history import PROJECT, ZONE, write_json
from topology import directions, link_identity, load_links, restriction_sequences


OUT = PROJECT / 'Data/preflight_20261208/factors'
TOPOLOGY = PROJECT / 'Data/validation_20261208/topology'
MESSAGE_SOURCE = 'https://www.digitraffic.fi/en/news/2026/10/27/road-deprecated-apis-en.html'
ROAD_SOURCE = 'https://www.fintraffic.fi/fi/digitaalisetpalvelut-17'
START = pd.Timestamp('2026-09-01', tz=ZONE).tz_convert('UTC')
END = pd.Timestamp('2026-12-08', tz=ZONE).tz_convert('UTC')
TIMES = ['releaseTime', 'versionTime', 'dataUpdatedTime']
LANE_RESTRICTIONS = {'single lane closed', 'multiple lanes closed', 'road closed', 'narrow lanes'}
ACCIDENT_TYPES = {'accident report', 'preliminary accident report'}
FLAGS = ['known_incident', 'known_roadwork', 'known_lane_restriction']


def read_json(path):
    return json.loads(gzip.decompress(path.read_bytes()) if path.suffix == '.gz' else path.read_bytes())


def publication(message):
    if all(message.get(field) for field in TIMES):
        return max(pd.Timestamp(message[field]) for field in TIMES)
    return None


def version_intervals(versions, until):
    ordered = sorted((publication(row), row['version'], row) for row in versions if publication(row) is not None)
    for index, (when, number, row) in enumerate(ordered):
        end, following = (ordered[index + 1][:2] if index + 1 < len(ordered) else (until, number + 1))
        if when < min(end, until):
            # The API can skip source numbers. Preserve unknown replay across the jump.
            yield row, when, min(end, until), following != number + 1


def road_address(location, key):
    address = (location.get(key) or {}).get('roadAddress') or {}
    fields = [address.get(name) for name in ('road', 'roadSection', 'distance')]
    return tuple(fields) if all(isinstance(v, (int, float)) and np.isfinite(v) for v in fields) else None


def address_matches(location, snap):
    """None marks a potential spatial match lacking a consistent carriageway direction."""
    first = road_address(location, 'primaryPoint')
    last = road_address(location, 'secondaryPoint')
    if first is None or first[0] != snap['station_road'] or last and first[0] != last[0]:
        return False
    section, distance = snap['station_section'], snap['station_address_m']
    if last and last != first:
        lower, upper = sorted((first[1:], last[1:]))
        in_range = lower <= (section, distance) <= upper
    else:
        in_range = first[1] == section and abs(first[2] - distance) <= 50
    if not in_range:
        return False
    sign = location.get('direction')
    description = (location.get('directionDescription') or '').lower()
    if sign not in ('pos', 'neg', 'both') or (sign == 'pos' and 'länteen' in description) or (sign == 'neg' and 'itään' in description):
        return None
    return snap['direction'] in {'pos': (1,), 'neg': (2,), 'both': (1, 2)}[sign]


def working_at(stamps, hours):
    if not hours:
        return np.ones(len(stamps), dtype=bool)
    local = stamps.tz_convert(ZONE)
    clock = local.hour * 60 + local.minute
    weekday = local.day_name()
    previous = local.day_name().map(dict(zip(['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'],
                                           ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'])))
    active = np.zeros(len(stamps), dtype=bool)
    for item in hours:
        start_h, start_m = map(int, item['startTime'].split(':')[:2])
        end_h, end_m = map(int, item['endTime'].split(':')[:2])
        start, end = start_h * 60 + start_m, end_h * 60 + end_m
        day = item['weekday']
        if start < end:
            active |= (weekday == day) & (start <= clock) & (clock < end)
        else:
            active |= ((weekday == day) & (clock >= start)) | ((previous == day) & (clock < end))
    return active


def message_parts(row):
    for notice in row.get('announcements', []):
        if notice.get('language', '').lower() != 'fi' or notice.get('earlyClosing') == 'closed':
            continue
        if row['situationType'] == 'road work':
            for phase in notice.get('roadWorkPhases', []):
                restrictions = {rule['type'] for rule in phase.get('restrictions', [])}
                active = ['known_roadwork']
                if restrictions & LANE_RESTRICTIONS:
                    active.append('known_lane_restriction')
                yield phase, active, sorted(restrictions)
        elif row.get('trafficAnnouncementType') != 'ended':
            labels = {feature.get('name', '').lower() for feature in notice.get('features', [])}
            active = []
            if row.get('trafficAnnouncementType') in ACCIDENT_TYPES or 'onnettomuus' in labels:
                active.append('known_incident')
            if any(('ajokaista' in label and 'sulje' in label) or 'tie sulje' in label or 'kaista kavennu' in label for label in labels):
                active.append('known_lane_restriction')
            if active:
                yield notice, active, sorted(labels)


def notice_features(snaps):
    messages = OUT / 'messages'
    list_manifest = read_json(messages / 'lists_manifest.json')
    history_manifest = read_json(messages / 'history_manifest.json')
    snaps = [row for row in snaps if row['station_road'] == 101]
    stamps = pd.date_range(START, END, freq='5min', inclusive='both').as_unit('ns')
    keys = [(x['station_id'], x['direction']) for x in snaps]
    flags = {name: np.zeros((len(keys), len(stamps)), dtype=bool) for name in FLAGS}
    quality = {name: np.zeros((len(keys), len(stamps)), dtype=bool) for name in ('history_version_gap', 'ambiguous_direction_or_ramp')}
    newest = np.full((len(keys), len(stamps)), np.iinfo(np.int64).min, dtype=np.int64)
    count = Counter()
    evidence = []
    for history in history_manifest:
        if 'path' not in history:
            count['missing_histories'] += 1
            continue
        versions = [row.get('properties', row) for row in read_json(messages / history['path'])]
        version_numbers = {row['version'] for row in versions}
        count['confident_contiguous_histories'] += version_numbers == set(range(1, max(version_numbers) + 1))
        count['total_retrieved_histories'] += 1
        count['versions'] += len(versions)
        count['versions_missing_timestamp'] += sum(publication(row) is None for row in versions)
        count['latest_snapshot_had_update_post_release'] += any(pd.Timestamp(row['versionTime']) > pd.Timestamp(row['releaseTime']) for row in versions)
        for row, published, until, gap in version_intervals(versions, END + pd.Timedelta(minutes=5)):
            for part, categories, restrictions in message_parts(row):
                loc = part.get('locationDetails', {}).get('roadAddressLocation') or {}
                desc = ((part.get('location') or {}).get('description') or '').lower()
                ramp = 'rampp' in desc
                window = part.get('timeAndDuration') or {}
                if not window.get('startTime'):
                    count['parts_missing_start'] += 1
                    continue
                start = max(published, pd.Timestamp(window['startTime']), START)
                end = min(until, pd.Timestamp(window['endTime']) if window.get('endTime') else until)
                if start >= end:
                    continue
                positions = np.arange(stamps.searchsorted(start), stamps.searchsorted(end))
                positions = positions[working_at(stamps[positions], part.get('workingHours') or [])]
                if not len(positions):
                    continue
                for index, snap in enumerate(snaps):
                    matched = address_matches(loc, snap)
                    if matched is False:
                        continue
                    if matched is None or ramp:
                        quality['ambiguous_direction_or_ramp'][index, positions] = True
                        continue
                    if gap:
                        quality['history_version_gap'][index, positions] = True
                        continue
                    for name in categories:
                        flags[name][index, positions] = True
                    newest[index, positions] = np.maximum(newest[index, positions], published.value)
                    evidence.append(dict(situation_id=row['situationId'], version=row['version'],
                                         station_id=snap['station_id'], direction=snap['direction'],
                                         categories=categories, notice_type=row.get('trafficAnnouncementType'),
                                         start_origin=stamps[positions[0]].isoformat(),
                                         last_origin=stamps[positions[-1]].isoformat(), number_bins=len(positions),
                                         published_utc=published.isoformat(), effective_start=window['startTime'],
                                         effective_end=window.get('endTime'), road_address=loc,
                                         working_hours=part.get('workingHours'), restriction_types=restrictions,
                                         restrictions_liftable=part.get('restrictionsLiftable'),
                                         history_file=history['path'], **{name: row.get(name) for name in TIMES}))
    frame = pd.DataFrame({'station_id': np.repeat([key[0] for key in keys], len(stamps)),
                          'direction': np.repeat([key[1] for key in keys], len(stamps)),
                          'origin': np.tile(stamps.to_numpy(dtype='datetime64[ns]'), len(keys))})
    frame['origin'] = pd.to_datetime(frame['origin'], utc=True)
    for name, data in flags.items():
        frame[name] = pd.array(np.where(data.flatten(), True, None), dtype='boolean')
    for name, data in quality.items():
        frame[name] = data.flatten()
    frame['latest_publication_utc'] = pd.to_datetime(newest.flatten(), utc=True)
    frame['archive_absence_unverified'] = True
    assert not frame.duplicated(['station_id', 'direction', 'origin']).any()
    assert not (frame['latest_publication_utc'] > frame['origin']).any()
    frame.to_parquet(OUT / 'asof_features.parquet', index=False)
    write_json(OUT / 'asof_notice_evidence.json', evidence)
    monthly = []
    month = frame['origin'].dt.tz_convert(ZONE).sub(pd.Timedelta(minutes=5)).dt.strftime('%Y-%m')
    for label, part in frame[month >= '2026-09'].groupby(month):
        local_first = pd.Timestamp(f'{label}-01', tz=ZONE).tz_convert('UTC')
        local_last = local_first.tz_convert(ZONE) + pd.offsets.MonthBegin()
        relevant = [r for r in evidence if pd.Timestamp(r['start_origin']) < local_last and pd.Timestamp(r['last_origin']) >= local_first]
        monthly.append(dict(month=label, bins=len(part),
                            positive_bins={name: int(part[name].sum()) for name in FLAGS},
                            distinct_situations={name: len({r['situation_id'] for r in relevant if name in r['categories']}) for name in FLAGS},
                            history_gap_bins=int(part['history_version_gap'].sum()),
                            ambiguous_direction_or_ramp_bins=int(part['ambiguous_direction_or_ramp'].sum())))
    summary = dict(source=MESSAGE_SOURCE, results=dict(count), list_manifest=list_manifest,
                   selected_history_count=len(history_manifest), evidence_rows=len(evidence), frame_rows=len(frame),
                   monthly=monthly, forecast_features=FLAGS,
                   clock='Origin UTC, including both boundary times; join to model completed-window origin.',
                   publication_rule='Latest version with max(releaseTime, versionTime, dataUpdatedTime) <= origin. Ended/closed notices do not produce active features. Source-number jumps are unknown during the preceding version interval.',
                   coverage='Positive = a known published message affecting this station address/direction at origin; missing = no defensible positive from this reconstruction. API date lists contain latest snapshots; versions omitted by late spatial revisions, unpublished incidents and unresolved road extent are not independently enumerated.',
                   location='Structured road, section/meter range and pos=direction 1/neg=direction 2. Point tolerance 50m, no ramp assignment, unknown/conflicting direction omitted. Scheduled working hours in Helsinki local time. Lane features describe reported restrictions and do not prove deployment, exact moving work position or lane identity.')
    write_json(OUT / 'asof_summary.json', summary)
    print(json.dumps({'results': summary['results'], 'monthly': monthly}, ensure_ascii=False, indent=2), flush=True)


def attribute_at(records, link, offset, sign):
    directional_code = 2 if sign == 1 else 3
    covering = [row for row in records if row['LINK_ID'] == link and row['VAIK_SUUNT'] in (1, directional_code)
                and row['ALKU_M'] <= offset <= row['LOPPU_M']]
    values = {row['ARVO'] for row in covering if row['ARVO'] is not None}
    if len(values) != 1:
        return None, 'conflict' if values else 'missing', covering
    return next(iter(values)), 'matched', covering


def load_attributes(archive, ids):
    names = {'DR_KAISTOJEN_LUKUMAARA.dbf': 'lanes', 'DR_NOPEUSRAJOITUS.dbf': 'speedlimit',
             'DR_TALVINOPEUSRAJOITUS.dbf': 'winter_speedlimit'}
    tables = defaultdict(lambda: defaultdict(list))
    with zipfile.ZipFile(archive) as bundle:
        for path in bundle.namelist():
            name = names.get(Path(path).name)
            if not name:
                continue
            with shapefile.Reader(dbf=io.BytesIO(bundle.read(path)), encoding='utf-8') as reader:
                for record in reader.iterRecords():
                    row = record.as_dict()
                    key = link_identity(row['LINK_ID'])
                    if key in ids:
                        tables[name][key].append(row)
    return tables


def inbound_ramps(snap, links, arrivals, blocked):
    current = links[snap['link_id']]
    sign = snap['orientation']
    distance = snap['offset_m'] if sign == 1 else current.length - snap['offset_m']
    candidates = []
    visited = set()
    while distance <= 500 and current.id not in visited:
        visited.add(current.id)
        entry = tuple(current.coordinates[0 if sign == 1 else -1])
        continuations = []
        for inbound, orientation in arrivals[entry]:
            if inbound.id == current.id or (link_identity(inbound.id), link_identity(current.id)) in blocked:
                continue
            if inbound.level and current.level and inbound.level != current.level:
                continue
            if inbound.kind == 6:
                candidates.append({'ramp_link_id': inbound.id, 'mainline_link_id': current.id,
                                   'upstream_distance_m': round(distance, 3), 'endpoint_epsg3067_xyz': list(entry)})
            elif inbound.road == current.road and inbound.growth in (1, 2):
                if (orientation == (1 if inbound.growth == 1 else -1)) == (snap['direction'] == 1):
                    continuations.append((inbound, orientation))
        if distance == 500:
            break
        if len(continuations) != 1:
            return candidates, 'branch_or_continuity_limit'
        current, sign = continuations[0]
        distance += current.length
    return candidates, 'checked_500m' if distance >= 500 else 'cycle_limit'


def static_properties(snaps):
    raw = TOPOLOGY / 'raw'
    links, _ = load_links(raw)
    ids = {link_identity(row['link_id']) for row in snaps if 'link_id' in row}
    tables = load_attributes(next(raw.rglob('UUSIMAA.zip')), ids)
    restrictions, via = [], []
    for name, rows in [('DR_KAANTYMISRAJOITUS.dbf', restrictions), ('DR_KAANTRAJ_LINKKI.dbf', via)]:
        for path in raw.rglob(name):
            with shapefile.Reader(dbf=str(path), encoding='utf-8') as reader:
                rows.extend(record.as_dict() for record in reader.iterRecords())
    blocked, _, _ = restriction_sequences(restrictions, via)
    station_roads = {snap['station_road'] for snap in snaps}
    arrivals = defaultdict(list)
    for link in links.values():
        if link.kind == 6 or link.road in station_roads:
            for sign in directions(link.direction_code):
                arrivals[tuple(link.coordinates[-1 if sign == 1 else 0])].append((link, sign))
    rows = []
    for snap in snaps:
        fields = ['station_id', 'direction', 'station_road', 'station_section', 'station_address_m',
                  'link_id', 'offset_m', 'orientation', 'carriageway']
        row = {name: snap.get(name) for name in fields}
        row['snap_status'] = snap['status']
        row['snap_review_reasons'] = snap.get('review_reasons', [])
        row['geometry_snapshot_date'] = '2026-08-31'
        row['release'] = 'Digiroad 2/2026'
        for name in ['lanes', 'speedlimit', 'winter_speedlimit']:
            value, status, covering = None, 'snap_unverified', []
            if snap['status'] == 'matched':
                records = tables[name][link_identity(snap['link_id'])]
                value, status, covering = attribute_at(records, snap['link_id'], snap['offset_m'], snap['orientation'])
                if status == 'missing' and records and all(r['LINK_ID'] != snap['link_id'] for r in records):
                    status = 'link_version_mismatch'
                if name == 'lanes' and snap['ajosuunta'] == 2 and any(r['VAIK_SUUNT'] == 1 for r in covering):
                    value, status = None, 'both_directions_combined_or_ambiguous'
            row.update({name: value, f'{name}_status': status, f'{name}_source': covering})
        ramp_rows, merge_status = [], 'snap_unverified'
        if snap['status'] == 'matched':
            ramp_rows, merge_status = inbound_ramps(snap, links, arrivals, blocked)
        row.update(merge=bool(ramp_rows) if ramp_rows or merge_status == 'checked_500m' else None,
                   merge_status=merge_status, upstream_ramp_candidates=ramp_rows)
        rows.append(row)
    flat = pd.DataFrame([{key: value for key, value in row.items() if not isinstance(value, list)} for row in rows])
    assert not flat.duplicated(['station_id', 'direction']).any()
    flat.to_parquet(OUT / 'static_properties.parquet', index=False)
    write_json(OUT / 'static_properties.json', rows)
    summary = {}
    for scope, states in [('ring_i', [row for row in rows if row['station_road'] == 101]), ('all_candidates', rows)]:
        summary[scope] = {'station_direction_count': len(states),
                          **{name: dict(Counter(row[name] for row in states)) for name in
                             ['snap_status', 'lanes_status', 'speedlimit_status', 'winter_speedlimit_status', 'merge_status']},
                          'confirmed_lane_speed_pairs': sum(row['lanes'] is not None and row['speedlimit'] is not None for row in states),
                          'direct_inbound_ramp_candidates': sum(row['merge'] is True for row in states)}
    summary['source'] = ROAD_SOURCE
    summary['method'] = ('Exact link version, 2D geometry snap offset inside ALKU_M/LOPPU_M, and VAIK_SUUNT '
                         'matching digitization orientation. Missing directional lane count stays unknown. '
                         'Merge tests use incoming ramp links at exact XYZ endpoints up to 500 m upstream plus two-link turn exclusions. '
                         'A candidate is connected topology, and does not measure taper geometry, merge volume or capacity.')
    summary['scope_limit'] = ('2026-08-31 geometry snapshot published in September 2026. The verified archive object was last modified '
                              '2026-09-14 12:12:57 UTC; first public access time was not established. '
                              'Attributes have no independently observed change history.')
    write_json(OUT / 'static_summary.json', summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)


def availability_summary():
    from history import SOURCE

    root = OUT / 'availability'
    rows = read_json(root / 'daily_probe_manifest.json')
    stations = read_json(root / 'stations.json')
    assert len({(row['station_id'], row['date']) for row in rows}) == len(rows)
    valid = [r for r in rows if r['status'] in {'cached', 'downloaded', 'reused'} and r.get('http_status') == 200
             and r.get('schema_ok', r.get('quality', {}).get('schema_ok')) is True]
    output = []
    for day, count in sorted(Counter(row['date'] for row in rows).items()):
        subset = [r for r in rows if r['date'] == day]
        metadata_excluded = sum(r['status'] == 'metadata_pre_start_not_probed' for r in subset)
        good = [r for r in valid if r['date'] == day]
        late_or_early = [r for r in good if ('first_local_hour_minute' in r and r['first_local_hour_minute'][0] > 0) or
                         ('last_local_hour_minute' in r and r['last_local_hour_minute'][0] < 23)]
        output.append({'local_date': day, 'selected_stations': count, 'pre_start_metadata_excluded': metadata_excluded,
                       'eligible_sample': count - metadata_excluded, 'full_response_schema_ok': len(good),
                       'status_counts': dict(Counter(r['status'] for r in subset)),
                       'first_or_last_local_hour_missing_in_new_responses': [
                           {k: r[k] for k in ['station_id', 'first_local_hour_minute', 'last_local_hour_minute', 'raw_rows']}
                           for r in late_or_early],
                       'checked_non_success': [r for r in subset if r['status'] != 'metadata_pre_start_not_probed' and r not in good]})
    valid_by_station = Counter(row['station_id'] for row in valid)
    summary = {'source': SOURCE, 'station_count': len(stations), 'start_time_present': sum(bool(s['start_time_utc']) for s in stations),
               'start_during_autumn': [s for s in stations if (s['start_time_utc'] or '') >= '2026-09-01'],
               'sample_or_prestart_classified_station_days': len(rows), 'sample_dates': output,
               'eligible_sample_station_days': sum(r['eligible_sample'] for r in output),
               'full_response_schema_ok_station_days': len(valid),
               'stations_with_valid_response_on_at_least_one_date': len(valid_by_station),
               'stations_with_valid_response_on_all_three_dates': sum(n == 3 for n in valid_by_station.values()),
               'followup': 'followup_errors.json lists repeat and ±1-day sensitivity tests separately.',
               'method': 'One purposive local calendar date per month; whole HTTP 200 file responses (including verified files in the existing Ring I corpus), 16-field schema and station/date identity. A full API file does not establish full-day observation coverage. Whole-period missingness and temporal continuity were not estimated. Dates excluded by start metadata were not requested.'}
    write_json(root / 'summary.json', summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['asof', 'static', 'availability'])
    args = parser.parse_args()
    snaps = read_json(TOPOLOGY / 'station_snaps.json')
    if args.mode == 'asof':
        notice_features(snaps)
    elif args.mode == 'static':
        static_properties(snaps)
    else:
        availability_summary()


if __name__ == '__main__':
    main()
