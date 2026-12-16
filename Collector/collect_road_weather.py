"""기상 수집과 점검의 기존 명령을 유지한다. 점검 시 추가 MQTT 연결은 만들지 않는다."""
import argparse
import sys
from pathlib import Path

# 기존 파일 실행 명령과 프로젝트 루트의 python -m 명령을 모두 지원한다.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from Config.settings import ROAD_WEATHER, load_stations
from Collector.mqtt_client import run_collector


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check-config", action="store_true", help="네트워크 연결 없이 기상 지점 목록 확인")
    mode.add_argument("--check", action="store_true", help="최근 15분 파일 검사")
    parser.add_argument("--sensors", action="store_true", help="센서별 건수와 최근 값")
    parser.add_argument("--compare", action="store_true", help="현재 API 센서 목록과 비교")
    options = parser.parse_args()
    if options.check_config and (options.sensors or options.compare):
        parser.error("--check-config와 수신 검사 옵션은 따로 실행하세요.")

    stations = load_stations(ROAD_WEATHER.name)
    if options.check or options.sensors or options.compare:
        from Validation.check_road_weather import check_files
        return check_files(options, stations)
    return run_collector(ROAD_WEATHER, stations, options.check_config)


if __name__ == "__main__":
    raise SystemExit(main())
