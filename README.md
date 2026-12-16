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

## 수집·저장 구조

PC의 리팩터링 버전은 교통과 기상을 별도 서비스로 실행합니다. EC2의 기존 수집기는 계속 운영 중이며 PC 변경은 자동 배포되지 않습니다.

| 기능 | 코드 위치 |
| --- | --- |
| 지점 목록 | `Config/stations.json`에 교통 ID와 기상 지점 ID·이름을 적습니다. |
| 자료 규격 | `Config/settings.py`에서 토픽·필드·파일 이름을 정의하고 교통 지도와 설정을 대조합니다. |
| 실시간 수신 | `Collector/collect_ring1.py`와 `Collector/collect_road_weather.py`가 각각 `Collector/mqtt_client.py`를 사용합니다. |
| 한 번 조회 | `Collector/api_client.py`에서 요청하고 `Pipeline/`의 각 명령이 응답을 해석합니다. |
| 저장·보관 | `Storage/writer.py`가 원본을 한 줄씩 기록합니다. `Storage/archive.py`가 압축·검증·복구를 맡고 `Storage/sync.py`가 기존 교통 원본 전송을 담당합니다. |
| 점검 | `Validation/check_ring1_quality.py`는 교통 기록의 공백·오류를, `Validation/check_road_weather.py`는 최근 기상 수신 상태를 검사합니다. |
| 운영 | `Infra/systemd/`는 두 서비스의 설치용 파일입니다. 마감 자동 압축과 PC 자동 전송은 후속 작업입니다. |

### PC에서 수집을 시작하지 않고 확인하기

프로젝트 루트의 PowerShell에서 실행합니다. 교통 설정 검사에는 `Data/geo/ring1_stations.geojson`이 필요합니다.

```powershell
# PC의 새 코드에서만 사용합니다. 운영 서버의 구버전에는 이 옵션이 없습니다.
.\.venv\Scripts\python.exe -B -m Collector.collect_ring1 --check-config
.\.venv\Scripts\python.exe -B -m Collector.collect_road_weather --check-config
# 기존 압축본을 변경하지 않고 검사합니다. 실제 보관한 날짜를 사용합니다.
.\.venv\Scripts\python.exe -B -m Pipeline.archive_data verify .\Data\archive\ring1\2026-12-15
# 12월 15일 UTC 원본이 PC에 있을 때, 다음 날 한국 오전 9시 직전까지 24시간을 검사합니다.
.\.venv\Scripts\python.exe -B -m Validation.check_ring1_quality --at "2026-12-16 09:00:00" | Select-Object -Last 3
```

현재 설정은 교통 10곳과 기상 5곳입니다. 예시 백업은 `검증 완료`와 함께 10개 파일, 291,493줄이 표시됩니다. 마지막 명령은 PC에 있는 원본을 읽고 관측소 수와 센서별 수신 공백, 형식 오류 등을 요약합니다. 압축본이 온전해도 수신 공백이 있을 수 있습니다.

### 관측소를 바꾸거나 백업할 때

1. 기존 대상의 날짜를 먼저 마감해 보관합니다. 새 압축본은 현재 설정에 있는 모든 지점의 파일이 필요합니다. 지점 변경은 UTC 날짜 경계에 맞춥니다.
2. `Config/stations.json`을 편집합니다. 교통 지도는 PC에서 `python -m Pipeline.build_ring1_map`으로 갱신합니다. 공식 API에 요청하고 지도를 덮어쓰므로 필요한 옛 지도는 따로 보관합니다.
3. 설정과 보관 자료를 확인한 뒤 배포할 때는 별도 폴더에 공통 모듈·설정·가상환경 의존성·교통 지도를 함께 준비합니다. 실행 중인 서비스 폴더에 일부 파일만 덮어쓰거나 수집기를 하나 더 실행하지 않습니다.
4. `python -m Pipeline.archive_data create ring1 --date 2026-12-15`는 실행 중인 컴퓨터의 `Data/mqtt/ring1`에서 마감 자료를 읽습니다. 기상은 `road_weather`를 사용합니다. `--since`는 입력일부터 UTC 어제까지 기존 날짜도 다시 확인합니다.
5. `Data/archive/자료종류/날짜/`의 `raw.tar.gz`와 `manifest.json`을 한 쌍으로 보관합니다. `verify`는 두 파일을 읽기만 합니다. `restore` 뒤에는 묶음 경로와 아직 없는 복구 폴더를 적습니다. 현재 지점 목록이나 지도 없이 저장 당시의 자료를 복구합니다. 기존 1판 규격을 읽을 수 있고 2판부터 지점 번호를 함께 기록합니다.

기존 `python -m Pipeline.backup_ring1 --date 2026-12-15 --check`는 서버의 교통 원본, PC 원본과 `Data/mqtt/ring1_2026-12-15.tar.gz`를 대조하므로 SSH 접속이 필요합니다. 같은 날짜에 두 방식을 중복 예약하지 않습니다.

## 접속

AWS EC2 콘솔에서 인스턴스의 현재 퍼블릭 IPv4 주소를 확인합니다.
인스턴스를 중지했다가 시작하면 주소가 바뀔 수 있습니다.

VS Code에서 Ctrl + Shift + P를 누르고
Remote-SSH: Connect to Host...를 선택해 현재 서버 주소로 연결합니다.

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
