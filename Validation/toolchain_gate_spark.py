"""One availableNow micro-batch replay of a real TMS payload."""

import json
from pathlib import Path
import sys

from pyspark.sql import SparkSession, functions as F


def main():
    broker, topic = sys.argv[1:]
    root = Path('/gate')
    spark = SparkSession.builder.appName('TrafficTwin gate').getOrCreate()
    spark.sparkContext.setLogLevel('WARN')
    events = (spark.readStream.format('kafka').option('kafka.bootstrap.servers', broker)
              .option('subscribe', topic).option('startingOffsets', 'earliest').load()
              .select(F.from_json(F.col('value').cast('string'),
                                  'station_id int, direction int, event_utc timestamp, speed_kmh double').alias('event'))
              .select('event.*'))
    observed = []

    def aggregate(frame, batch_id):
        rows = (frame.groupBy('station_id', 'direction', F.window('event_utc', '5 minutes').alias('window'))
                .agg(F.count('*').alias('passages'), F.round(F.avg('speed_kmh'), 6).alias('mean_speed_kmh'))
                .select('station_id', 'direction', F.date_format('window.start', "yyyy-MM-dd'T'HH:mm:ss'Z'").alias('window_start'),
                        'passages', 'mean_speed_kmh').collect())
        observed.extend(row.asDict() for row in rows)

    query = (events.writeStream.foreachBatch(aggregate).trigger(availableNow=True)
             .option('checkpointLocation', '/tmp/traffictwin-gate-checkpoint').start())
    query.awaitTermination()
    observed.sort(key=lambda row: (row['station_id'], row['direction'], row['window_start']))
    expected = json.loads((root / 'expected.json').read_text())
    assert len(observed) == len(expected), (observed, expected)
    for got, wanted in zip(observed, expected):
        assert got['station_id'] == wanted['station_id'] and got['direction'] == wanted['direction']
        assert got['window_start'] == wanted['window_start'] and got['passages'] == wanted['passages']
        assert abs(got['mean_speed_kmh'] - wanted['mean_speed_kmh']) <= 1e-6, (got, wanted)
    progress = [item['numInputRows'] for item in query.recentProgress]
    summary = {'status': 'pass', 'spark_version': spark.version, 'topic': topic, 'trigger': 'availableNow',
               'bins': observed, 'matched_reference_bins': len(observed), 'passages': sum(x['passages'] for x in observed),
               'reported_microbatch_input_rows': progress}
    (root / 'spark_result.json').write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary), flush=True)
    spark.stop()


if __name__ == '__main__':
    main()
