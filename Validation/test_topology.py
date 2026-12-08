import unittest
import tempfile
from pathlib import Path

import shapefile

from Validation.topology import Link, build_graph, corridor_route, directions, load_links, restriction_sequences, route_between, snap_station


def link(identifier, coordinates, **kwargs):
    return Link(identifier, coordinates, **kwargs)


class TopologyTests(unittest.TestCase):
    def test_tunnel_portal_connects_only_same_carriageway_with_continuous_address(self):
        tunnel = link('tunnel', [(0, 0, 0), (100, 0, 0)], road=101, carriageway=1,
                      address_start=0, address_end=100, direction_code=4, level=-11)
        approach = link('approach', [(100, 0, 0), (110, 0, 0)], road=101, carriageway=1,
                        address_start=100, address_end=110, direction_code=4, level=-1)
        graph = build_graph([tunnel, approach])
        self.assertTrue(graph.has_edge(('tunnel', 1), ('approach', 1)))
        self.assertTrue(graph[('tunnel', 1)][('approach', 1)]['tunnel_portal_transition'])
        approach.address_start = 101
        self.assertFalse(build_graph([tunnel, approach]).has_edge(('tunnel', 1), ('approach', 1)))

    def test_dual_carriageway_station_on_single_carriageway_ramp_requires_review(self):
        ramp = link('ramp', [(0, 0, 0), (100, 0, 0)], road=21101, kind=6, carriageway=0)
        station = {'id': 1, 'road_number': 21101, 'road_section': 1, 'section_distance_m': 50,
                   'carriageway': 'DUAL_CARRIAGEWAY_LEFT_IN_INCREASING_DIRECTION'}
        snaps = snap_station(station, (50, 0), [ramp])
        self.assertEqual(snaps[0]['status'], 'review')
        self.assertIn('carriageway_kind_mismatch', snaps[0]['review_reasons'])

    def test_corridor_route_does_not_choose_shorter_ramp_shortcut(self):
        links = [link('a', [(0, 0, 0), (100, 0, 0)], road=101, direction_code=4),
                 link('main', [(100, 0, 0), (150, 50, 0), (200, 0, 0)], road=101, direction_code=4),
                 link('ramp', [(100, 0, 0), (200, 0, 0)], road=21805, direction_code=4, kind=6),
                 link('b', [(200, 0, 0), (300, 0, 0)], road=101, direction_code=4)]
        graph = build_graph(links)
        start = {'link_id': 'a', 'orientation': 1, 'offset_m': 75}
        finish = {'link_id': 'b', 'orientation': 1, 'offset_m': 20}
        result = corridor_route(graph, start, finish, 101)
        self.assertEqual(result['link_ids'], ['a', 'main', 'b'])
        self.assertEqual(result['status'], 'connected')
        graph.remove_node(('main', 1))
        detour = corridor_route(graph, start, finish, 101)
        self.assertEqual(detour['status'], 'connected_via_other_roads')
        self.assertEqual(detour['same_road_path_status'], 'no_directed_path')

    def test_conflicting_turn_tables_conservatively_keep_both_and_record_conflict(self):
        records = [{'ID': 'conflict', 'LAHD_ID': 'a', 'KOHD_ID': 'b'}]
        via = [{'KAANRAJ_ID': 'conflict', 'LINK_ID': key, 'JARJES_NRO': n}
               for n, key in enumerate(['c', 'd'])]
        pairs, sequences, conflicts = restriction_sequences(records, via)
        self.assertEqual(pairs, {('a', 'b'), ('c', 'd')})
        self.assertEqual(conflicts[0]['restriction_id'], 'conflict')

    def test_stale_turn_reference_versions_still_block_the_same_road_entity(self):
        records = [{'ID': 'via', 'LAHD_ID': 'a:2', 'KOHD_ID': 'c:2'}]
        via = [{'KAANRAJ_ID': 'via', 'LINK_ID': key, 'JARJES_NRO': n}
               for n, key in enumerate(['a:1', 'b:1', 'c:1'])]
        pairs, sequences, conflicts = restriction_sequences(records, via)
        self.assertEqual(sequences, [['a', 'b', 'c']])
        a = link('a:2', [(0, 0, 0), (100, 0, 0)])
        b = link('b:2', [(100, 0, 0), (200, 0, 0)])
        graph = build_graph([a, b], forbidden_pairs={('a', 'b')})
        self.assertFalse(graph.has_edge(('a:2', 1), ('b:2', 1)))

    def test_turn_restriction_with_via_links_is_not_reduced_to_source_target_pair(self):
        records = [{'ID': 'direct', 'LAHD_ID': 'a', 'KOHD_ID': 'b'},
                   {'ID': 'via', 'LAHD_ID': 'a', 'KOHD_ID': 'c'}]
        via = [{'KAANRAJ_ID': 'via', 'LINK_ID': key, 'JARJES_NRO': n}
               for n, key in enumerate(['a', 'b', 'c'])]
        pairs, sequences, conflicts = restriction_sequences(records, via)
        self.assertEqual(pairs, {('a', 'b')})
        self.assertEqual(sequences, [['a', 'b', 'c']])

    def test_shapefile_loader_excludes_closed_and_non_motor_links_and_preserves_xyz(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'DR_LINKKI'
            with path.with_suffix('.shp').open('w+b') as shp, path.with_suffix('.shx').open('w+b') as shx, path.with_suffix('.dbf').open('w+b') as dbf, shapefile.Writer(shp=shp, shx=shx, dbf=dbf, shapeType=shapefile.POLYLINEZ, encoding='utf-8') as writer:
                writer.field('LINK_ID', 'C', size=50)
                for name in ['AJOSUUNTA', 'TIENUMERO', 'TIEOSANRO', 'AJORATA', 'AET', 'LET',
                             'TIEN_KASVU', 'SILTA_ALIK', 'LINKKITYYP', 'LINK_TILA', 'TOIMINN_LK']:
                    writer.field(name, 'N')
                for identifier, kind, status in [('open', 6, 3), ('closed', 6, 4), ('bike', 8, 3)]:
                    writer.linez([[(0, 0, 10), (100, 0, 12)]])
                    writer.record(identifier, 4, 101, 1, 1, 0, 100, 1, 1, kind, status, 2)
            links, counts = load_links(Path(directory))
            self.assertEqual(list(links), ['open'])
            self.assertEqual(links['open'].coordinates[-1], (100, 0, 12))
            self.assertEqual(links['open'].kind, 6)
            self.assertEqual(counts['source_rows'], 3)
            self.assertEqual(counts['excluded_inactive'], 1)
            self.assertEqual(counts['excluded_non_motor'], 1)

    def test_official_direction_codes_and_unknown_rejection(self):
        self.assertEqual(directions(2), (1, -1))
        self.assertEqual(directions(3), (-1,))
        self.assertEqual(directions(4), (1,))
        with self.assertRaises(ValueError):
            directions(99)

    def test_interior_planar_crossing_is_not_a_junction(self):
        a = link('a', [(0, 0, 0), (20, 0, 0)])
        b = link('b', [(10, -10, 0), (10, 10, 0)])
        graph = build_graph([a, b])
        self.assertFalse(graph.has_edge(('a', 1), ('b', 1)))

    def test_different_elevation_endpoints_are_not_joined(self):
        a = link('a', [(0, 0, 0), (10, 0, 0)])
        b = link('b', [(10, 0, 5), (20, 0, 5)])
        graph = build_graph([a, b])
        self.assertFalse(graph.has_edge(('a', 1), ('b', 1)))

    def test_conflicting_bridge_levels_do_not_join_even_with_equal_dem_z(self):
        a = link('a', [(0, 0, 0), (10, 0, 0)], level=-1)
        b = link('b', [(10, 0, 0), (20, 0, 0)], level=1)
        graph = build_graph([a, b])
        self.assertFalse(graph.has_edge(('a', 1), ('b', 1)))

    def test_ground_to_bridge_transition_and_turn_restriction(self):
        a = link('a', [(0, 0, 0), (10, 0, 0)], direction_code=4)
        b = link('b', [(10, 0, 0), (20, 0, 0)], direction_code=4, level=1)
        graph = build_graph([a, b])
        self.assertTrue(graph.has_edge(('a', 1), ('b', 1)))
        blocked = build_graph([a, b], forbidden_pairs={('a', 'b')})
        self.assertFalse(blocked.has_edge(('a', 1), ('b', 1)))
        self.assertNotIn(('a', -1), graph)

    def test_snap_uses_road_and_allowed_travel_direction(self):
        links = [
            link('wrong-road', [(0, 0, 0), (100, 0, 0)], road=3),
            link('increasing', [(0, 2, 0), (100, 2, 0)], road=101, direction_code=4),
            link('decreasing', [(0, 10, 0), (100, 10, 0)], road=101, direction_code=3),
        ]
        station = {'id': 1, 'road_number': 101, 'road_section': 1, 'section_distance_m': 50}
        snaps = snap_station(station, (50, 0), links)
        self.assertEqual(snaps[0]['link_id'], 'increasing')
        self.assertEqual(snaps[0]['orientation'], 1)
        self.assertEqual(snaps[1]['link_id'], 'decreasing')
        self.assertEqual(snaps[1]['orientation'], -1)
        self.assertEqual(snaps[1]['distance_m'], 10.0)

    def test_reverse_road_address_growth_maps_direction_one_to_reverse_geometry(self):
        a = link('a', [(0, 0, 0), (100, 0, 0)], road=101, growth=2)
        station = {'id': 1, 'road_number': 101, 'road_section': 1, 'section_distance_m': 75}
        snaps = snap_station(station, (25, 0), [a])
        self.assertEqual(snaps[0]['orientation'], -1)
        self.assertEqual(snaps[0]['estimated_address_m'], 75.0)

    def test_missing_direction_does_not_snap_to_distant_link(self):
        a = link('a', [(0, 0, 0), (100, 0, 0)], road=101, direction_code=4)
        b = link('b', [(0, 300, 0), (100, 300, 0)], road=101, direction_code=3)
        station = {'id': 1, 'road_number': 101, 'road_section': 1, 'section_distance_m': 50}
        snaps = snap_station(station, (50, 0), [a, b])
        self.assertEqual(snaps[1]['status'], 'no_match_within_100m')

    def test_route_measures_partial_first_and_last_links(self):
        a = link('a', [(0, 0, 0), (100, 0, 0)], direction_code=4)
        b = link('b', [(100, 0, 0), (200, 0, 0)], direction_code=4)
        graph = build_graph([a, b])
        source = {'link_id': 'a', 'orientation': 1, 'offset_m': 75}
        target = {'link_id': 'b', 'orientation': 1, 'offset_m': 20}
        result = route_between(graph, source, target)
        self.assertEqual(result['status'], 'connected')
        self.assertEqual(result['length_m'], 45.0)
        self.assertEqual(result['link_ids'], ['a', 'b'])

    def test_same_link_wrong_order_cannot_shortcut_against_traffic(self):
        a = link('a', [(0, 0, 0), (100, 0, 0)], direction_code=4)
        graph = build_graph([a])
        source = {'link_id': 'a', 'orientation': 1, 'offset_m': 75}
        target = {'link_id': 'a', 'orientation': 1, 'offset_m': 20}
        self.assertEqual(route_between(graph, source, target)['status'], 'no_directed_path')

    def test_restriction_sequence_is_not_reported_as_verified_route(self):
        links = [link(str(i), [(i * 100, 0, 0), ((i + 1) * 100, 0, 0)], direction_code=4) for i in range(3)]
        graph = build_graph(links)
        result = route_between(graph, {'link_id': '0', 'orientation': 1, 'offset_m': 0},
                               {'link_id': '2', 'orientation': 1, 'offset_m': 100},
                               forbidden_sequences=[['0', '1', '2']])
        self.assertEqual(result['status'], 'unresolved_turn_restriction')


if __name__ == '__main__':
    unittest.main()
