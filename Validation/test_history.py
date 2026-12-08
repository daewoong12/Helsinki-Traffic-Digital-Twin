"""시간 경계와 품질 상태가 모델 입력에서 섞이지 않는지 검사합니다."""
import gzip
import json
from datetime import date
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd
import requests

from Validation import history


STATION = {"id": 23118, "tms_number": 118, "name": "test"}


def row(hour=0, minute=0, speed=60, faulty=0, direction=1, ordinal=244):
    return f"118;26;{ordinal};{hour};{minute};0;123;4.2;1;{direction};1;{speed};{faulty};1;2;0\n"


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def aggregate(self, text, day=date(2026, 9, 1)):
        path = self.root / "raw.csv"
        path.write_text(text, encoding="utf-8")
        return history.aggregate_day(path, STATION, day)

    def test_valid_vehicle_count_deduplicates_and_speed_excludes_outliers(self):
        frame, stats = self.aggregate(row() + row() + row(minute=1, speed=80) + row(minute=2, speed=250) + row(minute=3, faulty=1))
        self.assertEqual(len(frame), 576)
        first = frame[(frame.direction == 1)].iloc[0]
        self.assertEqual(first.flow_count, 3)
        self.assertEqual(first.speed_kmh, 70)
        self.assertEqual(first.valid_speed_count, 2)
        self.assertEqual(first.quality_status, "observed")
        self.assertEqual(first.window_start_utc, pd.Timestamp("2026-08-31T21:00:00Z"))
        self.assertEqual(stats["duplicate_rows"], 1)
        self.assertEqual(stats["faulty_rows"], 1)
        self.assertEqual(stats["speed_high_rows"], 1)
        self.assertEqual(stats["fraction_outside_documented_range_rows"], 5)

    def test_empty_present_file_and_missing_file_have_different_meaning(self):
        present, stats = self.aggregate("")
        missing, _ = history.aggregate_day(None, STATION, date(2026, 9, 1))
        self.assertEqual(len(present), 576)
        self.assertEqual(set(present.quality_status), {"no_records"})
        self.assertEqual(present.flow_count.sum(), 0)
        self.assertEqual(set(missing.quality_status), {"missing_file"})
        self.assertTrue(missing.flow_count.isna().all())

    def test_dst_repeated_hour_is_not_guessed_or_counted_as_empty(self):
        frame, stats = self.aggregate(row(hour=3, ordinal=298) + row(hour=4, ordinal=298), date(2026, 10, 25))
        self.assertEqual(len(frame), 600)
        ambiguous = frame[frame.quality_status == "dst_ambiguous"]
        self.assertEqual(len(ambiguous), 48)
        self.assertTrue(ambiguous.flow_count.isna().all())
        self.assertEqual(stats["dst_ambiguous_rows"], 1)
        self.assertEqual(frame.flow_count.sum(), 1)
        observed = frame[frame.quality_status == "observed"].iloc[0]
        self.assertEqual(observed.window_start_utc, pd.Timestamp("2026-10-25T02:00:00Z"))

    def test_faulty_only_and_no_valid_speed_are_not_zero_speed_observations(self):
        frame, _ = self.aggregate(row(faulty=1) + row(minute=5, speed=250))
        self.assertEqual(len(frame), 576)
        rows = frame[frame.direction == 1]
        self.assertEqual(rows.iloc[0].quality_status, "rejected_records_only")
        self.assertTrue(pd.isna(rows.iloc[0].flow_count))
        self.assertEqual(rows.iloc[1].quality_status, "no_valid_speed")
        self.assertEqual(rows.iloc[1].flow_count, 1)
        self.assertTrue(pd.isna(rows.iloc[1].speed_kmh))

    def test_wrong_station_or_date_cannot_become_observations(self):
        frame, stats = self.aggregate(row().replace("118;", "119;") + row(ordinal=245))
        self.assertEqual(len(frame), 576)
        self.assertEqual(stats["identifier_mismatch_rows"], 2)
        self.assertTrue(frame.flow_count.isna().all())
        self.assertEqual(set(frame.quality_status), {"invalid_file"})

    def test_completed_prior_probe_is_reused_without_network(self):
        prior = self.root / "prior"
        prior.mkdir()
        original = row().encode()
        (prior / "raw_23118_2026-09-01.csv").write_bytes(original)
        result = history.download_day(STATION, date(2026, 9, 1), self.root / "out", prior)
        self.assertIsNotNone(result)
        self.assertEqual(result["status"], "reused")
        with gzip.open(self.root / "out" / result["raw_file"], "rb") as source:
            self.assertEqual(source.read(), original)

    def test_summary_measures_empty_runs_without_calling_them_sensor_failures(self):
        frame, quality = self.aggregate(row(hour=1))
        manifest = [{"date": "2026-09-01", "status": "reused", "quality": quality}]
        result = history.summarize(frame, manifest, [STATION])
        self.assertEqual([x["longest_no_records_minutes"] for x in result["station_directions"]], [1375, 1440])
        self.assertEqual(len(result["no_records_runs_at_least_60min"]), 3)
        self.assertEqual(result["available_files"], 1)
        json.dumps(result, allow_nan=False)

    def test_forbidden_file_is_recorded_without_repeated_requests(self):
        response = requests.Response()
        response.status_code = 403
        response.url = "https://tie.digitraffic.fi/forbidden.csv"
        response._content = b"Forbidden"
        response._content_consumed = True
        with patch.object(history.requests, "get", return_value=response):
            result = history.download_day(STATION, date(2026, 9, 1), self.root, self.root / "prior")
        self.assertEqual(result["attempts"], 1)
        self.assertEqual(result["http_status"], 403)
        self.assertEqual(result["status"], "error")
        self.assertFalse((self.root / result["raw_file"]).exists())

    def test_metadata_start_day_separates_preoperation_from_missing_files(self):
        station = {**STATION, "start_time_utc": "2026-11-09T00:00:00Z"}
        before, before_quality = history.aggregate_day(None, station, date(2026, 11, 8))
        start, start_quality = history.aggregate_day(None, station, date(2026, 11, 9))
        self.assertEqual(set(before.quality_status), {"not_yet_started"})
        self.assertEqual(set(start.quality_status), {"missing_file"})
        self.assertTrue(before.flow_count.isna().all())
        manifest = [{"date": "2026-11-08", "status": "error", "quality": before_quality}, {"date": "2026-11-09", "status": "error", "quality": start_quality}]
        result = history.summarize(pd.concat([before, start]), manifest, [station])
        self.assertEqual(result["not_yet_started_files"], 1)
        self.assertEqual(result["eligible_files"], 1)
        self.assertEqual(result["eligible_files_success_pct"], 0)

    def test_existing_data_is_preserved_even_before_metadata_start_date(self):
        station = {**STATION, "start_time_utc": "2026-11-09T00:00:00Z"}
        path = self.root / "earlier.csv"
        path.write_text(row(ordinal=312), encoding="utf-8")
        frame, quality = history.aggregate_day(path, station, date(2026, 11, 8))
        self.assertEqual(frame.flow_count.sum(), 1)
        self.assertTrue(quality.get("eligible_file", False))
        self.assertNotIn("not_yet_started", set(frame.quality_status))


if __name__ == "__main__":
    unittest.main()
