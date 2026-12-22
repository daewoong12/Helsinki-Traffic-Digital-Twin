"""보완표가 원본보다 우선하지 않고 미확인 구간은 비워 두는지 검증한다."""
import unittest
from collections import defaultdict
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from Pipeline import sync_tms_history as sync
from Storage.tms_history import Station
from Validation.check_ring1_gaps import MOVING, utc_text


class TrafficHistoryTests(unittest.TestCase):
    def setUp(self):
        # 테스트 전용 번호로 운영 목록이나 실제 보관 파일에 의존하지 않는다.
        self.station = Station(101, 11, date(2026, 1, 1), "east", "west")
        self.first = int(datetime(2026, 12, 20, 21, 55, tzinfo=UTC).timestamp())
        self.received_at = "2026-12-22T08:00:00+00:00"

    def test_release_day_and_missed_login(self):
        # 한국 16:30 전 로그인은 전 회차까지, 이후에는 새 헬싱키 마감일까지 받는다.
        self.assertEqual(sync.release_day(datetime(2026, 12, 22, 7, 29, tzinfo=UTC)), date(2026, 12, 20))
        self.assertEqual(sync.release_day(datetime(2026, 12, 22, 7, 30, tzinfo=UTC)), date(2026, 12, 21))
        self.assertEqual(sync.release_day(datetime(2026, 7, 1, 15, tzinfo=UTC)), date(2026, 6, 30))

    def test_only_missing_files_retry(self):
        with TemporaryDirectory() as folder, patch.object(sync, "HISTORY", Path(folder)):
            start, end = date(2026, 12, 19), date(2026, 12, 21)
            (Path(folder) / "2026-12-20" / "101").mkdir(parents=True)
            with patch.object(sync, "process_file", return_value=("HTTP 403", 0)) as download:
                with self.assertLogs(level="WARNING") as messages:
                    self.assertEqual(sync.download_missing([self.station], start, end), 2)
                self.assertEqual(len(messages.output), 2)
                self.assertEqual({call.args[1] for call in download.call_args_list}, {start, end})

    def test_real_zero_latest_pair_and_unverified_gaps(self):
        speed, flow = MOVING[1]
        moving = defaultdict(dict)
        receipts = {}
        for sensor in (speed, flow):
            for offset, value in ((10, 80), (50, 0), (310, None)):
                stamp = self.first + offset
                moving[101, sensor][stamp] = value
                receipts[101, sensor, stamp] = stamp + (2 if sensor == flow else 1)
        windows = range(self.first, self.first + 900, 300)
        passages = {(101, direction, start): ("ok", 3, 52.0, self.received_at, {1: 3})
                    for start in windows for direction in MOVING}
        passages[101, 1, self.first + 600] = ("no_record", None, None, self.received_at, {})
        assessments = {(101, 1): "fixed_only", (101, 2): "review_lanes"}
        rows = list(sync.analysis_rows([self.station], moving, receipts, windows, passages, assessments))
        self.assertEqual(len(rows), 6)
        actual = {(row["direction"], row["start_utc"]): row for row in rows}
        self.assertEqual(len(actual), 6)
        live = actual[1, utc_text(self.first)]
        self.assertEqual((live["source"], live["mean_speed_kmh"], live["mqtt_flow_vph"]), ("mqtt", 0, 0))
        self.assertEqual(datetime.fromisoformat(live["received_at"]).timestamp(), self.first + 52)
        fixed = actual[1, utc_text(self.first + 300)]
        self.assertEqual((fixed["source"], fixed["fixed_vehicle_count"], fixed["mean_speed_kmh"]),
                         ("tms_fixed", 3, 52.0))
        self.assertEqual(fixed["received_at"], self.received_at)
        for row in rows:
            if row["direction"] == 2 or row["csv_status"] == "no_record":
                self.assertEqual(row["source"], "missing")
                self.assertIsNone(row["mean_speed_kmh"])
                self.assertIsNone(row["fixed_vehicle_count"])

    def test_separate_timestamps_and_ambiguous_local_times_stay_unfilled(self):
        # 한 구간 안에서도 관측 시각이 다르면 임의로 센서 두 개를 합치지 않는다.
        speed, flow = MOVING[1]
        moving = defaultdict(dict)
        moving[101, speed][self.first + 1] = 50
        moving[101, flow][self.first + 2] = 60
        windows = range(self.first, self.first + 300, 300)
        passages = {
            (101, 1, self.first): ("ok", 5, 50, self.received_at, {1: 5}),
            (101, 2, self.first): ("ambiguous_time", None, None, self.received_at, {}),
        }
        rows = list(sync.analysis_rows([self.station], moving, {}, windows, passages, {(101, 2): "fixed_only"}))
        self.assertEqual(rows[0]["mqtt_reason"], "different_times")
        self.assertEqual(rows[0]["assessment"], "no_hourly_check")
        self.assertEqual(rows[1]["csv_status"], "ambiguous_time")
        self.assertTrue(all(row["source"] == "missing" for row in rows))

    def test_week_boundaries_and_late_history(self):
        days = [date(2026, 12, day) for day in range(14, 23)]
        blocks = list(sync.week_blocks(days))
        self.assertEqual([block[0] for block in blocks], [days[:8], days[6:]])
        self.assertEqual(blocks[0][2], blocks[1][1])
        # 12월 14일 UTC 저녁은 이미 헬싱키 15일이다. 지연된 통과 파일이 도착하면 재계산한다.
        with TemporaryDirectory() as folder, patch.object(sync, "HISTORY", Path(folder)):
            with patch.object(sync, "DATA", Path(folder)):
                before = sync.input_digest(days[:1], [self.station])
                history = Path(folder) / str(days[1]) / "101"
                history.mkdir(parents=True)
                (history / "manifest.json").write_text("test")
                (history / (sync.csv_name(self.station, days[1]) + ".gz")).write_bytes(b"test")
                self.assertNotEqual(before, sync.input_digest(days[:1], [self.station]))

    def test_resume_reuse_and_failure_preserve_previous_table(self):
        days = [date(2026, 12, 14)]
        with TemporaryDirectory() as folder, patch.object(sync, "input_digest", return_value="unchanged"), \
                patch.object(sync, "build_block", return_value=(b"first\n", {"mqtt": 1})) as build:
            table = Path(folder) / "test.csv"
            sync.update_table(days, [self.station], table)
            original = table.read_bytes()
            sync.update_table(days, [self.station], table)
            self.assertEqual(build.call_count, 1)
            self.assertEqual(table.read_bytes(), original)
            # 표 교체 직후 중단되어 색인과 표가 다르면 해당 부분을 다시 계산한다.
            table.write_bytes(original[:-3])
            sync.update_table(days, [self.station], table)
            self.assertEqual(build.call_count, 2)
            self.assertEqual(table.read_bytes(), original)
            with patch.object(sync, "input_digest", return_value="changed"):
                build.side_effect = ValueError("wrong station")
                with self.assertRaises(ValueError):
                    sync.update_table(days, [self.station], table)
                self.assertEqual(table.read_bytes(), original)
                build.side_effect = None
                build.return_value = b"second\n", {"tms_fixed": 1}
                sync.update_table(days, [self.station], table)
                self.assertIn(b"second", table.read_bytes())


if __name__ == "__main__":
    unittest.main()
