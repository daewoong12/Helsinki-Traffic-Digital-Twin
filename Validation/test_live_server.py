import copy
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import requests

from Validation import live_server


NOW = datetime(2026, 12, 8, 0, 40, tzinfo=timezone.utc)


def observation():
    return {
        "id": 23011,
        "dataUpdatedTime": "2026-12-08T00:40:00Z",
        "sensorValues": [
            {"id": 5116, "stationId": 23011, "value": 120, "unit": "kpl/h", "measuredTime": "2026-12-08T00:39:00Z"},
            {"id": 5119, "stationId": 23011, "value": 240, "unit": "kpl/h", "measuredTime": "2026-12-08T00:39:00Z"},
            {"id": 5122, "stationId": 23011, "value": 53, "unit": "km/h", "measuredTime": "2026-12-08T00:38:00Z"},
            {"id": 5125, "stationId": 23011, "value": 61, "unit": "km/h", "measuredTime": "2026-12-08T00:39:00Z"},
        ],
    }


class NormalizeTests(unittest.TestCase):
    def normalize(self, raw, source="digitraffic"):
        return live_server.normalize(raw, source=source, retrieved_at=NOW, now=NOW)

    def test_maps_units_and_directions_without_turning_hourly_rate_into_count(self):
        result = self.normalize(observation())
        self.assertEqual(result["status"], "LIVE")
        self.assertEqual(result["directions"][0]["flow_veh_h"], 120)
        self.assertEqual(result["directions"][1]["speed_kmh"], 61)
        self.assertEqual(result["directions"][0]["speed_age_seconds"], 120)

    def test_new_station_timestamp_does_not_hide_old_sensor(self):
        raw = observation()
        raw["sensorValues"][2]["measuredTime"] = "2026-12-08T00:10:00Z"
        self.assertEqual(self.normalize(raw)["status"], "STALE")

    def test_recorded_data_is_never_called_live(self):
        self.assertEqual(self.normalize(observation(), "recorded")["status"], "REPLAY")

    def test_zero_flow_hides_carried_forward_speed(self):
        raw = observation()
        raw["sensorValues"][0]["value"] = 0
        result = self.normalize(raw)
        self.assertIsNone(result["directions"][0]["speed_kmh"])
        self.assertEqual(result["directions"][0]["quality"], "NO_TRAFFIC")

    def test_missing_wrong_unit_or_future_sensor_cannot_be_live(self):
        for mutation in ("missing", "unit", "future", "nonfinite", "negative", "duplicate"):
            with self.subTest(mutation=mutation):
                raw = observation()
                if mutation == "missing":
                    raw["sensorValues"].pop()
                elif mutation == "unit":
                    raw["sensorValues"][0]["unit"] = "km/h"
                elif mutation == "future":
                    raw["sensorValues"][0]["measuredTime"] = "2026-12-08T01:40:00Z"
                elif mutation == "nonfinite":
                    raw["sensorValues"][0]["value"] = float("nan")
                elif mutation == "negative":
                    raw["sensorValues"][0]["value"] = -1
                else:
                    raw["sensorValues"].append(copy.deepcopy(raw["sensorValues"][0]))
                self.assertEqual(self.normalize(raw)["status"], "INVALID")

    def test_rejects_wrong_station(self):
        raw = observation()
        raw["id"] = 1
        with self.assertRaises(ValueError):
            self.normalize(raw)


class ServerTests(unittest.TestCase):
    def test_recorded_http_changes_and_failure_clear_previous_data(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "recorded.json"
            fixture.write_text(json.dumps(observation()), encoding="utf-8")
            process = subprocess.Popen(
                [sys.executable, str(Path(live_server.__file__).resolve()), "--port", "0",
                 "--input", str(fixture), "--evidence", directory],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
            )
            try:
                url = process.stdout.readline().split()[0]
                first = requests.get(url, timeout=5)
                self.assertEqual(first.status_code, 200)
                self.assertTrue(first.json()["status"].startswith("REPLAY"))
                self.assertEqual(first.json()["directions"][0]["flow_veh_h"], 120)
                changed = observation()
                changed["sensorValues"][0]["value"] = 360
                fixture.write_text(json.dumps(changed), encoding="utf-8")
                second = requests.get(url, timeout=5)
                self.assertEqual(second.json()["directions"][0]["flow_veh_h"], 360)
                fixture.write_text("{bad", encoding="utf-8")
                failed = requests.get(url, timeout=5)
                self.assertEqual(failed.status_code, 502)
                self.assertNotIn("directions", failed.json())
                self.assertEqual(requests.get(url.replace("/traffic", "/private"), timeout=5).status_code, 404)
            finally:
                process.terminate()
                process.wait(timeout=5)
                process.stdout.close()


if __name__ == "__main__":
    unittest.main()
