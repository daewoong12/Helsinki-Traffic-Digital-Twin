"""시간 누출, 누락 구간을 건너뛴 라벨, 잘못된 평가 단위를 방지합니다."""
import unittest

import numpy as np
import pandas as pd

from Validation.evaluate_forecast import attach_network, build_examples, partition_mask, regression_metrics, training_columns
from sklearn.ensemble import HistGradientBoostingRegressor


def fixture():
    times = pd.date_range('2026-09-01T05:00Z', periods=6, freq='5min')
    return pd.DataFrame({'station_id': [23011]*6, 'direction': [1]*6,
                         'window_start_utc': times, 'window_end_utc': times+pd.Timedelta(minutes=5),
                         'speed_kmh': [10.,20.,30.,40.,50.,60.], 'flow_count': [1,2,3,4,5,6],
                         'quality_status': ['observed']*6})


class ForecastTests(unittest.TestCase):
    def test_label_is_horizon_after_window_end_and_features_are_past_only(self):
        frame, groups = build_examples(fixture(), 15)
        self.assertEqual(frame.iloc[0]['target_speed'], 40.)
        self.assertEqual(frame.iloc[0]['target_end'], pd.Timestamp('2026-09-01T05:20Z'))
        self.assertEqual(frame.iloc[2]['speed_lag5'], 20.)
        self.assertEqual(frame.iloc[2]['speed_mean15'], 20.)
        changed = fixture()
        changed.loc[3:, 'speed_kmh'] = 999.
        after, _ = build_examples(changed, 15)
        pd.testing.assert_series_equal(frame.loc[2, groups['traffic']], after.loc[2, groups['traffic']])

    def test_missing_time_cannot_silently_change_forecast_horizon(self):
        frame, _ = build_examples(fixture().drop(index=1), 15)
        self.assertTrue(pd.isna(frame.iloc[0]['target_speed']))
        self.assertTrue(pd.isna(frame.iloc[1]['speed_lag5']))

    def test_training_label_cannot_reach_next_month(self):
        frame = pd.DataFrame({'origin':pd.to_datetime(['2026-09-30T20:40Z','2026-09-30T20:50Z']),
                              'target_end':pd.to_datetime(['2026-09-30T20:55Z','2026-09-30T21:05Z'])})
        self.assertEqual(partition_mask(frame, '2026-09-01', '2026-10-01').tolist(), [True,False])

    def test_metrics_are_kmh_not_percentage(self):
        result = regression_metrics(np.array([40.,60.]), np.array([42.,56.]))
        self.assertEqual(result['mae_kmh'], 3.)
        self.assertAlmostEqual(result['rmse_kmh'], 10**.5)

    def test_all_saints_day_uses_finnish_local_date(self):
        data = fixture()
        data['window_start_utc'] = pd.date_range('2026-10-30T22:00Z', periods=6, freq='5min')
        data['window_end_utc'] = data.window_start_utc+pd.Timedelta(minutes=5)
        frame, _ = build_examples(data,15)
        self.assertEqual(frame.public_holiday.tolist(), [1]*6)

    def test_network_features_only_join_the_same_completed_window(self):
        data = fixture()
        neighbor = fixture()
        neighbor['station_id'] = 23149
        neighbor['speed_kmh'] = [71.,72.,73.,74.,75.,76.]
        neighbor = neighbor.drop(index=1)
        frame, _ = build_examples(data,15)
        joined, cols = attach_network(frame,pd.concat([data,neighbor]))
        self.assertEqual(joined.iloc[0]['network_speed_kmh_23149_1'],71.)
        self.assertTrue(pd.isna(joined.iloc[1]['network_speed_kmh_23149_1']))

    def test_unstarted_neighbor_nullable_counts_can_enter_model_as_nan(self):
        data = fixture()
        neighbor = fixture()
        neighbor['station_id'] = 20036
        neighbor['flow_count'] = pd.array([pd.NA]*6,dtype='Int64')
        neighbor['speed_kmh'] = np.nan
        frame, _ = build_examples(data,15)
        joined, cols = attach_network(frame,pd.concat([data,neighbor]))
        numeric = joined[cols].astype(float)
        self.assertTrue(np.isnan(numeric['network_flow_count_20036_1']).all())

    def test_unobserved_training_column_cannot_break_real_model_fit(self):
        frame = pd.DataFrame({'current_speed':[40.,45.,50.,55.,60.,65.], 'new_sensor':[np.nan]*6})
        columns = training_columns(frame,list(frame))
        model = HistGradientBoostingRegressor(max_iter=2,early_stopping=False).fit(frame[columns], [42.,47.,52.,57.,62.,67.])
        future = pd.DataFrame({'current_speed':[55.],'new_sensor':[999.]})
        self.assertTrue(np.isfinite(model.predict(future[columns])).all())
        self.assertNotIn('new_sensor',columns)


if __name__ == '__main__':
    unittest.main()
