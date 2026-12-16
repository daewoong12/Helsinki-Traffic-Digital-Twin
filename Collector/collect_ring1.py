"""실시간 교통 관측소 구독. 지도와 설정이 일치할 때만 시작한다."""
import argparse
import sys
from pathlib import Path

# 기존 파일 실행 명령과 프로젝트 루트의 python -m 명령을 모두 지원한다.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Config.settings import RING1, station_ids
from Collector.mqtt_client import run_collector


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-config", action="store_true", help="MQTT에 접속하지 않고 지도와 설정만 확인")
    options = parser.parse_args()
    return run_collector(RING1, station_ids(RING1.name), options.check_config)


if __name__ == "__main__":
    raise SystemExit(main())
