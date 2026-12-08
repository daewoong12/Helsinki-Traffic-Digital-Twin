"""Local Dag test that validates a completed replay and publishes its check result."""

import hashlib
import json
from pathlib import Path

from airflow.sdk import dag, task
import pendulum


@dag(dag_id='traffic_twin_toolchain_gate', start_date=pendulum.datetime(2026, 11, 17, tz='UTC'),
     schedule=None, catchup=False)
def traffic_twin_toolchain_gate():
    @task
    def validate_spark_result():
        root = Path('/gate')
        result = (root / 'spark_result.json').read_bytes()
        replay = json.loads(result)
        expected = json.loads((root / 'expected.json').read_bytes())
        assert replay['status'] == 'pass' and len(expected) == replay['matched_reference_bins']
        assert replay['passages'] == sum(row['passages'] for row in expected)
        return dict(status='pass', replay_passages=replay['passages'], bins=len(expected),
                    spark_result_sha256=hashlib.sha256(result).hexdigest())

    @task
    def persist_check(result):
        Path('/gate/airflow_result.json').write_text(json.dumps(result, indent=2))

    persist_check(validate_spark_result())


traffic_twin_toolchain_gate()
