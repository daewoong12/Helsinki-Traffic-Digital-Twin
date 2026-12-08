"""착수 판단에 쓰는 경보 지표와 임계값 선택의 경계 검사."""
import unittest
import numpy as np
import pandas as pd
from Validation.congestion_gate import alert_metrics, choose_threshold, alarm_episodes, prepare_examples


class CongestionGateTests(unittest.TestCase):
    def test_zero_support_is_unknown_not_perfect_recall(self):
        result=alert_metrics([0,0],[0,0])
        self.assertIsNone(result['recall'])
        self.assertIsNone(result['precision'])
        self.assertEqual(result['false_positives'],0)

    def test_recall_and_precision_do_not_hide_false_alarms(self):
        result=alert_metrics([1,1,0,0],[1,0,1,1])
        self.assertEqual(result['recall'],.5)
        self.assertAlmostEqual(result['precision'],1/3)
        self.assertEqual(result['false_positives'],2)

    def test_threshold_uses_precision_constraint_and_validation_only(self):
        picked=choose_threshold(np.array([1,1,0,0]),np.array([.9,.8,.7,.1]))
        self.assertGreater(picked['threshold'],.7)
        self.assertLessEqual(picked['threshold'],.8)
        self.assertEqual(picked['metrics']['recall'],1.)

    def test_consecutive_alerts_are_one_episode_but_time_gap_is_not(self):
        frame=pd.DataFrame({'station_id':[1]*4,'direction':[1]*4,'origin':pd.to_datetime(['2026-12-01T10:00Z','2026-12-01T10:05Z','2026-12-01T10:15Z','2026-12-01T10:20Z'])})
        result=alarm_episodes(frame,[1,1,1,0],[1,0,0,0])
        self.assertEqual(result['alarm_episodes'],2)
        self.assertEqual(result['false_alarm_episodes'],1)

    def test_december_holiday_and_relative_normal_speed_are_available_without_future_target(self):
        times=pd.date_range('2026-12-06T10:00Z',periods=7,freq='5min')
        raw=pd.DataFrame({'station_id':[23011]*7,'direction':[1]*7,'window_start_utc':times,'window_end_utc':times+pd.Timedelta(minutes=5),'flow_count':[30]*7,'speed_kmh':[60.,58.,55.,40.,30.,35.,50.],'quality_status':['observed']*7})
        frame,_=prepare_examples(raw,15)
        self.assertEqual(frame.public_holiday.iloc[0],1)
        self.assertTrue(np.isfinite(frame.speed_change15.iloc[4]))
        self.assertEqual(frame.target_speed.iloc[0],40.)


if __name__=='__main__':unittest.main()
