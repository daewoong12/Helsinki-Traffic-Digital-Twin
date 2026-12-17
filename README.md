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
- 역할: 교통 10곳·도로 기상 5곳의 MQTT 데이터를 각각 별도 서비스로 수신
- 서버 작업 폴더: /home/ubuntu/traffic
- EC2에서 수집기는 `~/traffic/Data/mqtt`에 기록합니다. `~/traffic-tools`에서 실행하는 마감 작업은 같은 데이터 폴더의 `archive`에 압축본을, `archive_state`에 처리 상태를 저장합니다. 두 작업 폴더 모두 사용 중입니다.

## PC에서 데이터를 찾는 곳

**교통과 도로 기상 원본은 `Data/raw`에서 엽니다.** `raw`는 가공 전 원본을 뜻합니다. 자료 종류를 고르고 UTC(협정 세계시) 수신 날짜를 선택하세요. 예를 들어 `2026-12-16` 폴더는 한국 시각 16일 오전 9시부터 17일 오전 9시 직전까지 받은 기록입니다.

```text
Data/
├── raw/                       가공 전 원본 · 검사와 분석 시작점
│   ├── ring1/YYYY-MM-DD/      관측소별 교통 원본
│   └── road_weather/YYYY-MM-DD/  관측소별 도로 기상 원본
├── archive/                   날짜별 압축 백업과 검증 목록
├── history/                   API로 따로 조회한 과거 이력
└── geo/                       관측소 지도
```

PC의 `C:\unreal11\Traffic`에서 PowerShell을 열고 다음 한 줄로 전체 자료를 검사합니다. 서버에 접속하거나 파일을 변경하지 않습니다.

```powershell
.\.venv\Scripts\python.exe -B -m Validation.check_raw
```

자료 종류와 날짜별로 관측소 수·기록 수·센서별 공백·형식 오류가 표시됩니다. `실패 0묶음`은 검사한 파일이 기준을 통과했다는 뜻입니다. 공백은 센서별 원천 갱신 간격이 평소 중앙값의 2배 이상인 경우로, 같은 시간에 여러 센서가 멈추면 여러 번 집계됩니다. 백업과 일치해도 수집 당시 공백은 남습니다.

| 필요할 때만 붙이는 옵션 | 확인할 범위 |
| --- | --- |
| `--date 2026-12-16` | 해당 UTC 날짜에 보관한 모든 종류 |
| `--source ring1` 또는 `--source road_weather` | 교통 또는 기상 한 종류 |
| `--sensors` | 각 관측소와 센서의 갱신 시각과 공백 내역 |
| `--at "2026-12-16 09:00:00"` | 지정한 한국 시각 직전 24시간. `--date`와 함께 쓰지 않습니다. |

예를 들어 EC2의 `Data/mqtt/road_weather/weather_1055_2026-12-16.jsonl`은 PC에서 `Data/raw/road_weather/2026-12-16/weather_1055_2026-12-16.jsonl`로 읽습니다. PC에 이전 `Data/mqtt` 사본을 만들 필요가 없습니다. 파일은 JSON 한 줄에 수신 기록 한 건을 담습니다.

## 수집·저장 구조

PC의 리팩터링 버전은 교통과 기상을 별도 서비스로 실행합니다. EC2의 기존 수집기는 계속 운영 중이며 PC 변경은 자동 배포되지 않습니다.

| 기능 | 코드 위치 |
| --- | --- |
| 지점 목록 | `Config/stations.json`에 교통 ID와 기상 지점 ID·이름을 적습니다. |
| 자료 규격 | `Config/settings.py`에서 토픽·필드·파일 이름을 정의하고 교통 지도와 설정을 대조합니다. |
| 실시간 수신 | `Collector/collect_ring1.py`와 `Collector/collect_road_weather.py`가 각각 `Collector/mqtt_client.py`를 사용합니다. 기상 연결의 `weather-v2/status` 알림은 수신 여부만 기록하고 관측 파일에서 제외합니다. |
| 한 번 조회 | `Collector/api_client.py`에서 요청하고 `Pipeline/`의 각 명령이 응답을 해석합니다. |
| 저장·보관 | `Storage/writer.py`가 원본을 한 줄씩 기록합니다. `Storage/archive.py`가 압축·검증·복구를 맡고 `Storage/sync.py`가 EC2 압축본과 교통 원본을 PC로 전송합니다. |
| 점검 | PC에서는 `Validation/check_raw.py`가 교통·기상 원본을 함께 검사합니다. 교통·기상 개별 검사도 같은 코드를 사용합니다. EC2 기상 수집기의 `--check`는 실시간 수집 폴더의 최근 15분을 읽습니다. |
| 운영 | `Infra/systemd/`에는 수집기 두 개와 마감 압축용 서비스·타이머의 설치 파일이 있습니다. EC2의 `Pipeline.archive_daily`가 압축하고 PC의 `Pipeline.sync_archives`가 빠진 날짜를 가져옵니다. 두 작업 모두 원본을 자동 삭제하지 않습니다. |

### 매일 백업이 진행되는 순서

1. **EC2에서 한국 시각 오전 9시 15분**에 `traffic-archive.timer`가 전날까지 마감된 UTC 자료를 처리합니다. `Data/archive_state`에 기록한 파일 상태가 같으면 건너뜁니다. 실패한 날은 다음 실행에서 다시 확인합니다.
2. **이 PC에서 로그인할 때와 오전 9시 30분**에 Windows 작업 `Traffic-Archive-Sync`가 실행됩니다. 9시 30분부터 전날 자료가 대상에 포함됩니다. 두 작업의 관리 시작일은 UTC 2026-12-16입니다. 저장소를 복제한 다른 PC에는 작업과 SSH 접속 설정이 자동으로 등록되지 않습니다.
3. PC는 `Data/archive`에 없는 묶음만 내려받습니다. 압축본이 있고 원본 날짜 폴더가 없으면 `Data/raw`에 다시 풉니다. 기존 원본 폴더에서 파일이 일부 빠졌거나 크기가 다르면 원본을 보존하고 오류를 기록합니다. 같은 크기의 내용 변경까지 대조할 때는 `Validation.check_raw`를 사용합니다.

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
