import unittest

from sumo_gate import count_states, signed_yaw, split_count, weighted_speed


class SumoGateTest(unittest.TestCase):
    def test_sumo_heading_converts_to_east_based_yaw(self):
        self.assertEqual([signed_yaw(angle) for angle in [0, 90, 180, 270]], [90, 0, -90, -180])

    def test_vehicles_are_accounted_for_even_without_arrival(self):
        self.assertEqual(count_states(20, 17, 10, 2), {
            'planned': 20, 'inserted': 17, 'arrived': 10, 'running': 5,
            'uninserted': 3, 'removed': 2, 'unarrived_total': 10,
        })
        with self.assertRaises(ValueError):
            count_states(20, 17, 16, 2)

    def test_lanes_use_vehicle_weighted_speed_and_meters_per_second(self):
        self.assertAlmostEqual(weighted_speed([(1, 10), (3, 20), (0, -1)]), 63)
        self.assertIsNone(weighted_speed([(0, -1)]))

    def test_demand_split_conserves_odd_count(self):
        self.assertEqual(split_count(7, .6), (4, 3))
        with self.assertRaises(ValueError):
            split_count(7, 1.1)
