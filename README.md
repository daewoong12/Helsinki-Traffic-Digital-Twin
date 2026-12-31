# Traffic 디지털 트윈

Unreal 기반 헬싱키 다구간 교통 디지털 트윈의 개발 폴더입니다.

프로젝트 목표와 데이터 흐름은 [설계 v0.2 · 2026-12-08](HelsinkiTrafficTwin_Design_v0.2_2026-12-08.md)에 정리했습니다.

## 개발 위치

- 로컬 소스와 분석: `C:\unreal11\Traffic`
- 로컬 Python: `.venv\Scripts\python.exe` (Python 3.12, 기존 설치에서 만든 독립 가상환경)
- VS Code: 이 폴더를 열어 개발합니다.
- 클라우드 작업 폴더: `/home/ubuntu/traffic`
- 클라우드 Python: `/home/ubuntu/traffic/.venv/bin/python`

## 수집 서버

- 클라우드: AWS EC2
- 인스턴스 이름: traffic-collector
- 리전: Sydney, ap-southeast-2
- 인스턴스 유형: t3.small
- 운영체제: Ubuntu 24.04 LTS
- 교통 10곳, 도로 기상 5곳, 사고·돌발상황·공사는 세 서비스가 계속 수집합니다. 헬싱키 행사·장소와 핀란드 달력은 6시간마다, 핀란드 기상청(FMI) 예보는 30분마다 확인합니다.
- 서버 작업 폴더: /home/ubuntu/traffic
- EC2에서 실시간 원본은 `~/traffic/Data/mqtt`에, API로 처음 확보한 공지는 `~/traffic/Data/history/traffic_messages`에 기록합니다. `~/traffic-tools`에서 실행하는 마감 작업은 같은 데이터 폴더의 `archive`에 압축본을, `archive_state`에 처리 상태를 저장합니다. 두 작업 폴더 모두 사용 중입니다.

## 집 Windows PC에서 처음 데이터 준비하기

Git은 코드와 검증 목록의 비교값을 가져옵니다. 원본은 SSH(서버 보안 접속)로 EC2에서 읽습니다. 별도의 ZIP을 옮길 필요가 없습니다. Git 접근 권한과 EC2 접속 권한은 별개입니다.

1. Python 3.12와 Windows OpenSSH 클라이언트를 설치합니다. 집 PC의 SSH 설정에서 `traffic-collector`로 같은 EC2에 접속할 수 있어야 합니다. 호스트 지문을 대조한 뒤 `ssh -o BatchMode=yes traffic-collector hostname`으로 암호 입력 없이 연결되는지 확인합니다. 키·비밀번호·`Data`는 Git에 넣지 않습니다.
2. `unreal11` 브랜치를 복제한 새 폴더에서 PowerShell을 열고 아래 한 줄을 실행합니다. 패키지 설치와 임시 파일을 감안해 여유 공간 6GiB 이상을 권장합니다. EC2에서 최초 약 1.22GB를 전송하므로 AWS 사용료가 발생할 수 있습니다.

```powershell
py -3.12 -m Pipeline.setup_data
```

3. `검사 43묶음 | 전체 5,734,190건 | 실패 0묶음`과 `준비 완료`를 확인합니다. VS Code에서 분석 노트북을 열고 커널로 이 폴더의 `.venv\Scripts\python.exe`를 선택합니다.

**복구 기준은 2026-12-29 학원 PC입니다.** [초기 준비 명령](Pipeline/setup_data.py)이 프로젝트 전용 환경과 패키지를 준비하고 EC2 마감본 75묶음을 기존 복구 코드로 읽습니다. UTC 12월 14~28일 교통, 16일부터의 기상, 17일부터의 공지와 행사·예보·기상 보완 DB 3개를 검사합니다. 기상 보완은 29일 사본까지 포함합니다. [추가 자료 복구](Storage/setup_snapshot.py)는 EC2 전용 폴더의 최초 조회 이력과 분석 당시의 표를 파일별로 대조합니다. 지도 2개, 이력 파일 1,973개, CSV 18개가 대상입니다. 최초 수신 시각과 당시 공백 판정을 보존합니다. 원천에서 누락된 관측은 그대로 남습니다.

- 중단되면 같은 명령을 다시 실행합니다. 일치하는 묶음은 다시 전송하지 않습니다. 기존 파일과 내용이 다르거나 더 최근 자료가 있으면 보존하고 중단합니다. 진행 기록은 `Data/archive/setup_data.log`에서 확인합니다. 학원 PC의 운영 로그와 PC별 계산용 색인은 복제하지 않습니다.
- 이 명령은 최초 준비용입니다. 이후에는 기존 `Pipeline.sync_archives`와 `Pipeline.sync_tms_history`로 최신분을 이어받습니다. 예약 작업과 Docker, EC2 서비스 설정은 변경하지 않습니다. 예약 작업을 등록하기 전에 기준 자료부터 대조하세요.

## PC에서 데이터를 찾는 곳

**복구한 자료는 `Data/raw`에서 엽니다.** 교통·도로 기상·공지는 UTC(협정 세계시) 수신 날짜를 선택하세요. 예를 들어 `2026-12-16` 폴더는 한국 시각 16일 오전 9시부터 17일 오전 9시 직전까지 받은 기록입니다. 행사·공휴일과 FMI 예보는 자료별 SQLite 파일 하나에 누적합니다.

```text
Data/
├── raw/                       가공 전 원본 · 검사와 분석 시작점
│   ├── ring1/YYYY-MM-DD/      관측소별 교통 원본
│   ├── road_weather/YYYY-MM-DD/  관측소별 도로 기상 원본
│   ├── road_weather_gaps/gaps.sqlite3      도로 기상 보완 이력과 최신 판정
│   ├── traffic_messages/YYYY-MM-DD/  사고·돌발상황·공사 공지
│   ├── helsinki_calendar/calendar.sqlite3  행사·장소·공휴일
│   └── fmi_forecast/forecast.sqlite3       FMI 지점별 예보 이력
├── archive/                   날짜별 압축 백업과 검증 목록
├── history/                   API로 따로 조회한 과거 이력
│   ├── tms/                   핀란드 현지 통과일별 차량 원본과 관측소 정보
│   ├── road_weather/          도로 기상 이력 조회 원본
│   └── fmi_weather/           핀란드 기상청 관측 이력
├── processed/                 과거 이력에서 만든 측정 날짜별 분석용 CSV
│   ├── tms/                   기간별 차량 파일 확보 현황과 방향별 고정 5분 집계
│   │   ├── ring1_5min.csv     실시간 수신값과 검증한 차량 이력 보완값을 구분한 분석표
│   │   └── gaps/시작일_종료일/  갱신 간격·방향별 공백 및 통과 이력 대조표
│   ├── road_weather_history/  도로 기상 중복 정리 결과
│   └── fmi_weather/           핀란드 기상청 원래 관측 시각별 표
│       └── summary/           일별 통계와 관측소별 항목·단위·갱신 간격
└── geo/                       관측소 지도
```

PC의 `C:\unreal11\Traffic`에서 PowerShell을 열고 다음 한 줄로 `Data/raw`에 있는 수집 자료를 검사합니다. 서버에 접속하거나 파일을 변경하지 않습니다.

```powershell
.\.venv\Scripts\python.exe -B -m Validation.check_raw
```

자료 종류와 날짜별로 관측소 수·기록 수·센서별 공백·형식 오류가 표시됩니다. `실패 0묶음`은 검사한 파일이 기준을 통과했다는 뜻입니다. 공백은 센서별 원천 갱신 간격이 평소 중앙값의 2배 이상인 경우로, 같은 시간에 여러 센서가 멈추면 여러 번 집계됩니다. 백업과 일치해도 수집 당시 공백은 남습니다.

| 필요할 때만 붙이는 옵션 | 확인할 범위 |
| --- | --- |
| `--date 2026-12-16` | 해당 UTC 날짜에 보관한 모든 종류 |
| `--source ring1` 또는 `--source road_weather` | 교통 또는 기상 한 종류 |
| `--source road_weather_gaps`, `--source helsinki_calendar`, `--source fmi_forecast` | 선택한 SQLite의 PC 복구본과 보관 목록을 대조합니다. 날짜 필터는 사용하지 않습니다. |
| `--sensors` | 각 관측소와 센서의 갱신 시각과 공백 내역 |
| `--at "2026-12-16 09:00:00"` | 지정한 한국 시각 직전 24시간. `--date`와 함께 쓰지 않습니다. |

예를 들어 EC2의 `Data/mqtt/road_weather/weather_1055_2026-12-16.jsonl`은 PC에서 `Data/raw/road_weather/2026-12-16/weather_1055_2026-12-16.jsonl`로 읽습니다. PC에 이전 `Data/mqtt` 사본을 만들 필요가 없습니다. 파일은 JSON 한 줄에 수신 기록 한 건을 담습니다.

### PC에서 관측소별 수신 원본 읽기

PC의 VS Code에서 [01 원본 읽기와 목차](Analysis/01_read_ring1.ipynb)를 열거나 아래 주제 하나를 바로 엽니다. 오른쪽 위 **Select Kernel → 프로젝트 .venv → Run All**로 실행합니다. 각 파일은 필요한 자료를 직접 읽습니다. 이전 노트북을 실행하거나 EC2에 접속할 필요가 없습니다. 표와 그래프는 노트북에 표시하고 원본, 백업, 보완표와 EC2 설정은 그대로 둡니다.

| 분석 노트북 | 확인할 질문 |
|---|---|
| [01 원본 읽기](Analysis/01_read_ring1.ipynb) | 원본 한 줄이 어떤 표로 바뀌고 10곳이 매일 들어왔을까? |
| [02 센서 이름과 단위](Analysis/02_sensor_catalog.ipynb) | 어떤 관측소가 어떤 센서를 보내고 단위는 무엇일까? |
| [03 방향별 5분 교통 상태](Analysis/03_traffic_5min.ipynb) | 같은 시각의 속도·교통량·속도비를 어떻게 한 행으로 만들까? |
| [04 관측소별 결측률](Analysis/04_station_gaps.ipynb) | 어느 관측소와 방향에서 어떤 값이 자주 빌까? |
| [05 날짜별·시간대별 결측률](Analysis/05_time_gaps.ipynb) | 언제 결측이 몰렸고 도착은 얼마나 늦었을까? |
| [06 수신 대기 시간 비교](Analysis/06_wait_comparison.ipynb) | 0·2·5·10·30초를 기다릴 때 어떤 구간이 달라질까? |
| [07 측정값 선택 기준](Analysis/07_selection_policy.ipynb) | 최신 행과 값이 모두 있는 행 중 무엇을 고를까? |
| [08 연속 결측](Analysis/08_gap_runs.ipynb) | 빈 구간이 몇 분 동안 연속으로 이어질까? |
| [09 차량 통과 이력 대조](Analysis/09_vehicle_history.ipynb) | 나중에 확보한 차량 기록으로 어떤 공백을 설명할 수 있을까? |
| [10 속도와 교통량 패턴](Analysis/10_traffic_patterns.ipynb) | 최근 일주일 동안 방향과 시간대에 따라 어떻게 달랐을까? |
| [11 91일 차량 통과 패턴](Analysis/11_history_patterns.ipynb) | 장기 이력의 평일과 주말에 어떤 차이가 있을까? |
| [12 도로 기상 원본](Analysis/12_read_road_weather.ipynb) | 기상 관측소 5곳의 메시지 한 건에 어떤 값이 들어올까? |
| [13 기상 센서 명세](Analysis/13_weather_sensors.ipynb) | 기상 센서 번호를 어떤 이름과 단위로 읽을까? |
| [14 기상 품질 검사](Analysis/14_weather_quality.ipynb) | 측정 간격, 수신 빈칸, 중복과 오류 상태는 어떻게 다를까? |
| [15 강수·노면·경고 코드](Analysis/15_weather_codes.ipynb) | 센서마다 숫자 0의 뜻이 어떻게 달라질까? |
| [16 기상 공백 대조](Analysis/16_weather_gaps.ipynb) | 수신이 빈 시간에 나중에 조회한 관측 기록이 있을까? |
| [17 기상 패턴](Analysis/17_weather_patterns.ipynb) | 헬싱키 시간대별 기온과 시간별 최대 강수 강도가 어떻게 달랐을까? |
| [18 관측소 위치 대응](Analysis/18_weather_traffic_mapping.ipynb) | 교통 10곳과 기상 5곳 사이 거리는 얼마이고 실제 사용 가능한 센서는 무엇일까? |
| [19 교통과 기상 비교](Analysis/19_weather_traffic_analysis.ipynb) | 교통 관측소·방향·시간대를 맞추면 강수 유무에 따라 속도가 얼마나 달랐을까? |
| [20 교통 공지 원본](Analysis/20_read_traffic_messages.ipynb) | 한 줄에서 사건 번호와 도로 주소를 어떻게 찾고 공사와 교통 공지를 어떻게 구별할까? |
| [21 사고·돌발 이력](Analysis/21_incident_history.ipynb) | 속보·수정·종료·철회를 사건별로 묶으면 어떤 차이가 보일까? |
| [22 공지 위치와 관측소](Analysis/22_incident_locations.ipynb) | 도로 101의 공지 양옆에 어느 관측소가 있고 방향은 어디까지 확인할 수 있을까? |
| [23 시점별 공지 재생](Analysis/23_incident_replay.ipynb) | 5분마다 당시 발표와 수신이 끝난 판본만 어떻게 연결할까? |
| [24 공지 전후 교통](Analysis/24_incident_traffic.ipynb) | 공지 전·중·후에 주변 관측소 양방향의 속도와 시간당 환산 교통량은 어떻게 달랐을까? |
| [25 도로 공사 원본](Analysis/25_read_road_works.ipynb) | 공사 한 판본에 여러 단계와 제한이 있으면 각각 어떻게 셀까? |
| [26 공사 이력과 제한](Analysis/26_road_work_history.ipynb) | 기간 연장·단계 변경·취소와 차로 제한·제한속도를 어떻게 구분할까? |
| [27 공사 위치와 관측소](Analysis/27_road_work_locations.ipynb) | 도로 101의 단계별 주소와 공지 좌표를 보면 어느 관측소를 비교해야 할까? |
| [28 공사 예정 시간 재생](Analysis/28_road_work_replay.ipynb) | 5분마다 그때 받은 판본과 자정을 넘는 작업 계획을 어떻게 연결할까? |
| [29 공사 전후 교통](Analysis/29_road_work_traffic.ipynb) | 비교 구간이 겹치거나 이동 평균이 경계에 걸치면 어떤 측정값을 비교할 수 있을까? |
| [30 행사·장소·달력 원본](Analysis/30_read_events.ipynb) | 행사 번호 하나에 판본과 회차가 여러 개일 때 무엇을 한 건으로 셀까? |
| [31 행사 변경과 취소](Analysis/31_event_history.ipynb) | 같은 행사 번호에서 일정 변경·취소를 언제 처음 알 수 있었을까? |
| [32 행사장과 관측소](Analysis/32_event_locations.ipynb) | 행사장과 가까운 관측소는 어디이고 어느 위치를 보류해야 할까? |
| [33 핀란드 공휴일과 현지 달력](Analysis/33_finnish_calendar.ipynb) | 자정과 서머타임을 지나도 5분 교통을 올바른 날에 연결할 수 있을까? |
| [34 행사 전후 교통 비교](Analysis/34_event_traffic.ipynb) | 인근 행사 전후와 같은 요일·시각의 비교일에 양방향 교통은 어떻게 달랐을까? |
| [35 FMI 예보 원본](Analysis/35_read_fmi_forecast.ipynb) | 압축된 응답 한 건이 어떤 지점·시각의 예보로 저장될까? |
| [36 예보 판본과 품질](Analysis/36_forecast_history.ipynb) | 새 모델과 정정본은 어떻게 다르고 28개 항목 중 어떤 값이 빌까? |
| [37 당시 예보 재생](Analysis/37_forecast_replay.ipynb) | 같은 시각을 예보한 여러 판 중 그때 쓸 수 있었던 판은 무엇일까? |
| [38 예보와 주변 기온](Analysis/38_forecast_weather.ipynb) | 몇 시간 전에 고른 기온 예보가 가까운 도로 기상 관측과 얼마나 달랐을까? |
| [39 예보와 교통 속도](Analysis/39_forecast_traffic.ipynb) | 당시 예보를 추가하면 15분·30분 뒤 양방향 속도 오차가 줄어들까? |
| [40 최근 교통 변화와 예보](Analysis/40_traffic_changes.ipynb) | 5·10·15분 전과 비교한 속도·교통량 변화와 FMI 예보가 각각 속도 예측에 얼마나 도움이 될까? |
| [41 앞뒤 관측소와 속도 예측](Analysis/41_neighbor_traffic.ipynb) | 같은 방향의 앞뒤 관측소에서 현재값과 최근 변화량을 가져오면 내 지점의 15분·30분 뒤 속도 오차가 줄어들까? |
| [42 관측소별 시차와 정체 전파 후보](Analysis/42_traffic_propagation.ipynb) | 앞쪽과 뒤쪽 중 어디서 몇 분 먼저 속도가 떨어졌을까? 이웃의 과거 변화를 추가하면 속도 예측이 더 정확해질까? |
| [43 앞 지점 저속과 조기 경보](Analysis/43_traffic_alerts.ipynb) | 앞 지점이 느려지면 바로 알릴까, 5분 더 확인할까? 뒤 지점의 저속 시작을 얼마나 미리 잡고 오경보는 얼마나 줄일까? |
| [44 관측소별 정체 발생 전 교통량과 속도 변화](Analysis/44_before_congestion.ipynb) | 저속 시작 30분 전부터 속도와 통과량은 평소 같은 요일·시각과 어떻게 달랐을까? 앞뒤 지점에서도 차이가 나타날까? |

- **01~10**은 `Data/geo/ring1_stations.geojson`과 UTC 수신일 2026년 12월 14~20일의 `Data/raw/ring1/` 원본 70개를 읽습니다. [공통 읽기](Analysis/ring1_data.py)에서 날짜와 센서 기준을, [공통 판정](Analysis/ring1_quality.py)에서 수신 마감과 결측 계산을 확인합니다. 노트북에서 함수 이름을 누르고 **F12**로 코드에 이동할 수 있습니다.
- **02**는 [Fintraffic / Digitraffic 센서 목록](https://tie.digitraffic.fi/api/tms/v1/sensors)에서 2026년 12월 23일 선별한 [번호·이름·단위·방향](Config/tms_sensors.csv)을 사용합니다. 원래 단위를 보존하고 표시할 때 시간당 대수와 확인된 백분율을 구분합니다. [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). 아래 검사표 중 `sensors.csv`가 있으면 251조합을 원본과 대조합니다.
- **09**는 추가로 헬싱키 12월 14~21일에 해당하는 `Data/history/tms/` 차량 통과 파일과 지점 정보, `Data/processed/tms/ring1_5min.csv`, `Data/processed/tms/gaps/2026-12-14_2026-12-20/`의 `hourly_check.csv`와 `lane_check.csv`를 읽습니다. 보완표와 차량 이력 준비 방법은 아래에 있습니다. 검사표가 없으면 자료를 준비한 뒤 PC 프로젝트 루트에서 `.\.venv\Scripts\python.exe -B -m Validation.check_ring1_gaps --start 2026-12-14 --end 2026-12-20`을 실행합니다.
- **11**은 PC의 91일 차량 집계표 `Data/processed/tms/2026-09-17_2026-12-16/` 아래 `traffic_5min.csv`와 `coverage.csv`, 관측소 지도를 사용합니다. 지도·원본·검사표·백업은 Git에 포함되지 않습니다. 커밋 전에는 출력에 포함된 PC 경로와 원본이 올라가지 않도록 **Clear All Outputs**로 비웁니다.
- **12~14**는 `Data/raw/road_weather/날짜/`의 관측소별 파일을 읽습니다. 13·14의 공식 센서 목록 조회에는 인터넷이 필요합니다. **15~19**는 [PC 기상 읽기](Analysis/road_weather.py)와 [고정한 기상 센서 명세](Config/road_weather_sensors.json)를 공유합니다. 명세는 [Fintraffic / Digitraffic](https://tie.digitraffic.fi/api/weather/v2/sensors)의 2026년 12월 28일 조회분에서 121종과 코드 55개를 선별해 한국어 풀이를 붙였습니다. [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
- **16**은 `Data/raw/road_weather_gaps/gaps.sqlite3`와 PC에 있는 `Data/history/road_weather/` 이력을 읽습니다. 사후 대조 후보는 원본을 채우거나 19번 비교에 사용하지 않습니다.
- **18·19**는 [위치·시간 계산](Analysis/weather_traffic.py)으로 교통과 기상의 공통 수신일을 찾습니다. `Data/geo/ring1_stations.geojson`과 `Data/geo/road_weather_stations.geojson`에서 위치를 읽습니다. 기상 지도 파일이 없으면 실행할 때 [Fintraffic의 기상 관측소 상세](https://tie.digitraffic.fi/api/weather/v2/stations/1004)를 지점별로 조회합니다. 19번은 5분 종료 후 5초까지 받은 자료를 사용합니다. 가장 가까운 기상 관측소가 다른 도로에 있으면 주변 기상으로 구분합니다.
- **20~29**는 내 PC의 [공지 분석 공통 코드](Analysis/traffic_incidents.py)로 `Data/raw/traffic_messages/날짜/`를 읽고 `Data/archive/traffic_messages/날짜/`의 검증 목록과 대조합니다. 신규 저장이 없는 날도 포함합니다. 20에서 공사를 따로 집계하고 21~24에서 사고·돌발 공지를 분석합니다. 새로 조회하거나 EC2를 변경하지 않습니다.
- **22~24**는 `Data/history/tms/stations/metadata.json`과 교통 지도로 도로 주소상 이웃 관측소를 찾습니다. **23·24**는 `Data/raw/ring1/` 전체의 지점별 공통 기간을 사용합니다. 23은 5분 정각까지 발표·수신된 공지와 교통만 재생합니다. 24는 늦게 확보한 이력도 포함해 최신 판본의 적용 기간과 전후 30분을 비교합니다. 공지의 방향 코드는 센서 방향으로 자동 변환하지 않습니다. 이 비교만으로 사고로 인한 지연이나 실제 통제 여부를 확정할 수 없습니다.

- **25~29**는 같은 공지에서 도로 공사를 읽습니다. 25는 한 줄을 직접 표로 만들고, 26부터 [공사 분석 코드](Analysis/road_works.py)로 판본·작업 단계·제한 항목을 구분합니다. 27~29는 22~24와 같은 관측소 자료를 씁니다. 28·29는 전체 5분 교통표를 읽고 시간대가 없는 요일표는 헬싱키 현지 시각으로 가정합니다. 28은 당시 발표·수신한 계획만, 29는 사후 최신판의 예정 시간과 전후 30분을 비교합니다. 실제 공사 시행과 영향 방향은 별도 확인이 필요합니다.
- **30~34**는 PC의 `Data/raw/helsinki_calendar/calendar.sqlite3`를 읽기 전용으로 엽니다. 30은 행사 한 판본에서 장소와 현지 날짜를 찾습니다. 31부터 [행사·달력 공통 코드](Analysis/event_calendar.py)를 사용합니다. 31은 변경·취소 수신 시각을, 32는 행사장과 교통 지도 10곳의 거리를 확인합니다. 33·34는 `Data/raw/ring1/` 전체 공통 기간의 양방향 교통을 읽습니다. 33은 헬싱키 현지 날짜와 공휴일·특별 전날을 대조합니다. 34는 당시 알 수 있던 일정과 사후 비교를 구분합니다. 가장 가까운 관측소 1km 이내, 24시간 이내 일정과 전후 30분은 탐색 기준입니다. 실제 접근로·방문 규모·정체 원인은 별도로 확인합니다. EC2 수집기와 예약 작업은 변경하지 않습니다.
- **35~39**는 PC의 `Data/raw/fmi_forecast/forecast.sqlite3`를 읽기 전용으로 엽니다. 35는 압축 원문 한 건을 저장된 지점·시각별 값과 대조합니다. 36부터 [예보 공통 코드](Analysis/forecast.py)를 씁니다. 36은 모든 판을 원문에서 다시 만들고 항목별 결측과 0을 구분합니다. 37은 모델 기준·결과 생성·최초 수신을 확인하고 당시의 최신 판을 고릅니다. 모르는 생성 시각은 비워 두고 실제 수신 전에는 사용하지 않습니다.
- **38**은 PC의 두 관측소 지도와 `Data/raw/road_weather/`에서 가까운 지점의 기온을 찾아 15분·1시간·6시간·24시간 전에 선택한 예보와 대조합니다. **39**는 `Data/raw/ring1/`의 양방향 5분 교통에 목표 시각과 같거나 그 뒤 첫 정시의 예보를 연결합니다. 15분·30분 뒤 속도를 같은 평가 행에서 비교하고 정시 일치 결과도 따로 봅니다. 마지막 UTC 3일은 평가용이며 모델은 저장하지 않습니다. 모두 PC에서 실행하며 EC2 설정은 변경하지 않습니다.
- **40**은 39와 같은 원본에서 10곳 양방향의 현재 속도·교통량과 5·10·15분 전 값의 차이를 구합니다. 이전 기록이 부족한 행을 따로 세고, 같은 표본에서 최근 변화량과 당시 수신한 예보의 효과를 나눠 봅니다. 마지막 UTC 3일은 평가, 직전 3일은 검증에 씁니다. 앞 번호 실행 없이 PC에서 재현할 수 있습니다.
- **41**은 `Data/raw/ring1/`의 5분 교통에 `Data/history/tms/stations/metadata.json`의 도로 주소와 센서 명세의 진행 방향을 적용합니다. 주소 수신 후 같은 시각의 이웃 자료까지 있는 행에서 자체 입력, 이웃 현재값 추가, 이웃 변화량까지 추가한 결과를 비교합니다. 양 끝은 한쪽만 사용하고 앞·뒤 각각의 효과는 양쪽이 있는 지점끼리 비교합니다. 예보 파일은 필요하지 않습니다. 주소상 이웃으로 차로 연결이나 정체 전파를 확정할 수 없습니다.
- **42**는 41과 같은 원본에서 방향별 이웃 18구간의 5분 속도 변화를 −30~+30분 시차로 비교합니다. 지점·방향별 자유 주행 속도의 70·75·80%를 탐색 기준으로 연속 저속이 나타난 순서를 대조합니다. 사후 확인한 후보와 별도로 이웃의 5~30분 전 변화량을 더해 15분·30분 뒤 속도 오차를 비교합니다. 시작 칸의 차이는 실제 정체가 이동한 시간으로 확정할 수 없습니다.
- **43**은 11의 91일 고정 5분 집계표와 PC에 저장한 차량 원본·지점 정보를 사용합니다. 방향별 18구간에서 앞 지점이 자유 주행 속도의 75% 이하로 떨어진 즉시 또는 다음 칸까지 확인한 뒤 가상 경보를 냅니다. 뒤 지점의 15분·30분 이내 저속 시작에 대한 적중률·포착률·선행 시간을 비교합니다. 과거 집계 종료 시각을 가정한 실험으로 당시 실시간 수신 지연은 반영하지 않습니다.
- **44**는 43의 91일 차량 이력과 저속 기준으로 관측소 10곳 양방향을 살펴봅니다. 직전 여섯 칸이 모두 기준을 웃돌다가 저속이 시작된 경우를 같은 지점·방향·현지 요일·시각의 비교일 3일 이상과 대조합니다. 시작 30~5분 전 속도와 유효 통과량, 최근 변화, 앞뒤 속도 차이를 봅니다. 다른 주의 기록을 함께 사용한 사후 분석입니다.

기본 기간에 01은 메시지 1,956,444건, 03은 핵심 6종 426,076건과 5분 시간표 40,320구간, 04부터는 공통 수신 범위 38,540구간을 확인합니다. 06은 측정 행의 마지막 수신을 사후에 비교하고 07은 메시지별 마감을 먼저 적용한 결과도 확인합니다. 5초는 분석용 가정입니다. 사후 차량 이력을 당시 예측 입력으로 사용하지 않습니다.

### PC에서 91일치 차량 통과 기록을 받거나 다시 검사하기

기존 설계의 13주를 기준으로 헬싱키 현지 2026년 9월 17일~12월 16일을 선택했습니다. **PC에서 직접 조회**하므로 EC2의 실시간 수집과 매일 받는 백업은 그대로 작동합니다. PC 프로젝트 루트에서 실행합니다.

1. `Pipeline/download_tms_history.py`가 `Config/stations.json`과 `Data/geo/ring1_stations.geojson`을 대조합니다. 첫 실행 때 [관측소 상세 정보](https://tie.digitraffic.fi/api/tms/v1/stations/23011)의 운영 시작일·방향·과거 번호를 `Data/history/tms/stations/metadata.json`에 저장합니다.
2. [Fintraffic의 차량 통과 파일](https://www.digitraffic.fi/en/road-traffic/lam/)은 관측소와 현지 날짜별 CSV입니다. `Storage/tms_history.py`가 실시간 번호 `23011`을 과거 번호 `11`로 연결합니다. 2026년 12월 16일은 연중 350일째라 파일명은 `lamraw_11_26_350.csv`입니다. 전날 자료는 통상 핀란드 시각 오전 8~9시에 갱신됩니다.

```powershell
.\.venv\Scripts\python.exe -B -u -m Pipeline.download_tms_history --start 2026-09-17 --end 2026-12-16
```

`Data/history/tms/2026-12-16/23011/`의 `.csv.gz`는 압축을 풀면 내려받은 CSV와 바이트 단위로 같습니다. `manifest.json`에 주소, UTC 확보 시각, 행 수, 크기와 원본의 SHA-256 내용 비교값을 남깁니다. 각 통과 기록은 원본 파일명·내용 비교값·1부터 세는 줄 번호로 추적합니다. 같은 기간을 다시 실행하면 검증된 파일은 재사용하고 빠진 파일만 재요청합니다. 기존 파일이 손상됐을 때는 자동으로 덮어쓰지 않습니다.

3. 첫 명령으로 PC 원본만 다시 검사합니다. 두 번째 명령은 확보한 파일을 하루·관측소 하나씩 읽어 `Data/processed/tms/2026-09-17_2026-12-16/`에 두 표를 만듭니다. 두 명령 모두 네트워크를 사용하지 않습니다.

```powershell
.\.venv\Scripts\python.exe -B -u -m Pipeline.download_tms_history --start 2026-09-17 --end 2026-12-16 --verify-only
.\.venv\Scripts\python.exe -B -u -m Pipeline.prepare_tms_history --start 2026-09-17 --end 2026-12-16
```

- `coverage.csv`에서 `before_start`는 관측소 운영 전, `missing_file`은 운영 기간 중 미확보입니다. 누락이 있으면 종료 코드 1로 알리고 집계표에는 미확보 상태를 남깁니다. 파일 검증 오류가 나면 집계를 중단하고 이전 결과를 보존합니다.
- `traffic_5min.csv`는 관측소·방향·UTC 시작 시각당 한 행입니다. `raw_count`는 해당 시간·방향에 배정된 원본 건수, `valid_vehicle_count`는 오류 표시와 범위 검사를 통과한 검지 수, `mean_speed_kmh`는 유효 속도의 산술평균입니다. 같은 차량의 다른 지점 통과는 별도 검지입니다. 실시간 이동 5분 값과 구분하고 시간당 환산 교통량으로 더하지 않습니다.
- `status=ok`만 유효한 평균입니다. `no_record`는 무기록, `excluded_only`는 모두 제외, `ambiguous_time`은 서머타임 종료로 두 번 나타나는 현지 시각입니다. 빈 평균을 0으로 채우지 않습니다. 원본 7열은 문서의 소수 초 범위와 다른 값이 있어 원본 그대로 두고 시·분만으로 5분을 나눕니다.
- 오전 8시 예측 입력에는 07:55 이상 08:00 미만처럼 종료된 구간만 씁니다. `window_end_utc`는 집계 종료 시각입니다. 이 과거 파일은 나중에 확보한 자료이므로 그날의 실시간 도착을 증명하지 않습니다.

출처는 [Fintraffic / Digitraffic](https://www.digitraffic.fi/en/terms-of-service/)이며 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)으로 제공됩니다. 원본을 무손실 압축했고 두 분석표는 시간 변환·품질 검사·집계를 거쳐 생성했습니다.

### 교통 원본을 복구할 수 있는지, 실시간 공백을 얼마나 설명할 수 있는지 확인하기

PC PowerShell에서 실행합니다. 서버와 통신하지 않습니다. 기본 범위는 PC에 있는 첫날부터 마지막 날까지입니다. 기간을 줄이려면 UTC 수신일 기준 `--start YYYY-MM-DD --end YYYY-MM-DD`를 함께 붙입니다.

```powershell
.\.venv\Scripts\python.exe -B -m Validation.check_ring1_gaps --verify-archives
```

1. `Validation/check_ring1_gaps.py`의 `collect_updates`는 지도, 관측소 정보, 마감 파일을 대조합니다. `--verify-archives`를 붙이면 날짜별 백업을 임시 폴더에 풀고 파일 명칭·크기·행 수·SHA-256을 대조합니다. 저장됐던 수신 기록까지 복구할 수 있습니다. 손상되거나 사라진 PC 원본은 덮어쓰지 않습니다.
2. `sensor_report`는 관측소와 센서별로 서로 다른 원천 시각을 정렬합니다. 갱신 간격이 평소 중앙값의 2배 이상이면 경고합니다. 차로별 발행 조건도 다르므로 이 수치를 유실 메시지 수로 해석하지 않습니다.
3. `direction_report`는 모든 지점이 수신을 시작한 뒤부터 공통으로 확인 가능한 마지막 온전한 UTC 5분까지 살핍니다. [Fintraffic 센서 명세](https://www.digitraffic.fi/en/road-traffic/lam/)에서 방향 1의 속도·환산량은 5122·5116, 방향 2는 5125·5119입니다. 5분 안에 두 값의 원천 시각이 한 번이라도 일치하면 해당 조합을 확보한 것입니다. 0은 유효하고 null, 보관 메시지, 같은 시각의 충돌값은 비교에서 제외합니다. 이 검사는 두 값을 묶을 수 있는지를 확인하며 무수신 원인까지 판정하지 않습니다.
4. `read_passages`는 같은 UTC 구간을 헬싱키 현지 통과일로 바꾸고 `Pipeline/prepare_tms_history.py`의 필터를 재사용합니다. 일별 차량 파일에서 다시 센 차량 수와 평균속도는 **고정 5분 구간**의 값입니다. MQTT의 **최근 5분 이동 구간** 메시지와 구별합니다. 파일이 없으면 `missing_file`, 통과 기록이 없으면 `no_record`로 남기며 임의로 0을 채우지 않습니다. 추후 확보한 이력을 과거 시점의 실시간 예측 입력으로 사용하지 않습니다.
5. `hourly_report`는 12개 고정 5분 구간이 모두 유효하고 MQTT의 고정 1시간 집계에 상충하는 값이 없을 때 같은 방향과 시각을 대조합니다. 반복 전송된 5054·5055를 한 번만 세고, 5056·5057과 비교할 속도는 각 구간의 유효 차량 수로 가중합니다. 차로 번호 하나를 제외했을 때 평균 절대 오차가 줄면 해당 방향에 검토 표시를 붙입니다. 실제 차로를 제외하거나 원본을 변경하지 않습니다.

같은 기간을 다시 실행하면 `Data/processed/tms/gaps/시작일_종료일/`의 분석표 5개만 갱신합니다.

| 파일 | 먼저 볼 내용 |
| --- | --- |
| `sensors.csv` | 센서별 수신 건수, 평소 간격, 최장 공백, 5분 동안 원천 갱신이 없던 구간 수 |
| `intervals.csv` | 긴 간격의 양쪽 원천 시각과 경과 초 |
| `direction_gaps.csv` | 방향별 빈 조합과 원인, 통과 자료 확보 상태, 고정 구간 재계산값, CSV 실제 확보 시각 |
| `hourly_check.csv` | 같은 1시간에 대한 MQTT와 CSV의 차량 수·속도 비교 |
| `lane_check.csv` | 전체 차로와 한 차로를 뺀 경우의 시간당 차량 수 평균 절대 오차 |

`assessment`의 `fixed_only`는 고정 구간 분석용, `review_lanes`는 차로 범위 확인 필요, `no_hourly_check`는 비교 가능한 1시간 자료 없음, `unavailable`은 계산 불가입니다. 위 5개 진단표는 지정한 기간을 직접 검사할 때 만듭니다. 자동 보완은 아래 분석표만 갱신하며 MQTT 원본에 행을 추가하지 않습니다.

### 매일 차량 통과 이력으로 5분 공백 보완하기

PC에서 **[Data/processed/tms/ring1_5min.csv](Data/processed/tms/ring1_5min.csv)**를 엽니다. 한 행은 관측소 한 곳의 한 방향과 5분 구간입니다. `station_id`, `direction`, `start_utc`로 행을 찾습니다. `end_utc`는 포함하지 않습니다. 평균속도는 `mean_speed_kmh`(km/h)로 읽고, 비교할 때는 `source`로 출처를 구분합니다.

| `source` | 선택 기준 | 교통량 |
| --- | --- | --- |
| `mqtt` | 같은 측정 시각에 받은 이동 5분 속도와 교통량 중 마지막 완전한 한 쌍입니다. 실제 0도 유지합니다. | `mqtt_flow_vph`는 시간당 환산량(대/시간)입니다. |
| `tms_fixed` | 실시간 쌍이 없고 `csv_status=ok`, `assessment=fixed_only`인 구간입니다. 오류 차량을 제외한 통과 기록으로 고정 5분 평균을 냅니다. | `fixed_vehicle_count`는 5분간 유효 차량 수(대)입니다. |
| `missing` | 파일 미확보, 무기록, 차로 범위 검토, 시각 중복 등으로 판단을 보류합니다. | 값은 비워 둡니다. |

예를 들어 23011번 방향 1의 UTC 2026-12-14 22:30~22:35에는 실시간 쌍이 없었습니다. 헬싱키 15일 00:30~00:35에 통과한 20대의 평균은 53.95 km/h입니다. 이 파일을 받은 시각은 UTC 17일 08:31이므로 14일 당시 예측에 쓸 수 없습니다. `measured_at`은 실시간 센서의 측정 시각, `received_at`은 실시간 한 쌍을 모두 받았거나 통과 파일을 확보한 시각, `calculated_at`은 해당 분석표 구간을 계산한 시각입니다. 실시간 예측에는 당시까지 수신한 원본만 사용합니다.

1. 이 PC의 Windows 작업 `Traffic-TMS-History-Sync`가 매일 **한국 시각 오후 4시 30분**과 로그인 2분 뒤에 `Pipeline.sync_tms_history`를 실행합니다. 로그인한 사용자 권한으로 동작합니다. PC가 꺼져 있거나 로그아웃한 동안 빠진 날짜는 다음 실행에서 따라잡습니다. 기존 오전 9시 30분의 `Traffic-Archive-Sync`는 그대로 운영합니다. 다른 PC에 저장소만 복제하면 예약은 등록되지 않습니다.
2. 첫 교통 원본 날짜부터 직전 오후 4시 30분 회차의 헬싱키 전날까지 운영 중인 모든 지점의 누락 파일만 받습니다. `Data/history/tms/현지 날짜/관측소 번호/`에 검증한 압축 파일과 수신 시각을 보존합니다. 먼저 받은 파일은 먼저 반영합니다. 공개 지연이나 통신 실패가 있으면 종료 코드 1을 남기고 30분 간격으로 최대 두 번 더 시도합니다. 미확보 파일은 이후 회차에서도 다시 확인합니다.
3. 보완표는 공통 수신 범위를 7일씩 나누고 앞뒤 하루까지 읽어 자정 경계와 방향별 고정 1시간 대수를 대조합니다. `ring1_5min.index.json`은 입력 파일 상태와 출력 내용 비교값이 같은 부분을 재사용하는 색인입니다. 원본 파손 등으로 계산에 실패하면 이전 표를 유지합니다. 분석 규칙을 바꾼 뒤에는 `--rebuild`로 다시 계산합니다.

PC 프로젝트 루트의 PowerShell에서 첫 두 명령은 다음 예약과 최근 결과를 확인합니다. `LastTaskResult`가 0이면 정상 종료입니다. 세 번째는 외부 접속 없이 전 기간을 다시 계산하고, 마지막은 임시 자료로 보완 규칙을 검사합니다.

```powershell
Get-ScheduledTaskInfo -TaskName 'Traffic-TMS-History-Sync' | Format-List LastRunTime,LastTaskResult,NextRunTime
Get-Content -LiteralPath '.\Data\history\tms\sync.log' -Encoding UTF8 -Tail 10
.\.venv\Scripts\python.exe -B -m Pipeline.sync_tms_history --offline --rebuild
.\.venv\Scripts\python.exe -B -m unittest Validation.test_tms_sync
```

2026-12-22 최초 적용 때 UTC 수신일 14~21일의 공통 44,300구간 중 실시간 42,836개와 이력 보완 1,019개를 확인했습니다. 남은 445개는 파일 미확보 413개, 무기록 2개, 차로 검토 30개였습니다. 이후 수치는 실행 기록에서 확인합니다.

### 12월 14·15일 기상 이력 보기

PC의 `Data/processed`에서 CSV를 엽니다. 파일 날짜는 UTC 측정일입니다. PC 프로젝트 루트의 PowerShell에서 아래 명령을 실행하면 같은 이틀의 표를 다시 만들 수 있습니다. EC2 수집기나 자동 백업 일정에 연결된 작업은 없습니다.

```powershell
.\.venv\Scripts\python.exe -B -m Pipeline.prepare_road_weather_history
.\.venv\Scripts\python.exe -B -m Pipeline.download_fmi_weather_history
```

- 도로 기상은 `Data/history/road_weather`의 관측소·센서·측정 시각이 같은 기록 중 최초 조회분을 남깁니다. 측정값이 충돌하면 중단합니다. 14일은 원본이 없어 파일을 만들지 않습니다. 15일은 06:32:28 UTC부터 5곳의 79,472건을 확인했습니다.
- 핀란드 기상청(FMI)의 [일반 기상 관측](https://en.ilmatieteenlaitos.fi/open-data-manual-wfs-examples-and-guidelines)은 Kehä I 주변 4곳에서 12월 14·15일에 값이 확인된 항목을 수집합니다. [FMI CC BY 4.0](https://en.ilmatieteenlaitos.fi/open-data-licence) 자료이며 도로 노면 실측과 구분합니다. `Data/history/fmi_weather`에 응답과 조회 시각을 저장하고 동일 요청에 재사용합니다. 기존 시간별 조회본은 `initial_hourly`에 보존했습니다.
- `Data/processed/fmi_weather/YYYY-MM-DD.csv`는 관측소와 측정 시각별로 한 행입니다. 관측·시간 자료 58항목을 원래 간격으로 보존합니다. 일부 구름·일사량은 1분, 기온·풍속은 10분, 시간 강수량은 1시간 간격입니다. 빈칸은 해당 시각에 값이 없다는 뜻이며 실제 0은 숫자로 남깁니다.
- 같은 폴더의 `summary/coverage.csv`에는 관측소별 항목명·단위·간격(초)·날짜별 값 개수가 있습니다. `summary/daily.csv`는 일별 통계 10항목을 따로 담습니다. 일별 자료의 자정 표시는 날짜를 나타내므로 그 시각에 이미 알았던 값으로 취급하지 않습니다. `Config/fmi_weather_fields.csv`는 이 지역과 날짜에서 값이 확인된 FMI 항목 번호 목록입니다. 지역이나 기간을 확장하면 공개 항목 목록과 다시 대조합니다.

## 수집·저장 구조

PC의 리팩터링 버전은 교통과 기상을 별도 서비스로 실행합니다. EC2의 기존 수집기는 계속 운영 중이며 PC 변경은 자동 배포되지 않습니다.

| 기능 | 코드 위치 |
| --- | --- |
| 지점 목록 | `Config/stations.json`에 교통 ID와 기상 지점 ID·이름을 적습니다. |
| 자료 규격 | `Config/settings.py`에서 토픽·필드·파일 이름을 정의하고 교통 지도와 설정을 대조합니다. |
| 실시간 수신 | `Collector/collect_ring1.py`와 `Collector/collect_road_weather.py`가 각각 `Collector/mqtt_client.py`를 사용합니다. 기상 연결의 `weather-v2/status` 알림은 수신 여부만 기록하고 관측 파일에서 제외합니다. |
| 한 번 조회 | `Collector/api_client.py`에서 요청하고 `Pipeline/`의 각 명령이 응답을 해석합니다. |
| 저장·보관 | `Storage/writer.py`가 원본을 한 줄씩 기록합니다. `Storage/archive.py`가 압축·검증·복구를 맡고 `Storage/sync.py`가 EC2 압축본과 교통 원본을 PC로 전송합니다. |
| 점검 | PC의 `Validation/check_raw.py`가 교통·기상·공지와 SQLite 복구본 3개를 검사합니다. `Validation/check_ring1_gaps.py`는 교통 분석 공백과 차량 기록을 대조합니다. EC2 기상 수집기의 `--check`는 실시간 수집 폴더의 최근 15분을 읽습니다. |
| 교통 공지 | `Collector/collect_traffic_messages.py`에서 공사·교통 공지를 함께 받고 `Storage/traffic_messages.py`에서 두 경로의 같은 버전을 한 번만 저장합니다. |
| 행사·공휴일 | `Collector/linked_events.py`가 공개 목록의 페이지를 읽고 `Pipeline/collect_calendar.py`가 범위와 갱신 순서를 정합니다. `Storage/calendar_history.py`가 판본과 최초 수신 시각을 기록합니다. |
| FMI 예보 | `Collector/fmi_forecast.py`가 모델 목록과 지점별 값을 조회합니다. `Storage/forecast_history.py`가 저장과 원본 복구를 맡고 `Pipeline/collect_fmi_forecast.py`가 수집·검사를 실행합니다. |
| 운영 | `Infra/systemd/`에는 상시 수집기 세 개와 행사·달력 갱신, FMI 예보 수집, 마감 압축용 서비스·타이머가 있습니다. EC2의 `Pipeline.archive_daily`와 PC의 `Pipeline.sync_archives`는 `Config/settings.py`의 `ARCHIVE_START`를 공유합니다. 공지 판정은 `Storage/message_archive.py`가 담당합니다. 두 작업 모두 원본을 보존합니다. |

### EC2의 FMI 일기예보

Kehä I 교통 관측소 10곳의 지도 좌표에서 [FMI HARMONIE 지상 예보](https://en.ilmatieteenlaitos.fi/open-data-manual-forecast-models)를 받습니다. 핀란드 기상청의 [CC BY 4.0 자료](https://en.ilmatieteenlaitos.fi/open-data-licence)입니다. 격자 모델을 지점 좌표로 조회한 값입니다. 별도로 수집한 핀란드 기상청의 과거 관측, 도로 기상 관측소 5곳의 노면 실측과 구분합니다.

1. EC2의 `traffic-fmi-forecast.timer`가 매시 25분과 55분에 실행합니다. 30분은 새 예보를 확인하는 주기이고, 예보 대상 시각은 1시간 간격입니다. `Config/stations.json`은 현재 서버의 `~/traffic-tools/Config/stations.json`을 가리킵니다. 지도와 지점 번호가 일치하는지 검사합니다.
2. FMI의 WFS 공간 정보 서비스에서 제공 중인 모델 실행 시각과 예보 범위를 확인합니다. [시계열 API](https://github.com/fmidev/smartmet-plugin-timeseries/blob/master/docs/Using-the-Timeseries-API.md)의 `origintime`에 각 실행 시각을 지정하고 28개 항목을 받습니다. 2026년 12월 17일 첫 수집 당시 00시와 03시 UTC 기준 두 판을 받았습니다. 과거 기간을 조회하는 것만으로 당시 발표본을 복원할 수는 없습니다.
3. EC2의 `~/traffic/Data/history/fmi_forecast/forecast.sqlite3`에 압축한 원문과 요청 주소(`forecast_runs`), 지점·시각별 값(`forecast_values`)을 함께 저장합니다. 같은 모델 시각과 내용의 재수신은 건너뜁니다. 정정본은 보존합니다. PC 자동 백업에서 `Data/raw/fmi_forecast/forecast.sqlite3`로 복구합니다.
4. 분석용 `forecasts` 뷰에서 `origin_at`은 모델 기준, `result_at`은 지점 예보 결과 생성, `received_at`은 해당 판본 최초 수신, `valid_at`은 예보 대상 시각입니다. 모두 UTC입니다. 결과 생성 시각을 확인할 수 없으면 비워 둡니다. 예측 기준 시각까지 받은 판본 중 결과 생성 시각이 기준 이후인 것은 제외하고, 모델 기준과 수신 시각이 최신인 순으로 고릅니다. 이후에 받은 정정본을 소급하지 않습니다.
5. `readings`의 `Temperature`는 기온(°C), `Precipitation1h`는 시간 강수량(mm/h), `WindSpeedMS`는 풍속(m/s), `Visibility`는 시정(m)입니다. `PrecipitationAmount`는 누적값이므로 시간별로 합산하지 않습니다. 수신하지 못한 값은 `null`로 둡니다.

PC의 PowerShell에서 `.\.venv\Scripts\python.exe -B -m Pipeline.collect_fmi_forecast --check-config`로 지점 설정만 확인할 수 있습니다. 아래는 EC2의 SSH 터미널에서 실행합니다.

```bash
cd ~/traffic
systemctl list-timers traffic-fmi-forecast.timer --no-pager
systemctl show traffic-fmi-forecast.service -p Result -p ExecMainStatus -p ActiveState
journalctl -u traffic-fmi-forecast.service -n 12 --no-pager
.venv/bin/python -B -m Pipeline.collect_fmi_forecast --check
```

타이머는 다음 예약을 기다리고, 수집 서비스는 `Result=success`, `ExecMainStatus=0`으로 종료됩니다. `--check`는 최근 두 판을 원문에서 다시 만들어 대조합니다. 모든 판본을 확인하려면 `--check --all`을 사용합니다. 수동으로 한 번 갱신할 때는 `sudo systemctl start traffic-fmi-forecast.service`를 사용합니다.

#### 예측 시점에 어떤 예보를 알 수 있었나

헬싱키 현지 2026년 12월 17일 10시의 예보를 조회하는 예입니다. 아래 SQL은 SQLite의 `forecasts` 뷰에서 관측소마다 한 행을 고릅니다. 첫 수신은 헬싱키 시각 09시 50분 56초였습니다. 판단 시각을 09시 45분으로 두면 0곳, 09시 51분으로 두면 10곳이 조회됐습니다. 같은 대상 시각의 예보 두 판을 평균 내지 않습니다.

```sql
-- 비교 시각은 모두 DB와 같은 UTC로 입력한다.
WITH cutoff AS (
    SELECT '2026-12-17T07:51:00+00:00' AS decision_at,
           '2026-12-17T08:00:00+00:00' AS target_at
), known AS (
    SELECT forecasts.*,
           ROW_NUMBER() OVER (
               PARTITION BY station_id ORDER BY origin_at DESC, received_at DESC
           ) AS newest
    FROM forecasts CROSS JOIN cutoff
    WHERE valid_at = target_at AND origin_at <= decision_at
      AND (result_at IS NULL OR result_at <= decision_at)
      AND received_at <= decision_at
)
SELECT station_id, origin_at, received_at, valid_at,
       json_extract(readings, '$.Temperature') AS temperature_c
FROM known WHERE newest = 1 ORDER BY station_id;
```

### EC2 헬싱키 행사와 핀란드 달력

- [헬싱키시 Linked Events](https://api.hel.fi/linkedevents/v1/event/)에서 헬싱키 현지 2026년 12월 14일 0시 이후와 겹치는 일반 행사·강좌·자원봉사를 조회합니다. 종료일 상한은 없습니다. 장기 행사, 반복 일정의 대표 항목과 개별 회차, 취소가 포함될 수 있습니다. 공개 일정만으로 개최·참석 인원을 확정할 수 없습니다. [데이터 이용 조건](https://api.hel.fi/linkedevents/v1/)은 기본 CC BY 4.0이며 별도 제한이 붙은 사진은 사용하지 않습니다.
- `holidays`로 핀란드 현지 날짜를 다음 해 말까지 계산합니다. [헬싱키대 달력 안내](https://almanakka.helsinki.fi/en/flag-days-and-holidays)에 따라 성탄 전날과 한여름 축제 전날은 `special_eve`로 구분합니다.
- EC2의 `~/traffic/Data/history/helsinki_calendar/calendar.sqlite3`에서 `history`는 자료 종류·ID·내용 비교값별 최초 수신본, `latest`는 ID별 마지막으로 저장한 판본, `progress`는 끝까지 성공한 조회의 시작 시각입니다. 수신 시각은 UTC입니다. 처음 수집하기 전에 있었던 모든 변경을 복원할 수는 없습니다. 예측에는 기준 시각까지 공개되고 실제 수신한 판본만 사용합니다.
- `traffic-calendar.timer`가 한국 시각 03:45, 09:45, 15:45, 21:45에 `traffic-calendar.service`를 실행합니다. 마지막 성공 기준보다 한 시간 앞에서 변경분을 다시 읽고, 장소는 매번 전체 조회합니다. 첫 실행과 마지막 전체 조회 후 7일이 지난 실행은 행사 전체도 조회합니다. 같은 내용은 다시 저장하지 않습니다. PC 자동 백업에서 `Data/raw/helsinki_calendar/calendar.sqlite3`로 복구합니다.
- 조회 중 공개 목록이 줄면 항목이 앞 페이지로 이동할 수 있습니다. 해당 경계를 다시 읽고 전체 조회에서 고유 ID가 예상보다 적으면 성공 기준 시각을 갱신하지 않습니다. 반복 행사의 하위 회차 순서만 달라진 경우에는 같은 판본으로 봅니다. 원천 수정 시각이 바뀐 판본은 이력에 남기므로 행사 수는 `latest`를 기준으로 셉니다.
- 현재 장소 목록에서 찾지 못한 참조는 행사 상세의 `include=location`으로 보완합니다. `deleted`나 `replaced_by`가 붙은 곳은 과거 참조입니다. 현재 진입로를 판단하기 전에 실제 위치를 다시 확인하세요. `--check`에 표시되는 미연결 수는 장소 ID와 연결할 수 없는 행사 수입니다.

EC2에 SSH로 접속한 뒤 아래 명령으로 확인합니다. 타이머는 `enabled`와 `active (waiting)`, 작업 종료 후 서비스는 `Result=success`, `ExecMainStatus=0`, `inactive`가 정상입니다. `--check`는 데이터베이스의 기본 무결성·저장 건수와 마지막 완료 기준을 읽습니다.

```bash
cd ~/traffic
systemctl is-enabled traffic-calendar.timer
systemctl list-timers traffic-calendar.timer --no-pager
systemctl show traffic-calendar.service -p ActiveState -p Result -p ExecMainStatus
journalctl -u traffic-calendar.service -n 15 --no-pager
.venv/bin/python -B -m Pipeline.collect_calendar --check
```

예약 시간을 기다리지 않고 한 번 갱신할 때는 EC2에서 `sudo systemctl start --no-block traffic-calendar.service`를 사용합니다. 요청 직후에는 수집 중일 수 있으므로 위 로그의 `수집 완료`와 종료 상태를 확인합니다. 동일 서비스가 이미 실행 중이면 두 번째 프로세스가 생기지 않습니다.

### EC2 사고·돌발상황·도로 공사

EC2에서 [Fintraffic 교통 공지](https://www.digitraffic.fi/en/road-traffic/)를 수집합니다. UTC 2026-12-14부터 조회 시각까지 적용되는 사건을 헬싱키 주변(경도 24.6~25.3, 위도 60.1~60.36)에서 찾습니다. 더 일찍 발표된 장기 공사의 이전 공지도 포함될 수 있습니다. 공지별 이력에 없는 중간 버전은 복원할 수 없습니다.

- `Config/settings.py`의 `MESSAGE_TYPES`, `MESSAGE_AREA`, `MESSAGE_ROADS`가 대상입니다. MQTT에서는 영역과 겹치는 공지, 도로 101, 이미 확인한 사건과 위치 미확인 공지를 후보로 남깁니다. 실제 도로·진행 방향·유효시간은 분석 시 대조합니다.
- `Data/history/traffic_messages/`에는 API 조회분, `Data/mqtt/traffic_messages/`에는 MQTT 수신분이 있습니다. 각 버전은 처음 저장한 한 경로의 `messages_YYYY-MM-DD.jsonl`에만 있습니다. 파일명은 UTC 수신 날짜입니다. 사건 번호·버전·버전 발표 시각을 두 경로에서 함께 대조합니다. 서비스 재시작 시 원본을 읽어 중복을 방지하므로 원본을 임의로 지우지 않습니다.
- `received_at`은 실제 확보 시각이고 `origin`은 주소 또는 토픽입니다. `feature.properties`에 발표·수정 시각, `announcements`에 적용 기간과 도로 주소가 있습니다. 과거에 소급 조회한 공지를 당시 실시간으로 받았다고 가정하지 않습니다.
- 서비스 시작 시 MQTT 공지 두 종류와 `traffic-message-v3/status` 상태 알림을 구독하고 API를 보완 조회합니다. 공지가 뜸할 때도 상태 알림을 받아 연결을 유지하며, 이 알림은 사건으로 저장하지 않습니다. API 작업이 끝나면 30분 뒤 다시 조회합니다. `Data/history/traffic_messages/last_success.txt`는 마지막 성공 요청의 종료 기준 시각입니다. 다음 조회는 그 전날 UTC 자정부터 겹치게 시작합니다. 새 사건이 없으면 원본 파일 수와 줄 수는 늘지 않을 수 있습니다.

EC2의 프로젝트 폴더에서 실행 상태와 저장 무결성을 확인합니다. 검사 명령은 API를 호출하지 않습니다.

```bash
cd /home/ubuntu/traffic
systemctl is-enabled traffic-messages.service
systemctl is-active traffic-messages.service
sudo journalctl -u traffic-messages.service -n 20 --no-pager
.venv/bin/python -B -m Collector.collect_traffic_messages --verify
```

`enabled`, `active`, `MQTT 구독 승인 2`, 최근 `API 완료`와 `저장 검사 통과`를 확인합니다. 서비스가 실행 중이면 `--once`와 다른 `--live`는 중복 쓰기를 막기 위해 종료 코드 75로 끝납니다. PC에서 `--check`는 임시 폴더만 사용합니다.

```powershell
.\.venv\Scripts\python.exe -B -u -m Collector.collect_traffic_messages --check --since 2026-12-14
```

새 EC2에 배포할 때는 `Config/settings.py`, `Collector/api_client.py`, `Collector/collect_traffic_messages.py`, `Storage/traffic_messages.py`, `Infra/systemd/traffic-messages.service`를 같은 상대 경로로 준비합니다. 일회성 이력 수집은 서비스 등록 전에만 진행합니다.

```bash
cd /home/ubuntu/traffic
.venv/bin/python -B -u -m Collector.collect_traffic_messages --once --since 2026-12-14
systemd-analyze verify "$PWD/Infra/systemd/traffic-messages.service"
sudo install -m 644 Infra/systemd/traffic-messages.service /etc/systemd/system/traffic-messages.service
sudo systemctl daemon-reload
sudo systemctl enable --now traffic-messages.service
```

운영 중 공지 수집만 중단하거나 재개할 때는 `sudo systemctl stop traffic-messages` 또는 `sudo systemctl start traffic-messages`를 사용합니다. 서버의 기존 관측소 수집기와 압축 타이머는 그대로 둡니다. [Fintraffic / digitraffic.fi](https://www.digitraffic.fi/en/terms-of-service/) 공지 데이터의 이용 조건은 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)입니다.

### 매일 백업이 진행되는 순서

1. **EC2에서 한국 시각 오전 9시 15분**에 `traffic-archive.timer`가 전날까지 마감된 UTC 자료를 처리합니다. `Data/archive_state`에 기록한 파일 상태가 같으면 건너뜁니다. 실패한 날은 다음 실행에서 다시 확인합니다.
2. **이 PC에서 로그인할 때와 오전 9시 30분**에 Windows 작업 `Traffic-Archive-Sync`가 실행됩니다. 9시 30분부터 전날 자료가 대상에 포함됩니다. 교통·기상은 UTC 2026-12-16, 공지는 UTC 2026-12-17부터 관리합니다. 저장소를 복제한 다른 PC에는 작업과 SSH 접속 설정이 자동으로 등록되지 않습니다.
3. PC는 `Data/archive`에 없는 묶음만 내려받습니다. 압축본이 있고 원본 날짜 폴더가 없으면 `Data/raw`에 다시 풉니다. 기존 원본 폴더에서 파일이 일부 빠졌거나 크기가 다르면 원본을 보존하고 오류를 기록합니다. 같은 크기의 내용 변경까지 대조할 때는 `Validation.check_raw`를 사용합니다.

#### 도로 기상 보완 DB의 전체 사본과 복구

기상 검사와 백업은 서로 다른 작업입니다. 다음 순서대로 코드를 읽으면 한 기록이 어떻게 PC로 이동하는지 확인할 수 있습니다.

1. EC2 `~/traffic/Pipeline/check_weather_gaps.py`가 매시 10분·40분에 실시간 수신 내역과 도로 기상 이력을 비교합니다. `Data/history/road_weather/gaps.sqlite3`의 `gaps` 표는 관측소·센서·측정 시각을 한 키로 사용합니다. `api_only`는 API에서만 확인한 후보입니다. 같은 측정이 뒤늦게 MQTT에서 확인되면 기존 행이 `matched`로 바뀔 수 있습니다. 값이 충돌하거나 대응이 불확실한 `review`는 자동으로 사용하지 않습니다. 최초 검토 대상은 로그에만 남을 수 있습니다. `fetched`는 API에서 실제로 확보한 시각입니다.
2. EC2 `~/traffic-tools/Config/settings.py`가 `road_weather_gaps`를 등록하고 `Storage/sqlite_archive.py`의 `archive_gap_snapshot`이 SQLite 온라인 백업으로 전체 사본을 만듭니다. 한국 시각 오전 9시 15분에 `Data/archive/road_weather_gaps/YYYY-MM-DD/`로 저장합니다. 이 날짜는 **UTC 사본 생성일**이며 센서 측정일과 다를 수 있습니다. 같은 날 다시 실행하면 이전 사본을 검증해 재사용합니다. 그 뒤의 변경은 다음 사본에 반영됩니다. 누락된 날짜의 과거 상태를 임의로 재현하지 않습니다.
3. PC의 기존 `Traffic-Archive-Sync`가 `Pipeline.sync_archives`를 실행합니다. `Storage/sqlite_sync.py`의 `gap_bundles`가 빠진 날짜만 내려받습니다. `restore_database`는 DB의 모든 열과 구조를 비교합니다. 행 수가 같아도 상태가 바뀌면 검증된 최신 사본으로 교체합니다. 이전 백업과 일치하지 않는 PC 파일은 보존하고 중단합니다.
4. 분석할 때는 `Data/raw/road_weather_gaps/gaps.sqlite3`를 읽습니다. MQTT 원본과 이력을 단순 합산하지 않습니다. 보완값을 쓰기 전 상태·측정 시각·조회 시각을 확인하세요.

PC PowerShell에서 아래 첫 명령은 모든 자료의 동기화를 실행하고 두 번째 명령은 보완 DB만 검사합니다.

```powershell
.\.venv\Scripts\python.exe -B -m Pipeline.sync_archives
.\.venv\Scripts\python.exe -B -m Validation.check_raw --source road_weather_gaps
```

#### 행사·공휴일과 FMI 예보의 SQLite 백업

같은 EC2 마감 타이머와 Windows 작업을 사용합니다. EC2 수집기의 운영 DB는 `~/traffic/Data/history`, 마감 명령은 `~/traffic-tools`에 있습니다. 두 자료의 파일명은 `Config/settings.py`의 `DATABASE_FILES`에서 관리합니다.

1. `Storage/sqlite_archive.py`가 [SQLite 온라인 백업](https://www.sqlite.org/backup.html)으로 일관된 임시 사본을 만듭니다. 최초 1회는 전체를 `Data/archive/<자료 종류>/initial/`에 압축합니다. 최초 사본은 UTC 당일의 마감 완료를 뜻하지 않습니다.
2. 다음 마감부터 `YYYY-MM-DD/`에는 UTC 마감일까지 새로 들어온 행만 넣습니다. 행사는 `sequence` 이후 이력과 조회 진행 상태, 예보는 `run_id` 이후 판본과 연결된 지점 값을 함께 보관합니다. 기준은 EC2 수신일입니다. 일정 날짜나 예보 대상 시각이 미래여도 이미 수신했으면 포함됩니다.
3. 각 폴더의 `raw.tar.gz`와 `manifest.json`은 한 쌍입니다. 압축을 다시 풀어 파일 크기·SHA-256·행 내용을 검사합니다. 4판 검증 목록에는 이전 목록의 해시와 복구 후 기대하는 누적 행 수·내용 비교값을 기록합니다. 추가 행이 없는 날도 확인한 내용을 남깁니다. 수집기 자체의 정상 동작은 별도로 확인합니다.
4. `Storage/sqlite_sync.py`는 PC에 없는 묶음만 받아 날짜순으로 반영합니다. DB가 있으면 일치하는 마지막 지점부터 이어 갑니다. 한 날짜의 변경을 모두 검증해야 확정합니다. 실패하면 해당 날짜를 반영하기 전으로 되돌립니다. 과거 행이나 스키마가 바뀌면 임의로 덮어쓰지 않습니다.

**보존 주의** · 최초 사본과 이후 모든 날짜가 필요합니다. 추가분 하나만으로는 전체 DB를 복원할 수 없습니다. 복구한 `Data/raw`는 읽기 전용으로 사용하고 분석 결과는 다른 곳에 저장하세요. 자동 삭제는 없습니다.

PC에서 다음 명령은 데이터를 변경하지 않고 묶음 연결과 복구본의 전체 행을 대조합니다.

```powershell
.\.venv\Scripts\python.exe -B -m Validation.check_raw --source helsinki_calendar
.\.venv\Scripts\python.exe -B -m Validation.check_raw --source fmi_forecast
```

PC의 압축본만으로 기상 보완·행사·예보 DB를 복구할 때는 아래 명령을 실행합니다. 이미 일치하면 파일을 다시 만들지 않습니다. 압축본 누락 시 일반 동기화 명령 `python -B -m Pipeline.sync_archives`로 서버의 사본부터 받습니다. 기존 DB가 검증 목록과 다르면 원본을 보존하고 오류 원인을 확인하세요.

```powershell
.\.venv\Scripts\python.exe -B -m Pipeline.sync_archives --offline-databases
```

#### 사고·돌발상황·공사의 수신일별 백업

12월 14일에 발생한 사건을 17일에 처음 받았다면 UTC 17일 묶음에 포함합니다. 한국 시각 18일 오전 9시에 마감되므로 첫 압축은 18일 오전 9시 15분, 첫 PC 동기화는 9시 30분부터 가능합니다. 당일 파일에 미리 완료 표시를 하지 않습니다.

- EC2의 `history/traffic_messages`와 `mqtt/traffic_messages`에서 그날 들어온 원본을 읽습니다. 같은 이름이 충돌하지 않도록 묶음 안에서만 `history_messages_YYYY-MM-DD.jsonl`과 `mqtt_messages_YYYY-MM-DD.jsonl`로 구분합니다. 파일 내용과 출처는 그대로 보존합니다.
- 공지는 3판 검증 목록을 사용합니다. 두 경로에 모두 신규 파일이 없으면 `traffic-messages.service`의 하루치 API 완료 시각, 이전 묶음과 누적 건수, `last_success.txt`를 대조합니다. 시작·끝을 포함해 성공 기록의 공백이 90분을 넘거나 근거가 부족하면 실패로 남깁니다. 90분은 조회 주기 약 30분을 고려한 운영 기준입니다. 서버에서 기록을 확인할 때는 `journalctl -u traffic-messages.service --utc --no-pager -n 60`을 사용합니다.
- 확인된 0건은 빈 압축본과 성공 시각이 기록된 `manifest.json`으로 보관합니다. PC에는 빈 날짜 폴더가 생깁니다. 이는 처음 수신한 새 판본이 0개라는 뜻입니다. 이미 진행 중인 공사가 있을 수 있습니다.
- PC에서 공지는 매번 원본 줄 수·크기·SHA-256(내용 비교값)과 사건 번호·버전·버전 발표 시각을 검사합니다. 같은 판본이 다른 수신 경로나 날짜에 섞이면 오류가 납니다. 기존 폴더가 같으면 그대로 두고, 다르면 덮어쓰지 않습니다. 공지 전체 기간의 중복 검사는 PC 프로젝트 루트 PowerShell에서 실행합니다.

```powershell
.\.venv\Scripts\python.exe -B -m Validation.check_raw --source traffic_messages
```

첫 동기화 전에는 검사할 자료가 없다고 표시됩니다. 이후 `중복 0건`, `원본 일치`, `실패 0묶음`을 확인하세요. 실제 압축 파일은 `Data/archive/traffic_messages/YYYY-MM-DD/`에 있습니다. 원본 날짜 폴더가 없으면 아래 동기화 명령으로 기존 압축본에서 복구할 수 있습니다.

#### 예약 확인과 재실행

PC의 프로젝트 폴더에서 PowerShell로 예약 실행 결과와 최근 로그를 확인합니다.

```powershell
Get-ScheduledTaskInfo -TaskName 'Traffic-Archive-Sync' |
    Select-Object LastRunTime, LastTaskResult, NextRunTime
Get-Content -LiteralPath .\Data\archive\sync.log -Encoding UTF8 -Tail 8
```

`LastTaskResult`가 0이고 마지막 요약이 `실패 0`이면 작업이 성공했습니다. 이미 전부 받았을 때는 `다운로드 0`이 정상입니다. 실패하면 로그의 날짜와 종류를 먼저 확인하고 SSH 연결 또는 EC2 압축 문제를 해결한 뒤 아래 명령으로 다시 실행합니다.

```powershell
.\.venv\Scripts\python.exe -B -m Pipeline.sync_archives
```

### PC에서 수집을 시작하지 않고 확인하기

프로젝트 루트의 PowerShell에서 실행합니다. 교통 설정 검사에는 `Data/geo/ring1_stations.geojson`이 필요합니다.

```powershell
# PC의 새 코드에서만 사용합니다. 운영 서버의 구버전에는 이 옵션이 없습니다.
.\.venv\Scripts\python.exe -B -m Collector.collect_ring1 --check-config
.\.venv\Scripts\python.exe -B -m Collector.collect_road_weather --check-config
# 기존 압축본을 변경하지 않고 검사합니다. 실제 보관한 날짜를 사용합니다.
.\.venv\Scripts\python.exe -B -m Pipeline.archive_data verify .\Data\archive\ring1\2026-12-15
# 해당 날짜에 복구한 모든 자료를 검사합니다.
.\.venv\Scripts\python.exe -B -m Validation.check_raw --date 2026-12-15
```

현재 설정은 교통 10곳과 기상 5곳입니다. 예시 백업은 `검증 완료`와 함께 10개 파일, 291,493줄이 표시됩니다. 마지막 명령은 PC에 있는 원본을 읽고 관측소 수와 센서별 수신 공백, 형식 오류 등을 요약합니다. 압축본이 온전해도 수신 공백이 있을 수 있습니다.

### 관측소를 바꾸거나 백업할 때

1. 기존 대상의 날짜를 먼저 마감해 보관합니다. 새 압축본은 현재 설정에 있는 모든 지점의 파일이 필요합니다. 지점 변경은 UTC 날짜 경계에 맞춥니다.
2. `Config/stations.json`을 편집합니다. 교통 지도는 PC에서 `python -m Pipeline.build_ring1_map`으로 갱신합니다. 공식 API에 요청하고 지도를 덮어쓰므로 필요한 옛 지도는 따로 보관합니다.
3. 설정과 보관 자료를 확인한 뒤 배포할 때는 별도 폴더에 공통 모듈·설정·가상환경 의존성·교통 지도를 함께 준비합니다. 실행 중인 서비스 폴더에 일부 파일만 덮어쓰거나 수집기를 하나 더 실행하지 않습니다.
4. EC2의 `~/traffic-tools`에서 `~/traffic/.venv/bin/python -B -m Pipeline.archive_data create ring1 --data-dir /home/ubuntu/traffic/Data --date 2026-12-16`은 서버의 `Data/mqtt/ring1`에서 마감 자료를 읽습니다. 기상은 `road_weather`를 사용합니다. `--since`는 입력일부터 UTC 어제까지 기존 날짜도 다시 확인합니다.
5. `Data/archive/자료종류/날짜/`의 `raw.tar.gz`와 `manifest.json`을 한 쌍으로 보관합니다. `verify`는 두 파일을 읽기만 합니다. `restore` 뒤에는 묶음 경로와 아직 없는 복구 폴더를 적습니다. 현재 지점 목록이나 지도 없이 저장 당시의 자료를 복구합니다. 기존 1판 규격을 읽을 수 있고 2판부터 지점 번호를 함께 기록합니다.

PC에 압축 묶음이 있고 날짜별 원본이 아직 없을 때만 아래처럼 실행합니다. 예시는 교통 하루치입니다. 기상은 두 경로의 `ring1`을 모두 `road_weather`로 바꿉니다. 복구한 뒤에는 위의 전체 검사 명령으로 돌아옵니다.

```powershell
.\.venv\Scripts\python.exe -B -m Pipeline.archive_data restore .\Data\archive\ring1\2026-12-15 .\Data\raw\ring1\2026-12-15
```

교통 원본 직접 전송 명령 `Pipeline.backup_ring1`도 PC에서는 `raw`와 `archive`를 사용합니다. 작업 기록은 `Data/archive/backup_ring1.log`에 남습니다. `--check`는 SSH로 서버의 교통 원본과 PC의 원본·압축본을 대조하고 파일을 쓰지 않습니다. 같은 날짜에 두 전송 방식을 중복 예약하지 않습니다.

UTC 2026-12-14·15 교통 자료는 PC 복구와 양쪽 백업을 검증한 뒤 EC2에는 압축 묶음만 남겼습니다. 이틀치는 위의 `Pipeline.archive_data verify`와 `Validation.check_raw`로 검사하세요. 서버에 비압축 파일이 필요한 `backup_ring1 --check`는 사용할 수 없습니다. 현재 자동 압축은 UTC 2026-12-16부터 마감한 날짜의 원본과 압축본을 다시 확인하므로 해당 원본을 유지합니다.

## 접속

AWS EC2 콘솔에서 인스턴스의 현재 퍼블릭 IPv4 주소를 확인합니다.
인스턴스를 중지했다가 시작하면 주소가 바뀔 수 있습니다.

VS Code에서 Ctrl + Shift + P를 누르고
Remote-SSH: Connect to Host...를 선택해 백업과 같은 서버 별명 `traffic-collector`로 연결합니다.
주소가 바뀌면 Windows 사용자 폴더의 `.ssh/config`에서 이 별명 아래 `HostName`을 갱신합니다.

- SSH 사용자: ubuntu
- 접속 키: PC의 사용자 폴더 아래 .ssh/본인의-키-파일.pem
- 접속 키는 GitHub에 올리지 않습니다.

## Python 환경과 설치 목록

- Python 버전: 3.12
- PC 가상환경: .venv/Scripts/python.exe
- 서버 가상환경: /home/ubuntu/traffic/.venv/bin/python
- PC 개발·분석·시뮬레이션 패키지 목록: requirements-local.txt
- 서버 수집용 패키지 목록: requirements-server.txt

가상환경을 준비한 뒤 프로젝트 폴더에서 설치합니다.

PC의 Windows PowerShell:
`.\.venv\Scripts\python.exe -m pip install -r requirements-local.txt`

서버의 Linux 터미널:
프로젝트와 requirements-server.txt를 서버에 배치한 뒤
`./.venv/bin/python -m pip install -r requirements-server.txt`

## 로컬 개발 시작

Docker Desktop을 켠 뒤 프로젝트 폴더의 PowerShell에서 필요한 서비스를 실행합니다.

```powershell
# 교통 기록을 전달하는 Kafka와 데이터를 보관하는 PostgreSQL을 시작합니다.
docker compose up -d --wait postgres kafka

# 작업 예약을 개발할 때 Airflow를 실행하고 현재 상태를 확인합니다.
docker compose --profile airflow up -d airflow
docker compose --profile airflow ps
```

pgAdmin의 `traffic-local`에서 `traffic` 데이터베이스를 열 수 있습니다. Airflow는 `http://127.0.0.1:8080`에서 열립니다.

언리얼 개발은 `Unreal/TrafficTwin/TrafficTwin.uproject`를 엽니다. 에디터와 게임은 엔진에 포함된 빈 맵에서 시작합니다.

## 공개 범위와 출처

이 저장소는 코드와 실행 설정을 공유합니다. 관측 원본, 압축 백업, DB 파일, 접속 키와 비밀번호는 각 환경에서 따로 관리합니다. 실측 자료와 예측 결과는 출처와 시각을 구분합니다.

- 교통·도로 기상·공지 및 지점 정보는 [Fintraffic / digitraffic.fi](https://www.digitraffic.fi/en/terms-of-service/), 기상 관측·예보와 항목 번호는 [Finnish Meteorological Institute](https://en.ilmatieteenlaitos.fi/open-data-licence), 행사·장소 정보는 [City of Helsinki / Linked Events](https://api.hel.fi/linkedevents/v1/)에서 제공합니다. 대상 지점을 골랐고, 기상 항목에 한국어 이름을 붙였습니다. 자료를 분석할 때는 시간대 변환, 중복 정리와 집계를 적용합니다.
- 해당 공개 데이터의 기본 이용 조건은 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)입니다. 자료를 다시 제공할 때 출처, 원본과 이용 조건 링크, 가공 내역을 함께 표시하세요. 별도 제한이 있는 행사 사진은 배포하지 않습니다.
- 코드와 데이터의 이용 조건은 서로 다릅니다. Unreal Engine 5.8의 프로젝트 템플릿은 Epic Games의 고지와 [해당 엔진 이용약관](https://www.unrealengine.com/eula/unreal)을 따릅니다. 엔진 본체와 외부 에셋은 포함하지 않습니다. 새로운 에셋을 올리기 전에 원본 재배포 권한을 확인하세요.
- Windows 개발용 설정에서 Unreal Android 파일 서버를 꺼 두었습니다. Android 개발 시에는 이전에 사용한 토큰을 재사용하지 말고, 빌드용 설정과 키를 Git 밖에서 관리하세요.
