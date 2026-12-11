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
- 역할: 실제 교통 데이터를 MQTT로 수신하고 파일에 저장
- 서버 작업 폴더: /home/ubuntu/traffic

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
