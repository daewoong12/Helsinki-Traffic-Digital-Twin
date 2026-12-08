import unittest

import pandas as pd

from factor_gate import address_matches, attribute_at, inbound_ramps, version_intervals, working_at
from topology import Link


def instant(hour):
    return pd.Timestamp(f'2026-11-02T{hour}:00Z')


def version(number, hour, update):
    return {'version': number, 'releaseTime': instant('18:00').isoformat(),
            'versionTime': instant(hour).isoformat(), 'dataUpdatedTime': instant(update).isoformat()}


def address(section, distance):
    return {'roadAddress': {'road': 101, 'roadSection': section, 'distance': distance}}


class FactorGateTest(unittest.TestCase):
    def test_latest_history_does_not_leak_and_gaps_are_unknown(self):
        newer, older, middle = version(5, '20:15', '20:20'), version(1, '18:00', '18:05'), version(2, '19:00', '19:01')
        rows = list(version_intervals([newer, older, middle], instant('21:00')))
        self.assertEqual([(v['version'], start, end, gap) for v, start, end, gap in rows], [
            (1, instant('18:05'), instant('19:01'), False),
            (2, instant('19:01'), instant('20:20'), True),
            (5, instant('20:20'), instant('21:00'), False),
        ])

    def test_cross_section_address_respects_direction_and_extent(self):
        loc = {'primaryPoint': address(5, 1000), 'secondaryPoint': address(8, 4252), 'direction': 'pos'}
        snap = {'station_road': 101, 'station_section': 8, 'station_address_m': 3430, 'direction': 1}
        self.assertTrue(address_matches(loc, snap))
        self.assertFalse(address_matches(loc, snap | {'direction': 2}))
        self.assertIsNone(address_matches(loc | {'direction': 'unknown'}, snap))
        self.assertIsNone(address_matches(loc | {'directionDescription': 'länteen'}, snap))
        self.assertFalse(address_matches(loc, snap | {'station_address_m': 4400}))

    def test_overnight_working_hours_are_helsinki_local(self):
        hours = [{'weekday': 'Monday', 'startTime': '22:00', 'endTime': '06:00'}]
        stamps = pd.DatetimeIndex([instant('19:55'), instant('20:00'), instant('23:00'),
                                   pd.Timestamp('2026-11-03T04:00:00Z')])
        self.assertEqual(working_at(stamps, hours).tolist(), [False, True, True, False])

    def test_static_attributes_use_offsets_direction_and_exact_version(self):
        records = [{'LINK_ID': 'a:1', 'ALKU_M': 0, 'LOPPU_M': 100, 'VAIK_SUUNT': 1, 'ARVO': 50},
                   {'LINK_ID': 'a:2', 'ALKU_M': 0, 'LOPPU_M': 50, 'VAIK_SUUNT': 2, 'ARVO': 80},
                   {'LINK_ID': 'a:2', 'ALKU_M': 0, 'LOPPU_M': 50, 'VAIK_SUUNT': 3, 'ARVO': 60}]
        self.assertEqual(attribute_at(records, 'a:2', 40, 1)[:2], (80, 'matched'))
        self.assertEqual(attribute_at(records, 'a:2', 40, -1)[:2], (60, 'matched'))
        self.assertEqual(attribute_at(records, 'a:2', 80, 1)[:2], (None, 'missing'))

    def test_merge_is_a_type_six_inbound_ramp_at_a_reachable_endpoint(self):
        entry = (0, 0, 0)
        station_link = Link('station', [entry, (600, 0, 0)], road=101)
        upstream = Link('upstream', [(-500, 0, 0), entry], road=101)
        actual_ramp = Link('ramp', [(0, 50, 0), entry], kind=6)
        ordinary_link = Link('non_ramp', [(0, -50, 0), entry], kind=5)
        snap = {'link_id': 'station', 'orientation': 1, 'offset_m': 50, 'direction': 1}
        arrivals = {entry: [(upstream, 1), (actual_ramp, 1), (ordinary_link, 1)]}
        matches, status = inbound_ramps(snap, {'station': station_link}, arrivals, set())
        self.assertEqual([r['ramp_link_id'] for r in matches], ['ramp'])
        self.assertEqual(status, 'checked_500m')
