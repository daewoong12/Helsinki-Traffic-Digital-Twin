"""Replay a sample of a real daily TMS file into disposable local containers."""

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from uuid import uuid4
from zoneinfo import ZoneInfo


SCRIPT = Path(__file__).resolve()
ROOT = SCRIPT.parents[1]
OUT = ROOT / 'Data/preflight_20261208/toolchain'
RAW = ROOT / 'Data/validation_20261208/traffic/raw/raw_23011_2026-11-17.csv.gz'
KAFKA = 'apache/kafka:4.4.0'
SPARK = 'spark:4.3.0-python3'
AIRFLOW = 'apache/airflow:slim-3.4.0-python3.12'
CONNECTOR = 'org.apache.spark:spark-sql-kafka-0-10_2.13:4.3.0'
BROKER_BINS = '/opt/kafka/bin'
TOPIC = 'ring-i-23011-recorded'
CLI_DIR = Path(os.environ['LOCALAPPDATA']) / 'Programs/DockerDesktop/resources/bin'
DOCKER = shutil.which('docker') or str(CLI_DIR / 'docker.exe')
ENV = dict(os.environ, PATH=str(CLI_DIR) + os.pathsep + os.environ['PATH'])


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2), encoding='utf-8')


def prepare_payload():
    groups = defaultdict(list)
    payload = []
    with gzip.open(RAW, 'rt', encoding='ascii') as stream:
        for line in stream:
            fields = line.strip().split(';')
            if len(fields) != 16 or fields[1:4] != ['26', '321', '12'] or fields[12] != '0':
                continue
            minute, second, direction, speed = int(fields[4]), int(fields[5]), int(fields[9]), float(fields[11])
            if not (0 <= minute < 15 and 0 <= second < 60 and direction in (1, 2) and 2 <= speed < 199):
                continue
            timestamp = datetime(2026, 11, 17, 12, minute, second, tzinfo=ZoneInfo('Europe/Helsinki')).astimezone(timezone.utc)
            payload.append(dict(station_id=23011, direction=direction, event_utc=timestamp.strftime('%Y-%m-%dT%H:%M:%SZ'), speed_kmh=speed))
            groups[(direction, timestamp.replace(minute=minute // 5 * 5, second=0).strftime('%Y-%m-%dT%H:%M:%SZ'))].append(speed)
    expected = [dict(station_id=23011, direction=direction, window_start=window, passages=len(speeds),
                     mean_speed_kmh=round(sum(speeds) / len(speeds), 6)) for (direction, window), speeds in sorted(groups.items())]
    assert len(expected) == 6 and len(payload) > 100
    write_json(OUT / 'expected.json', expected)
    with RAW.open('rb') as stream:
        sha = hashlib.file_digest(stream, 'sha256').hexdigest()
    write_json(OUT / 'input.json', dict(raw=str(RAW.relative_to(ROOT)), sha256=sha,
                                       local_interval='2026-11-17 12:00–12:15 Europe/Helsinki',
                                       input_passages=len(payload), station_id=23011,
                                       rule='Recorded nonfaulty rows for the quarter-hour, direction 1 or 2 and valid speed 2–198 km/h.'))
    return ''.join(json.dumps(row) + '\n' for row in payload).encode()


class DockerRun:
    def __init__(self, stage):
        self.stage = stage
        self.commands = []
        self.log = OUT / f'{stage}_commands.json'
        self.prefix = f'traffictwin-gate-{uuid4().hex[:8]}'

    def run(self, args, *, output, input_data=None, timeout=90, check=True):
        since = time.monotonic()
        cmd = [DOCKER, *args]
        row = dict(args=cmd, log=output)
        self.commands.append(row)
        write_json(self.log, self.commands)
        try:
            with (OUT / output).open('wb') as log:
                result = subprocess.run(cmd, env=ENV, input=input_data, stdout=log, stderr=subprocess.STDOUT, timeout=timeout)
            row['exit_code'] = result.returncode
        except subprocess.TimeoutExpired:
            row['timed_out'] = True
            if check:
                raise
            return 124
        finally:
            row['seconds'] = round(time.monotonic() - since, 3)
            write_json(self.log, self.commands)
        if check:
            result.check_returncode()
        return result.returncode

    def inspect_image(self, image, name):
        self.run(['image', 'inspect', image, '--format', '{{json .RepoDigests}} {{.Id}} {{.Os}}/{{.Architecture}}'],
                 output=f'{name}_digest.txt')


def run_pipeline(docker):
    payload = prepare_payload()
    docker.inspect_image(KAFKA, 'kafka')
    docker.inspect_image(SPARK, 'spark')
    network, broker, spark = (f'{docker.prefix}-{service}' for service in ('net', 'kafka', 'spark'))
    docker.run(['network', 'create', network], output='network_create.log')
    try:
        configs = {'NODE_ID': '1', 'PROCESS_ROLES': 'broker,controller',
                   'LISTENERS': 'PLAINTEXT://:9092,CONTROLLER://:9093', 'ADVERTISED_LISTENERS': f'PLAINTEXT://{broker}:9092',
                   'CONTROLLER_LISTENER_NAMES': 'CONTROLLER', 'CONTROLLER_QUORUM_VOTERS': f'1@{broker}:9093',
                   'LISTENER_SECURITY_PROTOCOL_MAP': 'CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT',
                   'INTER_BROKER_LISTENER_NAME': 'PLAINTEXT', 'OFFSETS_TOPIC_REPLICATION_FACTOR': '1',
                   'TRANSACTION_STATE_LOG_REPLICATION_FACTOR': '1', 'TRANSACTION_STATE_LOG_MIN_ISR': '1',
                   'GROUP_INITIAL_REBALANCE_DELAY_MS': '0', 'HEAP_OPTS': '-Xms128m -Xmx384m'}
        env_args = [value for key, item in configs.items() for value in ('-e', f'KAFKA_{key}={item}')]
        docker.run(['run', '-d', '--name', broker, '--network', network, '--cpus', '0.75', '--memory', '1400m',
                    *env_args, KAFKA], output='kafka_run.log')
        for attempt in range(3):
            status = docker.run(['exec', broker, f'{BROKER_BINS}/kafka-topics.sh', '--list', '--bootstrap-server', 'localhost:9092'],
                                output=f'kafka_ready_{attempt}.log', check=False, timeout=55)
            if status == 0:
                break
            time.sleep(2)
        else:
            raise RuntimeError('Kafka broker never became ready')
        docker.run(['exec', broker, f'{BROKER_BINS}/kafka-topics.sh', '--bootstrap-server', 'localhost:9092',
                    '--create', '--topic', TOPIC, '--partitions', '1', '--replication-factor', '1'], output='kafka_topic.log')
        docker.run(['exec', '-i', broker, f'{BROKER_BINS}/kafka-console-producer.sh', '--bootstrap-server', 'localhost:9092',
                    '--topic', TOPIC, '--producer-property', 'acks=all'], input_data=payload, output='kafka_produce.log')
        docker.run(['exec', broker, f'{BROKER_BINS}/kafka-get-offsets.sh', '--bootstrap-server', 'localhost:9092',
                    '--topic', TOPIC], output='kafka_offsets.log')
        assert f'{TOPIC}:0:{len(payload.splitlines())}' in (OUT / 'kafka_offsets.log').read_text().splitlines()
        codepath = SCRIPT.with_name('toolchain_gate_spark.py')
        ivy_settings = OUT / 'ivysettings.xml'
        ivy_settings.write_text('<ivysettings><settings defaultResolver="central"/><resolvers>'
                                '<ibiblio name="central" m2compatible="true" root="https://repo.maven.apache.org/maven2/"/>'
                                '</resolvers></ivysettings>')
        docker.run(['run', '--rm', '--name', spark, '--network', network, '--cpus', '1.25', '--memory', '2048m',
                    '--mount', f'type=bind,source={OUT},target=/gate',
                    '--mount', f'type=bind,source={codepath},target=/job.py,readonly', SPARK,
                    '/opt/spark/bin/spark-submit', '--master', 'local[2]', '--driver-memory', '1g',
                    '--conf', 'spark.jars.ivy=/tmp/gate-ivy', '--conf', 'spark.jars.ivySettings=/gate/ivysettings.xml',
                    '--conf', 'spark.sql.shuffle.partitions=2', '--conf', 'spark.sql.session.timeZone=UTC',
                    '--packages', CONNECTOR, '/job.py', f'{broker}:9092', TOPIC], output='spark_stream.log', timeout=300)
        summary = json.loads((OUT / 'spark_result.json').read_text())
        assert summary['status'] == 'pass' and summary['passages'] == len(payload.splitlines())
        print(json.dumps(summary), flush=True)
    finally:
        docker.run(['logs', broker], output='kafka_broker.log', check=False)
        docker.run(['rm', '-f', spark, broker], output='pipeline_container_cleanup.log', check=False)
        docker.run(['network', 'rm', network], output='network_cleanup.log', check=False)


def run_airflow(docker):
    docker.inspect_image(AIRFLOW, 'airflow')
    codepath = SCRIPT.with_name('toolchain_gate_dag.py')
    name = f'{docker.prefix}-airflow'
    call = 'airflow version && airflow db migrate && airflow dags test traffic_twin_toolchain_gate 2026-11-17T10:00:00+00:00'
    try:
        docker.run(['run', '--rm', '--name', name, '--network', 'none', '--cpus', '1.5', '--memory', '1800m',
                    '-e', 'AIRFLOW__CORE__LOAD_EXAMPLES=False',
                    '--mount', f'type=bind,source={OUT},target=/gate',
                    '--mount', f'type=bind,source={codepath},target=/opt/airflow/dags/toolchain_gate_dag.py,readonly',
                    '--entrypoint', '/bin/bash', AIRFLOW, '-c', call], output='airflow_dag_test.log', timeout=210)
        summary = json.loads((OUT / 'airflow_result.json').read_text())
        assert summary['status'] == 'pass'
        assert summary['spark_result_sha256'] == hashlib.sha256((OUT / 'spark_result.json').read_bytes()).hexdigest()
        print(json.dumps(summary), flush=True)
    finally:
        docker.run(['rm', '-f', name], output='airflow_container_cleanup.log', check=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=['pipeline', 'airflow'])
    stage = parser.parse_args().stage
    OUT.mkdir(parents=True, exist_ok=True)
    docker = DockerRun(stage)
    (run_pipeline if stage == 'pipeline' else run_airflow)(docker)


if __name__ == '__main__':
    main()
