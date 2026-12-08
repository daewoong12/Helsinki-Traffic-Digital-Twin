"""Reproducible directed endpoint-graph validation of Helsinki TMS candidates."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import time
import zipfile

import networkx as nx
from pyproj import Transformer
import shapefile
from shapely.geometry import LineString, Point


MAIN_ROADS = (1, 3, 4, 7, 45, 50, 51, 101, 102)
ARCHIVE_URL = 'https://tie.digitraffic.fi/roadnetwork/digiroad/2026_02/Maakuntajako_digiroad_R/UUSIMAA.zip'
CODEBOOK_URL = 'https://tie.digitraffic.fi/roadnetwork/digiroad/2026_02/Julkaisudokumentit/FI_Tietolajien_kuvaus_2_2026.pdf'


def link_identity(identifier):
    return identifier.split(':', 1)[0]


def load_links(raw):
    links = {}
    counts = Counter()
    paths = sorted(raw.rglob('DR_LINKKI.shp'))
    if not paths:
        raise FileNotFoundError(f'No DR_LINKKI.shp files in {raw}')
    for path in paths:
        with shapefile.Reader(str(path), encoding='utf-8') as reader:
            for item in reader.iterShapeRecords():
                row = item.record.as_dict()
                counts['source_rows'] += 1
                if row['LINK_TILA'] != 3:
                    counts['excluded_inactive'] += 1
                    continue
                if row['LINKKITYYP'] not in (1, 2, 3, 4, 5, 6, 7, 11, 22) or row['TOIMINN_LK'] not in (1, 2, 3, 4, 5, 6):
                    counts['excluded_non_motor'] += 1
                    continue
                if len(item.shape.parts) != 1:
                    raise ValueError(f'Multipart road link: {row["LINK_ID"]}')
                coordinates = [(xy[0], xy[1], z) for xy, z in zip(item.shape.points, item.shape.z)]
                link = Link(row['LINK_ID'], coordinates, row['AJOSUUNTA'], row['TIENUMERO'],
                            row['TIEOSANRO'], row['AJORATA'], row['AET'], row['LET'],
                            row['TIEN_KASVU'], row['SILTA_ALIK'], row['LINKKITYYP'])
                if link.id in links:
                    if link != links[link.id]:
                        raise ValueError(f'Conflicting duplicate link: {link.id}')
                    counts['duplicate_rows'] += 1
                else:
                    links[link.id] = link
    counts['retained_links'] = len(links)
    return links, dict(counts)


def restriction_sequences(records, via_records):
    via = defaultdict(list)
    for row in via_records:
        via[row['KAANRAJ_ID']].append((row['JARJES_NRO'], row['LINK_ID']))
    pairs, sequences, conflicts = set(), [], []
    for row in records:
        sequence = [link_identity(value) for _, value in sorted(via[row['ID']])]
        if not sequence:
            sequence = [link_identity(row['LAHD_ID']), link_identity(row['KOHD_ID'])]
        if sequence[0] != link_identity(row['LAHD_ID']) or sequence[-1] != link_identity(row['KOHD_ID']):
            pairs.add((link_identity(row['LAHD_ID']), link_identity(row['KOHD_ID'])))
            conflicts.append({'restriction_id': row['ID'], 'primary_source': row['LAHD_ID'],
                              'primary_target': row['KOHD_ID'], 'via_sequence': sequence})
        if len(sequence) == 2:
            pairs.add(tuple(sequence))
        else:
            sequences.append(sequence)
    return pairs, sequences, conflicts


def directions(code):
    """Digiroad 2026/2, section 4.1.3: sign relative to stored geometry."""
    if code not in (2, 3, 4):
        raise ValueError(f'Unknown AJOSUUNTA: {code}')
    return {2: (1, -1), 3: (-1,), 4: (1,)}[code]


@dataclass(slots=True)
class Link:
    id: str
    coordinates: list
    direction_code: int = 2
    road: int | None = None
    section: int | None = 1
    carriageway: int | None = 0
    address_start: float | None = 0
    address_end: float | None = 100
    growth: int | None = 1
    level: int = 0
    kind: int = 3
    geometry: LineString = field(init=False, repr=False)
    length: float = field(init=False)

    def __post_init__(self):
        if len(self.coordinates) < 2 or any(len(p) != 3 or not all(math.isfinite(v) for v in p) for p in self.coordinates):
            raise ValueError(f'Invalid XYZ geometry: {self.id}')
        directions(self.direction_code)
        self.geometry = LineString(self.coordinates)
        self.length = self.geometry.length
        if self.length <= 0:
            raise ValueError(f'Zero-length geometry: {self.id}')


def build_graph(links, forbidden_pairs=()):
    """Connect only coincident XYZ endpoints; never split at planar crossings."""
    graph = nx.DiGraph()
    starts = defaultdict(list)
    ends = defaultdict(list)
    for link in links:
        for sign in directions(link.direction_code):
            key = (link.id, sign)
            start, end = link.coordinates[0], link.coordinates[-1]
            if sign == -1:
                start, end = end, start
            graph.add_node(key, link=link)
            starts[tuple(start)].append(key)
            ends[tuple(end)].append(key)
    blocked = set(forbidden_pairs)
    rejected_levels = 0
    portal_transitions = []
    for endpoint, arriving in ends.items():
        for source in arriving:
            a = graph.nodes[source]['link']
            for target in starts.get(endpoint, ()):
                b = graph.nodes[target]['link']
                if a.id == b.id or (link_identity(a.id), link_identity(b.id)) in blocked:
                    continue
                # -11 denotes tunnel type, so a portal may meet an underpass segment.
                portal = ((a.level == -11 and b.level in (-1, -2, -3)) or
                          (b.level == -11 and a.level in (-1, -2, -3))) and (
                    a.road is not None and a.road == b.road and a.section is not None and a.section == b.section and
                    a.carriageway is not None and a.carriageway == b.carriageway and a.growth in (1, 2) and b.growth in (1, 2))
                if portal:
                    a_increasing = source[1] == (1 if a.growth == 1 else -1)
                    b_increasing = target[1] == (1 if b.growth == 1 else -1)
                    exit_address = a.address_end if a_increasing else a.address_start
                    entry_address = b.address_start if b_increasing else b.address_end
                    portal = exit_address is not None and exit_address == entry_address
                if a.level and b.level and a.level != b.level:
                    if not portal:
                        rejected_levels += 1
                        continue
                graph.add_edge(source, target, weight=b.length, tunnel_portal_transition=bool(portal))
                if portal:
                    portal_transitions.append({'from_link': a.id, 'to_link': b.id, 'road': a.road,
                                               'section': a.section, 'carriageway': a.carriageway,
                                               'address_m': exit_address, 'xyz': list(endpoint),
                                               'from_level': a.level, 'to_level': b.level})
    graph.graph['level_conflict_transitions_rejected'] = rejected_levels
    graph.graph['accepted_portal_transitions'] = portal_transitions
    return graph


def snap_station(station, xy, links):
    """One road-aware match for each TMS road-address travel direction."""
    point = Point(xy)
    result = []
    for direction in (1, 2):
        candidates = []
        nearest_compatible_distance = None
        for link in links:
            if link.road != station['road_number'] or link.growth not in (1, 2):
                continue
            sign = 1 if link.growth == direction else -1
            if sign not in directions(link.direction_code):
                continue
            distance = link.geometry.distance(point)
            nearest_compatible_distance = distance if nearest_compatible_distance is None else min(nearest_compatible_distance, distance)
            if distance > 100:
                continue
            offset = link.geometry.project(point)
            address = None
            if link.address_start is not None and link.address_end is not None:
                fraction = offset / link.length
                if link.growth == 2:
                    fraction = 1 - fraction
                address = link.address_start + fraction * (link.address_end - link.address_start)
            candidates.append((link.section != station['road_section'], distance, link.id, link, sign, offset, address))
        if not candidates:
            result.append({'station_id': station['id'], 'direction': direction, 'status': 'no_match_within_100m',
                           'distance_m': None, 'nearest_compatible_link_distance_m': None if nearest_compatible_distance is None else round(nearest_compatible_distance, 3)})
            continue
        candidates.sort(key=lambda row: row[:3])
        section_mismatch, distance, _, link, sign, offset, address = candidates[0]
        residual = None if section_mismatch or address is None else abs(address - station['section_distance_m'])
        review_reasons = []
        if section_mismatch:
            review_reasons.append('road_section_mismatch')
        if distance > 50:
            review_reasons.append('coordinate_offset_over_50m')
        if residual is None or residual > 100:
            review_reasons.append('road_address_unconfirmed')
        station_carriageway = station.get('carriageway', '')
        if (station_carriageway.startswith('DUAL_') and link.carriageway == 0 or
                station_carriageway == 'ONE_CARRIAGEWAY' and link.carriageway in (1, 2)):
            review_reasons.append('carriageway_kind_mismatch')
        result.append({
            'station_id': station['id'], 'direction': direction,
            'status': 'review' if review_reasons else 'matched',
            'review_reasons': review_reasons, 'link_id': link.id, 'orientation': sign,
            'distance_m': round(distance, 3), 'offset_m': offset,
            'link_length_m': link.length, 'road': link.road, 'section': link.section,
            'carriageway': link.carriageway, 'ajosuunta': link.direction_code,
            'tien_kasvu': link.growth, 'level': link.level,
            'estimated_address_m': None if address is None else round(address, 3),
            'address_residual_m': None if residual is None else round(residual, 3),
            'nearby_directional_candidates': len(candidates),
            'second_candidate_distance_m': None if len(candidates) == 1 else round(candidates[1][1], 3),
            'snap_xyz': list(link.geometry.interpolate(offset).coords[0]),
        })
    return result


def route_between(graph, source, target, forbidden_sequences=()):
    if 'link_id' not in source or 'link_id' not in target:
        return {'status': 'unmatched_station', 'length_m': None, 'link_ids': []}
    start = (source['link_id'], source['orientation'])
    finish = (target['link_id'], target['orientation'])
    if start not in graph or finish not in graph:
        return {'status': 'unmatched_station', 'length_m': None, 'link_ids': []}
    a, b = graph.nodes[start]['link'], graph.nodes[finish]['link']
    start_position = source['offset_m'] if start[1] == 1 else a.length - source['offset_m']
    end_position = target['offset_m'] if finish[1] == 1 else b.length - target['offset_m']
    try:
        if start == finish and end_position >= start_position:
            path = [start]
            distance = end_position - start_position
        elif start == finish:
            cycles = []
            for successor in graph.successors(start):
                try:
                    weight, rest = nx.bidirectional_dijkstra(graph, successor, finish, weight='weight')
                    cycles.append((graph[start][successor]['weight'] + weight, [start] + rest))
                except nx.NetworkXNoPath:
                    pass
            if not cycles:
                raise nx.NetworkXNoPath
            weight, path = min(cycles, key=lambda row: row[0])
            distance = weight - start_position + end_position
        else:
            weight, path = nx.bidirectional_dijkstra(graph, start, finish, weight='weight')
            distance = a.length - start_position + weight - b.length + end_position
    except nx.NetworkXNoPath:
        return {'status': 'no_directed_path', 'length_m': None, 'link_ids': []}
    ids = [key[0] for key in path]
    status = 'connected'
    violations = []
    identities = [link_identity(value) for value in ids]
    for sequence in forbidden_sequences:
        for i in range(len(ids) - len(sequence) + 1):
            if identities[i:i + len(sequence)] == [link_identity(value) for value in sequence]:
                violations.append(list(sequence))
                status = 'unresolved_turn_restriction'
                break
    return {
        'status': status, 'length_m': round(distance, 3), 'link_ids': ids,
        'orientations': [key[1] for key in path],
        'ramp_link_count': sum(graph.nodes[key]['link'].kind == 6 for key in path),
        'tunnel_portal_transition_count': sum(graph[u][v].get('tunnel_portal_transition', False) for u, v in zip(path, path[1:])),
        'roads_used': sorted({graph.nodes[key]['link'].road for key in path if graph.nodes[key]['link'].road is not None}),
        'turn_restriction_sequences_hit': violations,
    }


def corridor_route(graph, source, target, road, forbidden_sequences=()):
    corridor = nx.subgraph_view(graph, filter_node=lambda key: graph.nodes[key]['link'].road == road)
    route = route_between(corridor, source, target, forbidden_sequences)
    same_road_status = route['status']
    if same_road_status not in ('connected', 'unmatched_station'):
        route = route_between(graph, source, target, forbidden_sequences)
        if route['status'] == 'connected':
            route['status'] = 'connected_via_other_roads'
    route['same_road_path_status'] = same_road_status
    return route


def run(inventory, raw, output):
    started = time.monotonic()
    output.mkdir(parents=True, exist_ok=True)
    archive = raw / 'UUSIMAA.zip'
    if archive.exists():
        with zipfile.ZipFile(archive) as bundle:
            allowed = {'DR_LINKKI.shp', 'DR_LINKKI.shx', 'DR_LINKKI.dbf', 'DR_LINKKI.prj', 'DR_LINKKI.cpg',
                       'DR_KAANTYMISRAJOITUS.dbf', 'DR_KAANTRAJ_LINKKI.dbf'}
            for info in bundle.infolist():
                parts = Path(info.filename).parts
                if len(parts) != 2 or parts[0] not in ('UUSIMAA_1', 'UUSIMAA_2', 'ITA-UUSIMAA') or parts[1] not in allowed:
                    continue
                target = raw.joinpath(*parts)
                if not target.exists() or target.stat().st_size != info.file_size:
                    bundle.extract(info, raw)
    stations = [row for row in json.loads(inventory.read_text(encoding='utf-8'))['rows'] if row['verified_candidate']]
    links, source_counts = load_links(raw)
    print(f'Loaded {len(links)} motor links from {source_counts["source_rows"]} rows', flush=True)
    restrictions, via = [], []
    for name, rows in [('DR_KAANTYMISRAJOITUS.dbf', restrictions), ('DR_KAANTRAJ_LINKKI.dbf', via)]:
        for path in sorted(raw.rglob(name)):
            with shapefile.Reader(dbf=str(path), encoding='utf-8') as reader:
                rows.extend(row.as_dict() for row in reader.iterRecords())
    forbidden_pairs, forbidden_sequences, restriction_conflicts = restriction_sequences(restrictions, via)
    current_identities = {link_identity(value) for value in links}
    referenced_ids = [row['LINK_ID'] for row in via] + [row[field] for row in restrictions for field in ('LAHD_ID', 'KOHD_ID')]
    graph = build_graph(links.values(), forbidden_pairs)
    print(f'Graph: {len(graph)} directed link states, {graph.number_of_edges()} transitions', flush=True)
    by_road = defaultdict(list)
    for link in links.values():
        by_road[link.road].append(link)
    project = Transformer.from_crs(4326, 3067, always_xy=True)
    snaps = []
    for station in stations:
        rows = snap_station(station, project.transform(station['lon'], station['lat']), by_road[station['road_number']])
        for row in rows:
            row.update(name=station['name'], station_road=station['road_number'],
                       station_section=station['road_section'], station_address_m=station['section_distance_m'],
                       station_carriageway=station['carriageway'],
                       station_lon=station['lon'], station_lat=station['lat'],
                       direction_name=station[f'direction{row["direction"]}'])
        snaps.extend(rows)
    weak = sorted(nx.weakly_connected_components(graph), key=len, reverse=True)
    strong = sorted(nx.strongly_connected_components(graph), key=len, reverse=True)
    weak_lookup = {key: number for number, component in enumerate(weak) for key in component}
    strong_lookup = {key: number for number, component in enumerate(strong) for key in component}
    for snap in snaps:
        if 'link_id' in snap:
            key = snap['link_id'], snap['orientation']
            snap['weak_component'] = weak_lookup[key]
            snap['strong_component'] = strong_lookup[key]
    print('Snaps:', dict(Counter(row['status'] for row in snaps)), flush=True)
    lookup = {(row['station_id'], row['direction']): row for row in snaps}
    station_groups = defaultdict(list)
    for station in stations:
        station_groups[station['road_number']].append(station)
    consecutive = []
    for road, group in sorted(station_groups.items()):
        ordered = sorted(group, key=lambda row: (row['road_section'], row['section_distance_m'], row['id']))
        for lower, higher in zip(ordered, ordered[1:]):
            for direction, source, target in [(1, lower, higher), (2, higher, lower)]:
                start, finish = lookup[(source['id'], direction)], lookup[(target['id'], direction)]
                route = corridor_route(graph, start, finish, road, forbidden_sequences)
                route['snap_review'] = start['status'] != 'matched' or finish['status'] != 'matched'
                if route['status'] == 'connected' and route['snap_review']:
                    route['status'] = 'connected_snap_review'
                route.update(road=road, direction=direction, source_station_id=source['id'], target_station_id=target['id'])
                consecutive.append(route)
    # Representative transfers supplement the complete station-state component check.
    representatives = {road: sorted(group, key=lambda row: (row['road_section'], row['section_distance_m']))[len(group) // 2]
                       for road, group in station_groups.items()}
    transfers = []
    for source_road, source in sorted(representatives.items()):
        for target_road, target in sorted(representatives.items()):
            if source_road == target_road or (source_road not in MAIN_ROADS or target_road not in MAIN_ROADS) and 101 not in (source_road, target_road):
                continue
            start, finish = lookup[(source['id'], 1)], lookup[(target['id'], 1)]
            route = route_between(graph, start, finish, forbidden_sequences)
            if route['status'] == 'connected' and (start['status'] != 'matched' or finish['status'] != 'matched'):
                route['status'] = 'connected_snap_review'
            route.update(source_road=source_road, target_road=target_road, source_station_id=source['id'], target_station_id=target['id'], direction=1)
            transfers.append(route)
    ring_neighbors = [dict(station_id=row['target_station_id'], neighbor_id=row['source_station_id'],
                           direction=row['direction'], route_length_m=row['length_m'], status=row['status'],
                           same_road_path_status=row['same_road_path_status'],
                           source_station_id=row['source_station_id'], target_station_id=row['target_station_id'])
                      for row in consecutive if row['road'] == 101]
    assert len(snaps) == 2 * len(stations)
    assert len({station['id'] for station in stations}) == len(stations)
    assert len(consecutive) == 2 * sum(len(group) - 1 for group in station_groups.values())
    assert all(row['length_m'] is None or row['length_m'] >= 0 for row in consecutive + transfers)
    assert all('link_id' not in row or row['road'] == row['station_road'] for row in snaps)
    archive_hash = None
    if archive.exists():
        with archive.open('rb') as stream:
            archive_hash = hashlib.file_digest(stream, 'sha256').hexdigest()
    with inventory.open('rb') as stream:
        inventory_hash = hashlib.file_digest(stream, 'sha256').hexdigest()
    summary = {
        'created_utc': datetime.now(timezone.utc).isoformat(),
        'station_count': len(stations), 'main_road_station_count': sum(s['road_number'] in MAIN_ROADS for s in stations),
        'source_counts': source_counts, 'source_road_counts': dict(Counter(s['road_number'] for s in stations)),
        'directed_link_states': len(graph), 'directed_transitions': graph.number_of_edges(),
        'weak_component_count': len(weak), 'strong_component_count': len(strong),
        'largest_weak_component_states': len(weak[0]), 'largest_strong_component_states': len(strong[0]),
        'station_direction_states_in_largest_weak_component': sum(row.get('weak_component') == 0 for row in snaps),
        'station_direction_states_in_largest_strong_component': sum(row.get('strong_component') == 0 for row in snaps),
        'snap_status_counts': dict(Counter(row['status'] for row in snaps)),
        'stations_with_both_directions_matched': sum(all(lookup[(station['id'], direction)]['status'] == 'matched' for direction in (1, 2)) for station in stations),
        'consecutive_route_status_counts': dict(Counter(row['status'] for row in consecutive)),
        'main_consecutive_route_status_counts': dict(Counter(row['status'] for row in consecutive if row['road'] in MAIN_ROADS)),
        'ring1_route_status_counts': dict(Counter(row['status'] for row in consecutive if row['road'] == 101)),
        'representative_transfer_status_counts': dict(Counter(row['status'] for row in transfers)),
        'representative_transfers_using_ramps': sum(row.get('ramp_link_count', 0) > 0 for row in transfers),
        'snap_max_distance_m': max(row.get('distance_m') or 0 for row in snaps),
        'level_conflict_transitions_rejected': graph.graph['level_conflict_transitions_rejected'],
        'accepted_tunnel_portal_transitions': len(graph.graph['accepted_portal_transitions']),
        'turn_restriction_records': len(restrictions), 'blocked_turn_pairs': len(forbidden_pairs),
        'audited_multilink_restrictions': len(forbidden_sequences),
        'turn_reference_version_mismatches_resolved_by_uuid': sum(value not in links and link_identity(value) in current_identities for value in referenced_ids),
        'turn_references_absent_from_retained_graph': sum(link_identity(value) not in current_identities for value in referenced_ids),
        'conflicting_turn_table_records': len(restriction_conflicts),
        'archive_url': ARCHIVE_URL, 'codebook_url': CODEBOOK_URL,
        'archive_sha256': archive_hash,
        'inventory_sha256': inventory_hash,
        'method': {
            'crs': 'EPSG:3067', 'scope': 'All retained Uusimaa motor-road links, without corridor-road-number clipping',
            'nodes': 'Reconstructed from exactly equal stored XYZ endpoints; no official node IDs in DR_LINKKI',
            'grade_separation': 'Interior crossings never join; conflicting nonzero SILTA_ALIK endpoint levels are rejected except audited same-road tunnel portals; ground-to-bridge endpoints may join',
            'tunnel_portals': 'Exact XYZ endpoints with -11 tunnel and -1/-2/-3 underpass codes may join only for equal road, section, carriageway and continuous directed road address',
            'direction': 'AJOSUUNTA 2=both, 3=reverse, 4=forward; TIEN_KASVU 1=forward, 2=reverse; TMS direction 1=increasing road address',
            'snap': 'Same road number and allowed travel direction within 100m; same section preferred; review if >50m, address discrepancy >100m, or single/dual carriageway kind conflicts',
            'consecutive_routes': 'Prefer a directed path entirely on the station road number; other-road fallback is separately marked connected_via_other_roads',
            'turns': 'All published two-link restrictions conservatively blocked even when conditional; multi-link restrictions audited against returned paths',
            'restriction_versions': 'Restrictions match stable UUIDs ignoring version suffixes; stale published version references are counted',
            'restriction_conflicts': 'Both primary and via-table restrictions are retained conservatively when endpoint UUIDs disagree',
            'components': 'SCC/WCC are for the direction-and-two-link-restriction graph; multi-link restrictions are audited only on the requested paths',
        },
        'limitations': [
            'The release geometry is from 2026-08-31, not a live 2026-12 road closure model.',
            'Endpoint reconstruction is stricter than proximity snapping and can expose source-coordinate discontinuities; it does not prove official node identities.',
            'DEM-derived elevation is not a surveyed bridge deck height; SILTA_ALIK and endpoint topology provide additional separation.',
            'Vehicle/access, barrier, time-specific restrictions and live closures are not exhaustively modeled; connected means topology evidence, not a navigation guarantee.',
            'Some published turn-table references are stale; matching the same UUID across versions is conservative and does not establish current legal turn validity.',
            'Multi-link restricted shortest paths are marked unresolved rather than finding a different legal path.',
            'Component membership is not an exhaustive legal-route test for every station pair.',
            'Road number/address snap review flags require reconciliation before using those routes for modeling.',
        ],
        'elapsed_seconds': round(time.monotonic() - started, 2),
    }
    for name, value in [('summary.json', summary), ('station_snaps.json', snaps), ('consecutive_routes.json', consecutive),
                        ('representative_transfers.json', transfers), ('ring1_neighbors.json', ring_neighbors),
                        ('turn_table_conflicts.json', restriction_conflicts),
                        ('accepted_portal_transitions.json', graph.graph['accepted_portal_transitions'])]:
        (output / name).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    with (output / 'ring1_neighbors.csv').open('w', newline='', encoding='utf-8') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(ring_neighbors[0]))
        writer.writeheader()
        writer.writerows(ring_neighbors)
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inventory', type=Path, default=Path('Data/feasibility_helsinki_20261208/traffic/station_inventory.json'))
    parser.add_argument('--raw', type=Path, default=Path('Data/validation_20261208/topology/raw'))
    parser.add_argument('--output', type=Path, default=Path('Data/validation_20261208/topology'))
    args = parser.parse_args()
    run(args.inventory, args.raw, args.output)
