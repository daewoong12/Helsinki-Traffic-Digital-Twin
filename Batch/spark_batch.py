"""Spark 컨테이너에서 실행합니다. Kafka 기록을 읽고 PostgreSQL 행을 원본과 대조합니다."""

import hashlib
import json
import os
import sys
from pathlib import Path

from py4j.protocol import Py4JJavaError
from pyspark.sql import SparkSession, functions as F

TABLE = "public.traffic_batch44"
URL = "jdbc:postgresql://postgres:5432/traffic"
VALUES = ("station_id", "sensor_id", "source_time", "sensor_value", "mqtt_topic", "raw_json")
SCHEMA = "station_id INT, sensor_id INT, topic STRING, data STRUCT<time:BIGINT,value:DOUBLE>"


def by_line(rows):
    # 오프셋은 다시 전송하면 바뀌므로, 같은 원본인지는 줄 번호와 실제 내용으로 비교합니다.
    return {r.source_line: tuple(r[name] for name in VALUES) for r in rows}


def process(spark, filename, digest, topic, offsets):
    # 전송한 파일이 작업 도중 변경되었는지도 확인합니다.
    raw = (Path("/workspace/Data/batch44") / filename).read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("원본 파일이 전송 후 변경됐습니다.")
    expected = {}
    for number, line in enumerate(raw.decode("utf-8-sig").splitlines(), start=1):
        item = json.loads(line)
        expected[number] = (item["station_id"], item["sensor_id"], item["data"]["time"],
                            item["data"]["value"], item["topic"], line)
    if len(expected) != 44 or len(set(offsets)) != 44:
        raise ValueError("원본 줄 수와 Kafka 확인 건수는 각각 44여야 합니다.")

    # 시작 오프셋은 포함하고 끝 오프셋은 제외합니다. 같은 시간대 다른 실행의 메시지는 거릅니다.
    kafka = (spark.read.format("kafka")
             .option("kafka.bootstrap.servers", "kafka:19092")
             .option("assign", json.dumps({topic: [0]}))
             .option("startingOffsets", json.dumps({topic: {"0": min(offsets)}}))
             .option("endingOffsets", json.dumps({topic: {"0": max(offsets) + 1}}))
             .load().where(F.col("offset").isin(offsets)))
    key = F.col("key").cast("string")
    parsed = (kafka.withColumn("raw_json", F.col("value").cast("string"))
              .withColumn("record", F.from_json("raw_json", SCHEMA, {"mode": "FAILFAST"})))
    batch = parsed.select(
        F.substring_index(key, ":", 1).alias("source_file_sha256"),
        F.substring_index(key, ":", -1).cast("int").alias("source_line"),
        F.col("record.station_id").alias("station_id"), F.col("record.sensor_id").alias("sensor_id"),
        F.col("record.data.time").alias("source_time"), F.col("record.data.value").alias("sensor_value"),
        F.col("record.topic").alias("mqtt_topic"), "raw_json",
        F.col("topic").alias("kafka_topic"), F.col("partition").alias("kafka_partition"),
        F.col("offset").alias("kafka_offset"),
    ).cache()
    rows = batch.collect()  # 이 실습은 44건으로 제한되어 있어 원본과 한 줄씩 대조할 수 있습니다.
    if (len(rows) != 44 or any(r.source_file_sha256 != digest for r in rows)
            or by_line(rows) != expected):
        raise ValueError("Kafka에서 읽은 기록이 EC2 원본 44줄과 일치하지 않습니다.")

    props = {"user": "traffic", "password": os.environ["TRAFFIC_DB_PASSWORD"],
             "driver": "org.postgresql.Driver"}

    def stored():
        # 매번 DB를 다시 읽어 실제로 저장된 이 파일의 행만 확인합니다.
        data = spark.read.jdbc(URL, TABLE, properties=props)
        return by_line(data.where(F.col("source_file_sha256") == digest)
                       .select("source_line", *VALUES).collect())

    before = stored()
    if any(expected.get(number) != values for number, values in before.items()):
        raise ValueError("기존 DB 행과 원본이 다릅니다. 해당 줄 번호를 확인하세요.")
    missing = sorted(expected.keys() - before.keys())
    if missing:
        try:
            # 없는 줄만 한 묶음으로 추가합니다. DB의 기본 키가 중복 행도 막습니다.
            (batch.where(F.col("source_line").isin(missing)).coalesce(1)
             .write.jdbc(URL, TABLE, mode="append", properties=props))
        except Py4JJavaError:
            # 동시 실행이 먼저 저장했을 때도, 44줄 전부가 원본과 일치할 때만 성공입니다.
            if stored() != expected:
                raise
    if stored() != expected:
        raise RuntimeError("저장 후 DB 내용이 원본과 다릅니다.")
    print(f"PostgreSQL 저장 전 {len(before)}행 | 저장 후 44행 | EC2 원본 44줄과 일치", flush=True)


if __name__ == "__main__":
    filename, digest, topic, numbers = sys.argv[1:]
    spark = SparkSession.builder.appName("traffic-batch44").getOrCreate()
    try:
        spark.sparkContext.setLogLevel("WARN")
        process(spark, filename, digest, topic, [int(n) for n in numbers.split(",")])
    finally:
        spark.stop()
