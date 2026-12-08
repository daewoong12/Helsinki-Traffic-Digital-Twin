"""실제 XML 구조와 미래 기상값 누출을 검사하는 작은 테스트."""
import unittest

import pandas as pd

from Validation.weather import attach_weather, parse_weather


class WeatherTests(unittest.TestCase):
    def test_parse_real_structure_keeps_nan_and_utc(self):
        xml = b'''<wfs:FeatureCollection xmlns:wfs="http://www.opengis.net/wfs/2.0" xmlns:BsWfs="http://xml.fmi.fi/schema/wfs/2.0">
        <wfs:member><BsWfs:BsWfsElement><BsWfs:Time>2026-11-17T00:00:00Z</BsWfs:Time><BsWfs:ParameterName>t2m</BsWfs:ParameterName><BsWfs:ParameterValue>4.7</BsWfs:ParameterValue></BsWfs:BsWfsElement></wfs:member>
        <wfs:member><BsWfs:BsWfsElement><BsWfs:Time>2026-11-17T00:00:00Z</BsWfs:Time><BsWfs:ParameterName>ws_10min</BsWfs:ParameterName><BsWfs:ParameterValue>NaN</BsWfs:ParameterValue></BsWfs:BsWfsElement></wfs:member></wfs:FeatureCollection>'''
        frame = parse_weather(xml)
        self.assertEqual(frame.iloc[0]['t2m'], 4.7)
        self.assertTrue(pd.isna(frame.iloc[0]['ws_10min']))
        self.assertEqual(str(frame.index.tz), 'UTC')

    def test_empty_response_does_not_masquerade_as_valid_weather(self):
        with self.assertRaises(ValueError):
            parse_weather(b'<FeatureCollection/>')

    def test_future_and_stale_observations_are_not_used(self):
        weather = pd.DataFrame({'t2m': [1., 99.]}, index=pd.to_datetime(['2026-09-01T10:00Z', '2026-09-01T11:00Z']))
        origins = pd.Series(pd.to_datetime(['2026-09-01T10:55Z', '2026-09-01T11:00Z', '2026-09-01T16:00Z']))
        result = attach_weather(origins, weather)
        self.assertTrue(pd.isna(result.loc[0, 'weather_t2m']))
        self.assertEqual(result.loc[1, 'weather_t2m'], 1.)
        self.assertTrue(pd.isna(result.loc[2, 'weather_t2m']))

    def test_parquet_nanoseconds_join_xml_microseconds(self):
        weather = pd.DataFrame({'t2m':[4.]},index=pd.to_datetime(['2026-09-01T10:00Z']).as_unit('us'))
        origins = pd.Series(pd.to_datetime(['2026-09-01T11:00Z']).as_unit('ns'))
        self.assertEqual(attach_weather(origins,weather).loc[0,'weather_t2m'],4.)


if __name__ == '__main__':
    unittest.main()
