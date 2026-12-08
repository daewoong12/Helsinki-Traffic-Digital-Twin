# 추가 검증 코드 읽는 순서

이 폴더는 데이터 품질·도로 연결·예측·시뮬레이션·Unreal·처리 도구의 착수 조건을 실제로 시험하기 위한 코드입니다. 운영 서버 배포본은 아닙니다. 새 결과부터 볼 때는 [착수 검증 보고서](../Docs/FeasibilityGateReport_2026-12-08.md)를 먼저 읽습니다.

이미 받은 자료를 다시 내려받을 필요는 없습니다. 먼저 `Data/validation_20261208/`의 결과를 확인하고, 처리 규칙을 바꿨을 때 아래 명령으로 재현합니다.

## 1. 원본을 모델이 읽을 수 있는 표로 만들기

`history.py`에서 `download_day` → `aggregate_day` → `summarize` 순서로 읽습니다.

- `download_day`: 하루·관측소 단위 원본을 gzip으로 보관하고 해시와 HTTP 결과를 기록합니다.
- `aggregate_day`: 차량 통과 기록을 방향별 5분 평균 속도와 통과 건수로 바꿉니다. 시간이 애매하거나 자료가 없는 경우 값을 만들어 넣지 않습니다.
- `summarize`: 자료를 못 받은 날짜, 관측소 시작 전 날짜, 무기록 시간, 원본 오류를 구분합니다. 무기록만으로 센서 고장이라고 판단하지 않습니다.

```powershell
cd C:\unreal11\Traffic
# 저장된 원본만 다시 집계합니다. 네트워크 다운로드는 하지 않습니다.
.\.venv\Scripts\python.exe -m Validation.history --aggregate-only
```

`traffic_5min.parquet`에서 `flow_count`는 **5분 동안 통과한 차량 수**, `speed_kmh`는 **그 구간의 유효 차량 속도 산술평균**입니다. 라이브 API의 `veh/h`와 단위가 다릅니다.

## 2. 도로에서 어느 방향으로 연결되는지 확인하기

`topology.py`는 보관된 공식 Digiroad 자료를 읽어 방향이 있는 그래프를 만듭니다. 그래프의 점은 연결 지점, 선은 이동 가능한 방향입니다. 고가도로와 아래 도로가 화면에서 교차해도 같은 연결 지점으로 만들지 않습니다.

```powershell
# 보관된 Uusimaa 도로 자료를 다시 검사합니다.
.\.venv\Scripts\python.exe -m Validation.topology
```

`station_snaps.json`은 관측소와 도로의 매칭 근거, `consecutive_routes.json`은 인접 관측소 사이의 경로, `ring1_neighbors.json`은 Ring I의 방향별 상류 관측소 표입니다. `review`나 우회 경로 표시는 검토 없이 확정 연결로 사용하지 않습니다.

이 그래프는 연결 검증용입니다. 모든 차종·시간대의 합법적인 주행 경로나 실시간 공사 폐쇄를 보증하지 않습니다.

## 3. 예측이 단순한 기준보다 나아지는지 확인하기

`weather.py`의 `attach_weather`는 예측 시점 이후 기상값을 사용하지 않도록 연결합니다. 과거 자료에는 당시 전송 이력이 없어 60분 전달 지연을 가정합니다.

`evaluate_forecast.py`의 `build_examples` → `partition_mask` → `main` 순서로 읽습니다.

- 입력: 방금 끝난 5분 구간과 이전 교통 상태, 달력, 지역 기상, 같은 시각 다른 관측소 값.
- 정답: 15분 또는 30분 뒤에 끝나는 5분 구간의 평균 속도.
- 9월 학습 → 10월 모델 선택 → 선택을 고정하고 9·10월 재학습 → 11월 최종 시험.
- 기준선: 현재 속도 유지, 관측소·요일·시간대별 과거 중앙값.
- MAE: 실제 속도와 예측 속도 차이의 절댓값 평균입니다. 단위는 km/h이며 작을수록 좋습니다.

```powershell
# 이미 저장된 기상 표와 교통 표를 사용하며 다운로드하지 않습니다.
.\.venv\Scripts\python.exe -m Validation.evaluate_forecast
```

`prediction/metrics.json`의 전체 오차만 보지 말고 `per_station_metrics.csv`, 신규 관측소 결과, 40km/h 미만 상태의 탐지 성능도 함께 봅니다. 40km/h는 이번 실험용 기준이며 공식 혼잡 등급은 아닙니다.

기상 원본을 다시 받고 싶을 때만 아래 명령을 사용합니다. 이미 있는 XML은 재사용합니다.

```powershell
.\.venv\Scripts\python.exe -m Validation.weather
```

## 4. Unreal로 현재 상태 보내기

`live_server.py`의 `normalize`에서 센서 ID·단위·측정 시각을 검사합니다. `main`은 그 결과를 `http://127.0.0.1:8765/traffic`에 제공합니다.

앞선 한 지점 검증은 서버와 Unreal PIE로 실행했습니다. 이미 서버가 실행 중이면 아래 명령을 중복 실행하지 않습니다. 이 실험을 다시 볼 때는 `TrafficHttpValidation` 맵을 열고 Play를 누릅니다. 새 독립 실행 패키지의 확인 방법은 착수 검증 보고서를 따릅니다.

```powershell
# 이 창을 실행한 상태로 두어야 Unreal이 데이터를 받을 수 있습니다.
.\.venv\Scripts\python.exe -m Validation.live_server
# 종료할 때는 이 창에서 Ctrl+C를 누릅니다.
```

Unreal의 `TrafficHttpDisplay` Actor는 실행 중 C++ HTTP 요청을 보내고 상태·양방향 속도·시간당 통행량을 표시합니다. `Source/TrafficTwin/TrafficHttpDisplay.cpp`의 `Fetch` → `OnResponse` → `ParsePayload`를 따라가면 흐름을 볼 수 있습니다.

`LIVE`, `STALE`, `REPLAY`, `ERROR`는 서로 다른 상태입니다. 최신 HTTP 응답을 받았더라도 내부 센서의 측정 시각이 오래됐다면 최신 관측으로 표시하지 않습니다.

위 `live_server.py`와 `TrafficHttpValidation`은 앞선 한 지점 실험입니다. 이후 추가한 10곳 수신 서버는 `network_live_server.py`이며 포트는 8766입니다. 두 프로그램을 혼동하지 않습니다. 새 `TrafficNetworkValidation`은 저장된 SUMO 궤적과 실제 관측을 구분합니다. 예측 API는 아직 연결되지 않았습니다.

새 패키지는 `Data/preflight_20261208/unreal/package/Windows/TrafficTwin.exe`입니다. 왼쪽은 실제 센서값, 오른쪽은 미리 계산한 SUMO 기록입니다. 오른쪽 차가 현재 실제 차량의 위치라는 뜻은 아닙니다. `1`은 전체 도로, `2`는 관측소 주변 확대입니다. 기본 60FPS 제한은 무제한 시험에서 확인된 GPU 발열을 줄이기 위한 설정이므로 임의로 풀지 않습니다.

## 5. 착수 검증을 공부하는 순서

이미 끝난 다운로드와 학습을 처음부터 반복할 필요는 없습니다. 먼저 아래 결과 파일을 보고, 근거가 궁금한 함수를 따라갑니다.

| 읽을 코드 | 배울 내용 | 먼저 확인할 결과 |
|---|---|---|
| `factor_gate.py` | 사고·공사가 예측 시점에 알려졌는지, 도로 속성이 실제 위치에 적용되는지 | `Data/preflight_20261208/factors/asof_summary.json`, `static_summary.json` |
| `congestion_gate.py` | 속도 오차와 혼잡 경보의 차이, 시간순 시험, 정밀도·재현율 | `Data/preflight_20261208/prediction/metrics.json` |
| `sumo_gate.py` | 실제 지도·센서 보정, 다른 날짜 시험, 동일 수요·난수 비교 | `Data/preflight_20261208/sumo/summary.json` |
| `network_live_server.py` | 10곳 센서의 단위·시간·누락을 검사해서 Unreal에 제공 | `Data/preflight_20261208/unreal/` |
| `toolchain_gate.py` | Kafka 원본 → Spark 집계 → 별도 Airflow 결과 검증 | `Data/preflight_20261208/toolchain/summary.json` |
| `operations_gate.py` | 중복 저장 방지, 다른 프로세스로 재개, 저장 도중 종료 후 복구 | `Data/preflight_20261208/operations/summary.json` |

혼잡 코드에서는 `prepare_examples` → `choose_threshold` → `evaluate` → `main` 순서로 읽습니다. `origin`은 지금 알고 있는 입력의 종료 시각, `target_end`는 맞혀야 할 미래 구간의 종료 시각입니다. 미래 정답을 입력에 넣으면 좋은 점수가 나와도 실제 예측이 아닙니다. `precision`은 경고 중 맞은 비율, `recall`은 실제 양성 중 잡은 비율입니다. 사고 입력은 최초 학습 기간에 사례가 없어 제외했습니다.

시뮬레이션에서는 현재 도로의 입력 수요를 맞췄다고 현실을 재현한 것이 아닙니다. 보정에 사용하지 않은 하류 관측과 비교하고, 끝까지 도착하지 못한 차도 결과에 포함해야 합니다. 기상·우회 비율은 이번 실험에서 가정한 값입니다.

```powershell
# 아래 명령은 처리 규칙을 바꿔 결과를 다시 확인할 때만 실행합니다.
# 새 혼잡 분류: 보관된 9~11월과 12월 자료로 재학습·평가합니다.
.\.venv\Scripts\python.exe -m Validation.congestion_gate

# 모델은 다시 학습하지 않고 저장된 성능 표로 그림만 갱신합니다.
.\.venv\Scripts\python.exe -m Validation.plot_preflight

# 보관된 SUMO 실행의 입력·시드가 같은지 확인하고 결과를 다시 집계합니다.
.\.venv\Scripts\python.exe Validation/sumo_gate.py --reuse-calibration --reuse-runs
```

`all_factor_exploratory`는 내부 실험 이름입니다. 실제로 사고 입력과 신규 20036 주변 교통 열은 학습 자료 부족으로 제외됐습니다. 12월 성능을 보고 모델을 바꾼 뒤 같은 12월 자료로 다시 시험하면 새로운 일반화 성능 검증이 아니므로 다음 미사용 기간이 필요합니다.

## 처리 규칙을 바꾼 뒤 검사하기

```powershell
# 실제 처리가 잘못되는 시간 경계·누락·방향·응답 사례를 검사합니다.
.\.venv\Scripts\python.exe -m unittest discover -s Validation -p "test_*.py" -v
```

Python 의존성은 `requirements.txt`에 기록했습니다.
