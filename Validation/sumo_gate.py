"""Vartiokylä 도로·관측 재생·비교의 일회성 착수 검증."""

from collections import defaultdict
import argparse
from functools import partial
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import random
from statistics import mean
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile

import networkx as nx
import pandas as pd
from pyproj import Transformer
import shapefile
from shapely.geometry import LineString, Point, box
import sumolib

from history import PROJECT, write_json


OUT = PROJECT / 'Data/preflight_20261208/sumo'
DATA = PROJECT / 'Data/validation_20261208'
ORIGIN = (25.082548, 60.219097)
PROJECTION = f'+proj=tmerc +lat_0={ORIGIN[1]} +lon_0={ORIGIN[0]} +k=1 +ellps=WGS84'
SUMO_DIR = Path(sys.prefix) / 'Lib/site-packages/sumo'
SUMO_DATA = Path(sys.prefix) / 'Lib/site-packages/sumo_data'
OSM_TILES = {
    'west-south': '25.014,60.205,25.057,60.229',
    'west-north': '25.014,60.228,25.057,60.250',
    'east-inner-south': '25.054,60.205,25.077,60.229',
    'east-outer-south': '25.076,60.205,25.097,60.229',
    'east-inner-north': '25.054,60.228,25.077,60.250',
    'east-outer-north': '25.076,60.228,25.097,60.250',
}
SCENE_BOUNDS = (-1250, -1050, 360, 1400)
SEEDS = (101, 207, 313)
TRAIN = ('2026-10-06 06:45', '2026-10-07 06:45', '2026-10-08 06:45')
HOLDOUT = ('2026-11-17 06:45', '2026-11-18 06:45', '2026-11-19 06:45')
SCENARIOS = {
    'baseline': None,
    'lane_work': (900, 1800),
    'incident_clear_early': (900, 1200),
    'incident_clear_late': (900, 2100),
    'incident_clear_late_detour': (900, 2100),
    'weather_sensitivity': None,
}
EVENT_START = '2026-09-20 20:45'
EVENT_END_S = 29700


def signed_yaw(heading):
    return (270 - heading) % 360 - 180


def count_states(planned, inserted, arrived, removed):
    if not 0 <= arrived + removed <= inserted <= planned or min(arrived, removed) < 0:
        raise ValueError('Simulation vehicle accounting failed')
    return dict(planned=planned, inserted=inserted, arrived=arrived, running=inserted-arrived-removed,
                uninserted=planned-inserted, removed=removed, unarrived_total=planned-arrived)


def weighted_speed(counts_and_speeds):
    usable = [(count, speed) for count, speed in counts_and_speeds if count > 0 and speed >= 0]
    count = sum(count for count, _ in usable)
    return 3.6 * sum(count * speed for count, speed in usable) / count if count else None


def split_count(total, share):
    if total < 0 or not 0 <= share <= 1:
        raise ValueError('Invalid demand allocation')
    first = round(total * share)
    return first, total - first


def binary(name):
    return str(SUMO_DIR / 'bin' / f'{name}.exe')


def environment():
    return dict(os.environ, SUMO_HOME=str(SUMO_DATA))


def build_network():
    tiles = [OUT / f'osm_{name}.xml' for name in OSM_TILES]
    with (OUT / 'netconvert.log').open('w', encoding='utf-8') as log:
        subprocess.run([binary('netconvert'), '--osm-files', ','.join(map(str, tiles)),
                        '--output-file', str(OUT / 'corridor.net.xml'), '--proj', PROJECTION,
                        '--offset.disable-normalization', 'true', '--keep-edges.by-vclass', 'passenger',
                        '--remove-edges.isolated', 'true', '--no-turnarounds', 'true',
                        '--tls.guess-signals', 'true', '--tls.join', 'true', '--osm.extra-attributes',
                        'ref,lanes,maxspeed,oneway,lanes:forward,lanes:backward'],
                       env=environment(), stdout=log, stderr=subprocess.STDOUT, check=True)


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def ring_graph(network):
    ring = [edge for edge in network.getEdges() if edge.getParam('ref') == '101']
    graph = nx.DiGraph()
    graph.add_nodes_from(ring)
    for edge in ring:
        for following in edge.getOutgoing():
            if following in graph:
                graph.add_edge(edge, following, seconds=following.getLength() / following.getSpeed())
    return graph


def detectors(network, ring):
    transformer = Transformer.from_crs(3067, 4326, always_xy=True)
    result = {}
    snaps = json.loads((DATA / 'topology/station_snaps.json').read_text(encoding='utf-8'))
    for row in snaps:
        station, direction = row['station_id'], row['direction']
        if station not in (23149, 23011):
            continue
        point = Point(network.convertLonLat2XY(*transformer.transform(*row['snap_xyz'][:2])))
        edge = min(ring, key=lambda candidate: LineString(candidate.getShape()).distance(point))
        distance = LineString(edge.getShape()).distance(point)
        if distance >= 5 or row['status'] != 'matched':
            raise ValueError(f'Detector correspondence unresolved: {station}/{direction}: {distance}')
        result[station, direction] = edge, point, row
    return result


def scene_base(network, matches):
    bounds = box(*SCENE_BOUNDS)
    roads = []
    major = {'motorway', 'trunk', 'primary', 'secondary', 'tertiary'}
    for edge in sorted(network.getEdges(), key=lambda item: item.getID()):
        if edge.getFunction() == 'internal' or not (edge.getType().split('.')[-1].split('_')[0] in major):
            continue
        if LineString(edge.getShape()).intersects(bounds):
            roads.append({'id': edge.getID(), 'points': edge.getShape3D(includeJunctions=True),
                          'width_m': sum(lane.getWidth() for lane in edge.getLanes())})
    anchors = [{'id': station, 'direction': direction, 'x_m': point.x, 'y_m': point.y,
                'z_m': 0, 'edge': edge.getID(), 'longitude': row['station_lon'],
                'latitude': row['station_lat']}
               for (station, direction), (edge, point, row) in matches.items()]
    return {'origin_lon': ORIGIN[0], 'origin_lat': ORIGIN[1], 'coordinate_system': 'local_meters',
            'axes': 'X east, Y north, Z up; yaw from +X toward +Y', 'roads': roads, 'anchors': anchors,
            'frames': [], 'scenario': 'ROAD_GEOMETRY_ONLY',
            'provenance': {'network': 'OpenStreetMap contributors, ODbL, imported by SUMO netconvert',
                           'openstreetmap_attribution': 'https://www.openstreetmap.org/copyright',
                           'network_file': 'corridor.net.xml', 'projection': PROJECTION,
                           'vertical': 'Z=0 planar prototype; absolute elevation and grade separation are not rendered.',
                           'station_anchor': 'Digiroad directional snap in EPSG:3067, transformed to SUMO XY.'}}


def official_attributes(matches):
    raw = DATA / 'topology/raw/UUSIMAA.zip'
    ids = {row['link_id'] for _, _, row in matches.values()}
    attrs = defaultdict(list)
    field_names = {'DR_NOPEUSRAJOITUS': 'speed', 'DR_KAISTOJEN_LUKUMAARA': 'lanes'}
    with zipfile.ZipFile(raw) as archive:
        for member in archive.namelist():
            field = field_names.get(Path(member).stem)
            if not field or not member.endswith('.dbf'):
                continue
            with shapefile.Reader(dbf=io.BytesIO(archive.read(member)), encoding='utf-8') as table:
                for record in table.iterRecords():
                    row = record.as_dict()
                    if row['LINK_ID'] in ids:
                        attrs[row['LINK_ID'], field].append(row)
    result = []
    for (station, direction), (edge, point, row) in matches.items():
        offset = row['offset_m']
        sign_code = 2 if row['orientation'] == 1 else 3
        link = row['link_id']
        applicable = {}
        for key in field_names.values():
            applicable[key] = [record for record in attrs[link, key]
                               if record['VAIK_SUUNT'] in (1, sign_code) and
                               record['ALKU_M'] <= offset <= record['LOPPU_M']]
        limit, lanes = round(edge.getSpeed() * 3.6), edge.getLaneNumber()
        official_limits = {r['ARVO'] for r in applicable['speed']}
        # 자료 설명서 4.4.14는 분리 양방향의 2+2 차로를 별도 레코드 없이 표현합니다.
        official_lanes = {r['ARVO'] for r in applicable['lanes']} or {2}
        result.append({'station': station, 'direction': direction, 'osm_sumo_edge': edge.getID(),
                       'osm_tags': edge.getParams(), 'digiroad_link': link, 'digiroad_offset_m': offset,
                       'osm_to_digiroad_offset_m': LineString(edge.getShape()).distance(point),
                       'posted_speed_kmh': limit, 'lanes': lanes, 'digiroad_carriageway': row['carriageway'],
                       'digiroad_lane_record_covers_detector': bool(applicable['lanes']),
                       'lanes_crosscheck': official_lanes == {lanes} and row['carriageway'] in (1, 2),
                       'speed_crosscheck': official_limits == {limit},
                       'records': {'matching': applicable, 'all_link_lanes': attrs[link, 'lanes']},
                       'road_address_residual_m': row['address_residual_m']})
    return result


def route_sets(network, graph, matches):
    east0, east1 = [matches[station, 1][0] for station in (23149, 23011)]
    west0, west1 = [matches[station, 2][0] for station in (23011, 23149)]
    east = nx.shortest_path(graph, east0, east1, weight='seconds')
    west = nx.shortest_path(graph, west0, west1, weight='seconds')
    for path in (east, west):
        path.insert(0, next(iter(graph.predecessors(path[0]))))
        path.append(next(iter(graph.successors(path[-1]))))
    # Itäkeskus 교차로 뒤에서야 원래 목적지를 공유하는 우회 연결이 있습니다.
    east.extend(nx.shortest_path(graph, east[-1], network.getEdge('30250832'), weight='seconds')[1:])

    # shortcut: 회전량이 없어서 중간 순유출입을 실제 램프 한 곳씩에 배정, 램프 계수기 확보 후 분리합니다.
    east_split = network.getEdge('43134631')
    west_merge = network.getEdge('257811655')
    exit_index = next(i for i, edge in enumerate(east) if east_split in edge.getOutgoing())
    enter_index = next(i for i, edge in enumerate(west) if west_merge in edge.getIncoming())
    alternative_graph = nx.DiGraph()
    for edge in network.getEdges():
        if edge is east1:
            continue
        for following, connections in edge.getOutgoing().items():
            if following is not east1 and any(conn.getFromLane().allows('passenger') and
                                             conn.getToLane().allows('passenger') for conn in connections):
                alternative_graph.add_edge(edge, following, seconds=following.getLength() / following.getSpeed())
    alternate = nx.shortest_path(alternative_graph, east[0], east[-1], weight='seconds')
    return {'east_main': east, 'east_off': east[:exit_index + 1] + [east_split], 'west_main': west,
            'west_on': [west_merge] + west[enter_index:], 'east_detour': alternate}


def observations(traffic, start, end_s, stations=(23011, 23149)):
    start = pd.Timestamp(start, tz='Europe/Helsinki').tz_convert('UTC')
    final = start + pd.Timedelta(seconds=end_s)
    frame = traffic.loc[traffic.window_start_utc.ge(start) & traffic.window_start_utc.lt(final) &
                        traffic.station_id.isin(stations)].copy()
    if len(frame) != 2 * len(stations) * (end_s // 300) or not frame.quality_status.eq('observed').all():
        raise ValueError(f'Missing traffic at {start}: {frame.quality_status.value_counts().to_dict()}')
    frame['seconds'] = (frame.window_start_utc - start).dt.total_seconds().astype(int)
    return frame


def od_fit(measured):
    count = measured.loc[measured.seconds.ge(900)].groupby(['station_id', 'direction']).flow_count.sum()
    return {'east_through_share': float(min(1, count.loc[23011, 1] / count.loc[23149, 1])),
            'west_added_per_boundary_vehicle': float(max(0, count.loc[23149, 2] / count.loc[23011, 2] - 1))}


def build_demand(observed, od, seed):
    generator = random.Random(seed)
    count = observed.pivot(index='seconds', columns=['station_id', 'direction'], values='flow_count')
    demand = []
    for seconds, row in count.iterrows():
        east, exit_count = split_count(int(row[23149, 1]), od['east_through_share'])
        west = int(row[23011, 2])
        sizes = {'east_main': east, 'east_off': exit_count, 'west_main': west,
                 'west_on': round(west * od['west_added_per_boundary_vehicle'])}
        for route, total in sizes.items():
            for index in range(total):
                depart = seconds + (index + generator.random()) * 300 / total
                demand.append((f'{route}_{seconds}_{index}', round(depart, 3), route,
                               max(.75, min(1.2, generator.gauss(1, .06))), generator.random()))
    return sorted(demand, key=lambda row: (row[1], row[0]))


def demand_xml(demand, routes, factors, weather, detour):
    root = ET.Element('routes')
    ET.SubElement(root, 'vType', id='probe_car', vClass='passenger', sigma='0.4',
                  tau='1.45' if weather else '1.05', accel='2.6', decel='4.5')
    for route, edges in routes.items():
        ET.SubElement(root, 'route', id=route, edges=' '.join(edge.getID() for edge in edges))
    diverted = 0
    for identifier, depart, original, driver, uniform in demand:
        route = original
        if detour and route == 'east_main' and 720 <= depart < 1920 and uniform < .20:
            route = 'east_detour'
            diverted += 1
        direction = 1 if original.startswith('east') else 2
        factor = factors[direction] * driver * (.85 if weather else 1)
        ET.SubElement(root, 'vehicle', id=identifier, route=route, type='probe_car', depart=f'{depart:.3f}',
                      departLane='best', departSpeed='max', speedFactor=f'{factor:.4f}')
    return root, diverted


def additional_xml(matches, closure, lanes, watch_edges):
    root = ET.Element('additional')
    for (station, direction), (edge, detector, _) in matches.items():
        for idx, lane in enumerate(edge.getLanes()):
            shape = LineString(lane.getShape())
            offset = shape.project(detector) * lane.getLength() / shape.length
            ET.SubElement(root, 'inductionLoop', id=f'{station}:{direction}:{idx}', lane=lane.getID(),
                          pos=f'{min(lane.getLength() - .1, max(.1, offset)):.3f}', period='300', file='loops.xml')
    for edge in watch_edges:
        for lane in edge.getLanes():
            ET.SubElement(root, 'laneAreaDetector', id=f'queue:{lane.getID()}', lane=lane.getID(),
                          pos='0', length=f'{lane.getLength():.3f}', period='10', file='queues.xml',
                          friendlyPos='true')
    if closure:
        rerouter = ET.SubElement(root, 'rerouter', id='lane_closure', edges=' '.join(
            sorted({lane.getEdge().getID() for lane in lanes})))
        interval = ET.SubElement(rerouter, 'interval', begin=str(closure[0]), end=str(closure[1]))
        for lane in lanes:
            ET.SubElement(interval, 'closingLaneReroute', id=lane.getID(), allow='authority')
    return root


def run_case(output, matches, routes, demand, factors, seed, end_s, closure=None, lanes=(),
             detour=False, weather=False, fcd=False, reuse=False):
    output.mkdir(parents=True, exist_ok=True)
    focus = routes['east_main'].index(matches[23011, 1][0])
    watch = routes['east_main'][focus - 1:focus + 1]
    routing, diverted = demand_xml(demand, routes, factors, weather, detour)
    instruments = additional_xml(matches, closure, lanes, watch)
    for name, root in [('traffic.rou.xml', routing), ('instruments.add.xml', instruments)]:
        path = output / name
        body = ET.tostring(root, encoding='utf-8')
        if reuse:
            if path.read_bytes() != body:
                raise ValueError(f'Input differs from saved SUMO run: {path}')
        else:
            path.write_bytes(body)
    if reuse:
        with (output / 'summary.xml').open(encoding='utf-8') as saved:
            header = saved.read(4096)
        if f'<seed value="{seed}"/>' not in header or f'<end value="{end_s}"/>' not in header:
            raise ValueError(f'Missing expected run configuration: {output}')
        return read_run(output, demand, diverted, end_s, closure)
    cmd = [binary('sumo'), '--net-file', str(OUT / 'corridor.net.xml'), '--route-files', 'traffic.rou.xml',
           '--additional-files', 'instruments.add.xml', '--seed', str(seed), '--end', str(end_s),
           '--no-step-log', 'true', '--summary-output', 'summary.xml', '--tripinfo-output', 'trips.xml',
           '--tripinfo-output.write-unfinished', 'true', '--statistic-output', 'statistics.xml',
           '--duration-log.statistics', 'true', '--xml-validation', 'never', '--route-steps', '0']
    if fcd:
        cmd += ['--fcd-output', 'fcd.xml.gz', '--fcd-output.attributes', 'id,x,y,angle,speed,z']
    with (output / 'run.log').open('w', encoding='utf-8') as log:
        subprocess.run(cmd, cwd=output, env=environment(), stdout=log, stderr=subprocess.STDOUT, check=True)
    return read_run(output, demand, diverted, end_s, closure)


def read_run(output, demand, diverted, end_s, closure):
    rows = ET.parse(output / 'summary.xml').getroot().findall('step')
    last = rows[-1].attrib
    stat = ET.parse(output / 'statistics.xml').getroot()
    teleports = {key: int(value) for key, value in stat.find('teleports').attrib.items()}
    states = count_states(len(demand), int(last['inserted']), int(last['arrived']),
                          int(last['ended']) - int(last['arrived']))
    if states['running'] != int(last['running']):
        raise ValueError(f'Inconsistent final summary for {output}')
    grouped_loops = defaultdict(list)
    lane_counts = defaultdict(dict)
    for interval in ET.parse(output / 'loops.xml').getroot().findall('interval'):
        station, direction, lane = map(int, interval.get('id').split(':'))
        seconds = int(float(interval.get('begin')))
        entered, contributed = int(interval.get('nVehEntered')), int(interval.get('nVehContrib'))
        grouped_loops[station, direction, seconds].append((entered, contributed, float(interval.get('speed'))))
        lane_counts[f'{station}:{direction}:{lane}'][seconds] = entered
    detectors_result = [{'station_id': station, 'direction': direction, 'seconds': seconds,
                         'sim_count': sum(v[0] for v in observations),
                         'sim_speed_kmh': weighted_speed((v[1], v[2]) for v in observations)}
                        for (station, direction, seconds), observations in sorted(grouped_loops.items())]
    trips = {trip.get('id'): trip.attrib for trip in ET.parse(output / 'trips.xml').getroot().findall('tripinfo')}
    arrivals = {identifier: float(trip['arrival']) for identifier, trip in trips.items()
                if float(trip['arrival']) >= 0 and not trip.get('vaporized')}
    if len(arrivals) != states['arrived']:
        raise ValueError(f'Inconsistent trip accounting for {output}')
    comparison = [row.attrib for row in rows if float(row.get('time')) >= 900]
    queues = ET.parse(output / 'queues.xml').getroot().findall('interval')
    measure = {**states, 'diverted': diverted, 'teleports': teleports,
               'collisions': int(stat.find('safety').get('collisions')),
               'peak_halted_network': max(int(row['halting']) for row in comparison),
               'peak_insertion_waiting': max(int(row['waiting']) for row in comparison),
               'halted_vehicle_seconds_network': sum(int(row['halting']) for row in comparison),
               'peak_queue_single_lane_vehicles': max(int(float(row.get('maxJamLengthInVehicles'))) for row in queues
                                                      if float(row.get('begin')) >= 900),
               'mean_completed_duration_s': mean(float(trips[v]['duration']) for v in arrivals),
               'total_elapsed_with_unfinished_vehicle_hours': sum(max(0, arrivals.get(v, end_s) - start)
                                                                 for v, start, _, _, _ in demand) / 3600,
               'detector_lanes_closed_window_counts': {lane: sum(c for t, c in lane_counts[lane].items()
                                                                  if closure[0] <= t < closure[1])
                                                        for lane in lane_counts} if closure else {},
               'closure_s': closure}
    write_json(output / 'metrics.json', measure)
    return measure, pd.DataFrame(detectors_result)


def paired(frame, simulated):
    columns = ['station_id', 'direction', 'seconds']
    return frame.merge(simulated, on=columns, how='left', validate='one_to_one')


def metrics(joined):
    report = []
    groups = joined.loc[joined.seconds.ge(900)].groupby(['station_id', 'direction'])
    for (station, direction), data in groups:
        speed_error = data.sim_speed_kmh - data.speed_kmh
        flow_error = data.sim_count - data.flow_count
        report.append({'station_id': int(station), 'direction': int(direction), 'bins': len(data),
                       'matched_speed_bins': int(speed_error.notna().sum()),
                       'observed_count': int(data.flow_count.sum()), 'sim_count': int(data.sim_count.sum()),
                       'flow_mae_5min': float(flow_error.abs().mean()),
                       'flow_bias_5min': float(flow_error.mean()),
                       'flow_wape_pct': 100 * float(flow_error.abs().sum() / data.flow_count.sum()),
                       'speed_mae_kmh': float(speed_error.abs().mean()), 'speed_bias_kmh': float(speed_error.mean())})
    return report


def route_distance_between(matches, routes):
    result = {}
    for direction, (name, source, target) in {1: ('east_main', 23149, 23011),
                                              2: ('west_main', 23011, 23149)}.items():
        start, a, _ = matches[source, direction]
        end, b, _ = matches[target, direction]
        shape1, shape2 = LineString(start.getShape()), LineString(end.getShape())
        path = routes[name][routes[name].index(start):routes[name].index(end) + 1]
        regular = (sum(edge.getLength() for edge in path)
                   - shape1.project(a) * start.getLength() / shape1.length
                   - (1 - shape2.project(b) / shape2.length) * end.getLength())
        centerlines = [LineString(edge.getShape(includeJunctions=True)) for edge in path]
        geometry = (sum(line.length for line in centerlines) - centerlines[0].project(a)
                    - (centerlines[-1].length - centerlines[-1].project(b)))
        result[name] = {'sumo_regular_edges_m_excluding_internal_links': regular,
                        'sumo_geometry_along_junction_centers_m': geometry}
    return result


def paired_ranges(paired_runs):
    baselines = {run['seed']: run for run in paired_runs if run['scenario'] == 'baseline'}
    fields = ('planned', 'arrived', 'running', 'unarrived_total', 'uninserted', 'removed', 'diverted',
              'peak_halted_network', 'peak_insertion_waiting', 'peak_queue_single_lane_vehicles',
              'halted_vehicle_seconds_network', 'mean_completed_duration_s', 'total_elapsed_with_unfinished_vehicle_hours')
    results = {}
    for scenario in SCENARIOS:
        cases = [row for row in paired_runs if row['scenario'] == scenario]
        for case in cases:
            if case['demand_identity_sha256'] != baselines[case['seed']]['demand_identity_sha256']:
                raise ValueError(f'Paired demand changed: {scenario} {case["seed"]}')
        values = {field: [row[field] for row in cases] for field in fields}
        values['teleports'] = [row['teleports']['total'] for row in cases]
        values['collisions'] = [row['collisions'] for row in cases]
        values['delta_vehicle_hours_vs_paired_seed_baseline'] = [
            row['total_elapsed_with_unfinished_vehicle_hours'] -
            baselines[row['seed']]['total_elapsed_with_unfinished_vehicle_hours'] for row in cases]
        results[scenario] = {field: [min(numbers), max(numbers)] for field, numbers in values.items()}
    return results


def export_trajectories(fcd, base, period, seed, scenario='SIMULATED_BASELINE'):
    west, south, east, north = SCENE_BOUNDS
    frames = []
    with gzip.open(fcd, 'rb') as stream:
        for _, step in ET.iterparse(stream, events=('end',)):
            if step.tag != 'timestep':
                continue
            seconds = float(step.get('time'))
            if seconds >= 1080:
                break
            if seconds >= 900:
                vehicles = []
                for node in step.findall('vehicle'):
                    x, y = float(node.get('x')), float(node.get('y'))
                    if west <= x <= east and south <= y <= north:
                        vehicles.append({'id': node.get('id'), 'x_m': x, 'y_m': y, 'z_m': float(node.get('z', 0)),
                                         'yaw_deg': signed_yaw(float(node.get('angle'))),
                                         'speed_mps': float(node.get('speed'))})
                frames.append({'time_s': seconds - 900, 'vehicles': vehicles})
            step.clear()
    if len(frames) != 180 or not any(row['vehicles'] for row in frames):
        raise ValueError('Missing trajectory frames')
    event = scenario == 'SIMULATED_LANE_WORK'
    scene = {**base, 'frames': frames, 'scenario': scenario,
             'provenance': {**base['provenance'], 'trajectories': 'SUMO FCD simulation, based on historical TMS demand',
                            'fcd': str(fcd.relative_to(OUT)).replace('\\', '/'), 'seed': seed,
                            'demand_start_local': period, 'sumo_first_frame_s': 900,
                            'clock_timezone': 'Europe/Helsinki',
                            'intervention': 'Simulated eastbound inner lane closure, simulation seconds 900–1800.'
                            if event else 'None'}}
    path = OUT / ('scene_event.json' if event else 'scene.json')
    with path.with_suffix('.tmp').open('w', encoding='utf-8') as output:
        json.dump(scene, output, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    path.with_suffix('.tmp').replace(path)
    return {'frames': len(frames), 'max_vehicles': max(len(row['vehicles']) for row in frames),
            'min_vehicles': min(len(row['vehicles']) for row in frames), 'roads': len(base['roads']),
            'scene_sha256': sha(path), 'fcd_sha256': sha(fcd)}


def calibrate(traffic, matches, routes):
    train_frames = {period: observations(traffic, period, 2700) for period in TRAIN}
    od = od_fit(pd.concat(train_frames.values()))
    # 현재 측정한 하류 유량은 수요 입력으로 쓰지 않습니다.
    grid = [.88, .95, 1.02, 1.09]
    comparison = []
    for factor in grid:
        reports = []
        for period, observed in train_frames.items():
            seed = SEEDS[0]
            folder = OUT / 'calibration' / f'{period[:10]}_factor_{factor:.2f}'
            _, loops = run_case(folder, matches, routes, build_demand(observed, od, seed),
                                {1: factor, 2: factor}, seed, 2700)
            reports.extend(metrics(paired(observed, loops)))
        comparison.append({'factors': factor, 'speed_mae_by_direction': {
            direction: mean(row['speed_mae_kmh'] for row in reports if row['direction'] == direction)
            for direction in (1, 2)}, 'metric_rows': reports})
    factors = {direction: min(comparison, key=lambda row: row['speed_mae_by_direction'][direction])['factors']
               for direction in (1, 2)}
    write_json(OUT / 'calibration.json', {'training_periods_local': TRAIN, 'warmup_s': 900, 'end_s': 2700,
                                        'od': od, 'selected_speed_factors': factors, 'grid': comparison})
    return od, factors


def historical(traffic, matches, routes, od, factors, runner):
    frame = observations(traffic, EVENT_START, EVENT_END_S)
    demand = build_demand(frame, od, SEEDS[0])
    local_lane = matches[23011, 1][0].getLanes()[-1]
    # 공지 구간은 모의망보다 깁니다. 실제 폐쇄 차로와 작업 이동 시간은 제공되지 않습니다.
    east = routes['east_main']
    full_lanes = [edge.getLanes()[-1] for edge in east[:east.index(local_lane.getEdge()) + 1]
                  if edge.getLaneNumber() >= 2]
    cases = {'posted_baseline': (None, ()), 'posted_local_inner_lane': ((900, EVENT_END_S), (local_lane,)),
             'posted_model_extent_inner_lane': ((900, EVENT_END_S), full_lanes)}
    results = {}
    for name, (closure, lanes) in cases.items():
        case, loops = runner(OUT / 'historical' / name, matches, routes, demand, factors, SEEDS[0],
                             EVENT_END_S, closure=closure, lanes=lanes)
        joined = paired(frame, loops)
        joined.to_csv(OUT / 'historical' / name / 'observed_simulated.csv', index=False)
        results[name] = {'counts': case, 'detector_comparison': metrics(joined),
                         'eastbound_speed_kmh': float(joined.loc[joined.station_id.eq(23011) &
                                                  joined.direction.eq(1) & joined.seconds.ge(900)].sim_speed_kmh.mean())}

    controls = {}
    dates = [EVENT_START, '2026-09-06 20:45', '2026-09-13 20:45', '2026-09-27 20:45', '2026-10-04 20:45']
    for date in dates:
        measured = observations(traffic, date, EVENT_END_S, stations=(23011,))
        focus = measured.loc[measured.station_id.eq(23011) & measured.seconds.ge(900)]
        controls[date] = {direction: {'mean_5min_speed_kmh': float(group.speed_kmh.mean()),
                                     'volume': int(group.flow_count.sum())}
                          for direction, group in focus.groupby('direction')}
    east_speed = controls[EVENT_START][1]['mean_5min_speed_kmh']
    east_controls = [controls[date][1]['mean_5min_speed_kmh'] for date in dates[1:]]
    observed_vs_control = east_speed - mean(east_controls)
    modeled_baseline = results['posted_baseline']['eastbound_speed_kmh']
    return {'announcement_id': 'GUID50471028', 'announced_lane_count_lost': 1,
            'release_utc': '2026-09-20T17:59:27.642Z', 'posted_interval_utc': ['2026-09-20T18:00Z', '2026-09-21T02:00Z'],
            'direction': 'eastbound', 'posted_road_address': '101 section 5 m0 through section 8 m4252',

            'announcement_source': 'https://tie.digitraffic.fi/api/traffic-message/v2/messages/GUID50471028/history',
            'observed_eastbound_event_minus_control_mean_kmh': observed_vs_control,
            'simulated_eastbound_closure_minus_baseline_kmh': {
                key: value['eastbound_speed_kmh'] - modeled_baseline for key, value in results.items()
                if key != 'posted_baseline'},
            'observed_same_weekday_controls': controls, 'scenarios': results,
            'inference_limit': 'Posted schedule, no actual control log or identified closed lane. Both simulations use the same boundary counts measured during the work, which can already contain upstream work effects. This is a retrospective replay. Neighbor Sundays are descriptive; differing demand/weather may affect observations.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--network-only', action='store_true')
    parser.add_argument('--rebuild-network', action='store_true')
    parser.add_argument('--scene-first', action='store_true')
    parser.add_argument('--event-scene-only', action='store_true')
    parser.add_argument('--reuse-calibration', action='store_true')
    parser.add_argument('--reuse-runs', action='store_true')
    args = parser.parse_args()
    if args.rebuild_network or not (OUT / 'corridor.net.xml').exists():
        build_network()
    network = sumolib.net.readNet(str(OUT / 'corridor.net.xml'), withInternal=False)
    ring = ring_graph(network)
    matches = detectors(network, ring)
    base = scene_base(network, matches)
    write_json(OUT / 'roads_scene.json', base)
    if args.network_only:
        print(f"{len(base['roads'])} roads and {len(base['anchors'])} directional anchors")
        return
    routes = route_sets(network, ring, matches)
    crosscheck = official_attributes(matches)
    traffic = pd.read_parquet(DATA / 'traffic/traffic_5min.parquet', filters=[('station_id', 'in', [23011, 23149])])
    if args.reuse_calibration:
        calibrated = json.loads((OUT / 'calibration.json').read_text(encoding='utf-8'))
        od = calibrated['od']
        factors = {int(key): value for key, value in calibrated['selected_speed_factors'].items()}
    else:
        od, factors = calibrate(traffic, matches, routes)
    runner = partial(run_case, reuse=args.reuse_runs)
    peak_frame = observations(traffic, HOLDOUT[0], 2700)
    focus = matches[23011, 1][0].getLanes()[-1]
    if args.event_scene_only:
        event_dir = OUT / 'event_scene'
        case, _ = runner(event_dir, matches, routes, build_demand(peak_frame, od, SEEDS[0]),
                         factors, SEEDS[0], 2700, closure=SCENARIOS['lane_work'], lanes=(focus,), fcd=True)
        scene = export_trajectories(event_dir / 'fcd.xml.gz', base, HOLDOUT[0], SEEDS[0], 'SIMULATED_LANE_WORK')
        write_json(event_dir / 'scene_evidence.json', {**scene, 'simulation': case})
        print(f'Event scene ready: {scene}', flush=True)
        return
    scene_dir = OUT / 'paired' / 'baseline_101'
    scene_run = runner(scene_dir, matches, routes, build_demand(peak_frame, od, SEEDS[0]),
                       factors, SEEDS[0], 2700, fcd=True)
    scene = export_trajectories(scene_dir / 'fcd.xml.gz', base, HOLDOUT[0], SEEDS[0])
    print(f'Scene ready: {scene}', flush=True)
    if args.scene_first:
        return
    training_reference = pd.concat(observations(traffic, period, 2700) for period in TRAIN).groupby(
        ['station_id', 'direction', 'seconds'], as_index=False).agg(sim_count=('flow_count', 'mean'),
                                                                 sim_speed_kmh=('speed_kmh', 'mean'))
    holdout = []
    holdout_bins, reference_bins = [], []
    for period in HOLDOUT:
        frame = observations(traffic, period, 2700)
        folder = OUT / 'holdout' / period[:10]
        case, loops = scene_run if period == HOLDOUT[0] else runner(
            folder, matches, routes, build_demand(frame, od, SEEDS[0]), factors, SEEDS[0], 2700)
        joined = paired(frame, loops)
        folder.mkdir(parents=True, exist_ok=True)
        joined.to_csv(folder / 'observed_simulated.csv', index=False)
        reference = paired(frame, training_reference)
        holdout_bins.append(joined)
        reference_bins.append(reference)
        holdout.append({'period_local': period, 'metrics': metrics(joined), 'simulation': case,
                        'training_time_of_day_mean_reference': metrics(reference)})
    paired_runs = []
    for seed in SEEDS:
        demand = build_demand(peak_frame, od, seed)
        for name, closure in SCENARIOS.items():
            folder = OUT / 'paired' / f'{name}_{seed}'
            case, _ = scene_run if name == 'baseline' and seed == SEEDS[0] else runner(
                folder, matches, routes, demand, factors, seed, 2700, closure=closure, lanes=(focus,),
                detour=name.endswith('_detour'), weather=name == 'weather_sensitivity')
            paired_runs.append({'scenario': name, 'seed': seed, 'demand_identity_sha256':
                                hashlib.sha256(json.dumps(demand).encode()).hexdigest(), **case})
    event = historical(traffic, matches, routes, od, factors, runner)
    sources = {name: {'bbox': bbox, 'url': f'https://api.openstreetmap.org/api/0.6/map?bbox={bbox}',
                      'sha256': sha(OUT / f'osm_{name}.xml')} for name, bbox in OSM_TILES.items()}
    route_evidence = {name: {'length_m': sum(e.getLength() for e in route),
                             'edges': [e.getID() for e in route], 'lanes_and_speed_osm_tagged':
                             sum(bool(e.getParam('lanes') and e.getParam('maxspeed') and e.getParam('oneway'))
                                 for e in route)} for name, route in routes.items()}
    evidence = {'kind': 'disposable feasibility spike', 'sumo': '1.29.0', 'network_sha256': sha(OUT / 'corridor.net.xml'),
                'network_directed_edges': len(network.getEdges()),
                'osm_combined_bbox_lonlat': [25.014, 60.205, 25.097, 60.250],
                'unreal_crop_bbox_sumoxy_m': SCENE_BOUNDS,
                'distance_between_detectors': route_distance_between(matches, routes),
                'digiroad_independent_path_m': {'east_main': 4112.325, 'west_main': 4179.723},
                'osm_sources': sources, 'digiroad_source': 'Uusimaa 2/2026', 'crosscheck': crosscheck,
                'routes': route_evidence, 'closure_lane': focus.getID(), 'holdout': holdout,
                'calibration': {'od': od, 'speed_factors': factors}, 'paired_runs': paired_runs,
                'holdout_all_bins': metrics(pd.concat(holdout_bins)),
                'training_time_of_day_mean_reference_all_bins': metrics(pd.concat(reference_bins)),
                'paired_ranges': paired_ranges(paired_runs),
                'traffic_observations_sha256': sha(DATA / 'traffic/traffic_5min.parquet'),
                'cutoff_s': 2700, 'assessment_starts_s': 900, 'paired_period_local': HOLDOUT[0],
                'assumptions': {'vehicle': 'passenger-car proxy for every measured motor vehicle',
                                'detour': '20% of eligible eastbound through traffic rerouted before departure, fixed OD',
                                'weather': 'illustrative -15% desired speed / 1.05 to 1.45s headway, not fitted to weather',
                                'controls': 'incident early/late differ only by lane reopening time',
                                'traffic_sampling': 'Seeded within-bin departure times, aggregate TMS 5-min counts, no live detector forcing',
                                'signal_timing': 'SUMO imported signal positions with generated timing plans',
                                'od_counterexample': 'In the interval mass balance, diverting 0.10 more vehicles per boundary input to intermediate exits and adding 0.10 from intermediate entries gives the same endpoint counts. Ramp volumes, trip destinations, and queue spillback remain unidentified.'},
                'historical_roadwork': event, 'scene': {'path': 'scene.json', **scene}}
    event_scene = OUT / 'event_scene/scene_evidence.json'
    if event_scene.exists():
        evidence['scene_event'] = {'path': 'scene_event.json', **json.loads(event_scene.read_text(encoding='utf-8'))}
    write_json(OUT / 'summary.json', evidence)
    pd.DataFrame(paired_runs).drop(columns=['detector_lanes_closed_window_counts', 'teleports']).assign(
        teleports=[row['teleports']['total'] for row in paired_runs]).to_csv(OUT / 'paired_summary.csv', index=False)
    print(f'Completed {len(paired_runs)} paired runs and {len(holdout)} holdout windows', flush=True)


if __name__ == '__main__':
    main()
