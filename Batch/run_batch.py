"""내 PC에서 실행합니다. EC2 원본 44줄을 Kafka로 보내고 Spark 작업을 시작합니다."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

from confluent_kafka import Producer

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "Data" / "batch44" / "tms_23011_2026-12-08.jsonl"
TOPIC = "traffic_batch44"
PACKAGES = (
    "org.apache.spark:spark-sql-kafka-0-10_2.13:4.3.0,"
    "org.postgresql:postgresql:42.7.15"
)


def compose(*args, capture=False):
    """프로젝트 루트의 compose.yaml을 사용합니다. 실패하면 다음 단계로 넘어가지 않습니다."""
    return subprocess.run(
        ["docker", "compose", *args], cwd=ROOT, check=True,
        stdout=subprocess.PIPE if capture else None, text=True,
    ).stdout


def main():
    raw = SOURCE.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    lines = raw.decode("utf-8-sig").splitlines()
    if len(lines) != 44:
        sys.exit(f"원본은 44줄이어야 합니다. 확인한 줄 수: {len(lines)}")
    # 잘못된 JSON이나 빈 줄이 있으면 메시지를 하나라도 보내기 전에 멈춥니다.
    for number, line in enumerate(lines, start=1):
        try:
            json.loads(line)
        except ValueError as exc:
            sys.exit(f"원본 {number}번째 줄을 JSON으로 읽을 수 없습니다: {exc}")
    print(f"원본 44줄 | SHA-256 {digest}", flush=True)

    ready = compose("exec", "-T", "postgres", "psql", "-XAt", "-U", "traffic",
                    "-d", "traffic", "-c",
                    "SELECT to_regclass('public.traffic_batch44') IS NOT NULL", capture=True)
    if ready.strip() != "t":
        sys.exit("먼저 pgAdmin의 traffic DB에서 Batch/create_table.sql을 실행하세요.")

    # 전용 토픽을 한 칸(파티션)으로 만듭니다. 이미 있으면 그대로 사용합니다.
    compose("exec", "-T", "kafka", "/opt/kafka/bin/kafka-topics.sh",
            "--bootstrap-server", "kafka:19092", "--create", "--if-not-exists",
            "--topic", TOPIC, "--partitions", "1", "--replication-factor", "1")
    endpoint = compose("port", "kafka", "9092", capture=True).strip()
    producer = Producer({"bootstrap.servers": endpoint, "enable.idempotence": True,
                         "message.timeout.ms": 30000})
    offsets, errors = [], []

    def delivered(error, message):
        # Kafka가 저장을 확인한 메시지의 번호만 Spark에 넘깁니다.
        if error is not None:
            errors.append(str(error))
        else:
            offsets.append(message.offset())

    for number, line in enumerate(lines, start=1):
        producer.produce(TOPIC, partition=0, key=f"{digest}:{number}".encode(),
                         value=line.encode("utf-8"), on_delivery=delivered)
    pending = producer.flush(40)
    if errors or pending or len(set(offsets)) != 44:
        sys.exit(f"Kafka 확인 실패: 미확인 {pending}건, 오류 {errors}, 확인 {len(offsets)}건")
    print(f"Kafka 확인 44건 | 파티션 0 | 오프셋 {min(offsets)}~{max(offsets)}", flush=True)

    # Spark는 Docker 안에서 한 번 실행되고 종료됩니다. 비밀번호는 기존 .env에서 전달합니다.
    compose("--profile", "tools", "run", "--rm", "-T", "--env-from-file", ".env", "spark",
            "/opt/spark/bin/spark-submit", "--master", "local[2]", "--driver-memory", "1g",
            "--conf", "spark.jars.ivy=/tmp/traffic-ivy", "--packages", PACKAGES,
            "/workspace/Batch/spark_batch.py", SOURCE.name, digest, TOPIC,
            ",".join(str(offset) for offset in sorted(offsets)))


if __name__ == "__main__":
    main()
