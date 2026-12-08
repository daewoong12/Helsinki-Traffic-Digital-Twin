import unittest
from datetime import datetime, timedelta, timezone

from network_live_server import STATIONS, normalize


class NetworkObservationTests(unittest.TestCase):
    def test_station_age_and_zero_flow_use_measurement_time(self):
        now = datetime(2026, 12, 8, 1, tzinfo=timezone.utc)
        stations = []
        for index, (station_id, _) in enumerate(STATIONS):
            stamp = now - timedelta(seconds=601 if index == 1 else 10)
            sensors = [{"id": number, "stationId": station_id, "unit": unit,
                        "value": value, "measuredTime": stamp.isoformat()}
                       for number, unit, value in [(5116, "kpl/h", 0), (5119, "kpl/h", 200),
                                                    (5122, "km/h", 75), (5125, "km/h", 70)]]
            if index == 2:
                sensors.pop()
                sensors.append(None)
            stations.append({"id": station_id, "sensorValues": sensors})
        raw = {"stations": stations}
        payload = normalize(raw, now, now, source="digitraffic")
        self.assertEqual(len(payload["stations"]), 10)
        self.assertEqual([s["status"] for s in payload["stations"][:4]], ["LIVE", "STALE", "INVALID", "LIVE"])
        first = payload["stations"][0]["directions"][0]
        self.assertEqual(first["quality"], "NO_TRAFFIC")
        self.assertIsNone(first["speed_kmh"])
        recorded = normalize(raw, now, now, source="recorded")
        self.assertEqual(recorded["source"], "recorded")
        self.assertEqual(recorded["stations"][0]["status"], "REPLAY")
        station = stations[2]
        station["sensorValues"][-1] = {"id": 5125, "stationId": station["id"], "unit": "km/h",
                                       "value": 70, "measuredTime": now.isoformat()}
        recovered = normalize(raw, now, now, source="digitraffic")
        self.assertEqual(recovered["stations"][2]["status"], "LIVE")


if __name__ == "__main__":
    unittest.main()
