# Traffic 디지털 트윈

> 2026-12-11 정리: 과거 실험 코드·결과·보고서는 [프로젝트 밖 보관 폴더](../Traffic_TestArchive/2026-12-11/README.md)로 이동했습니다. 실제 원본 데이터와 개발환경, 현재 Unreal 화면·연결 코드는 유지했습니다. 아래 과거 실험 기록의 코드 경로는 보관 당시 프로젝트 기준입니다.

Unreal 기반 헬싱키 다구간 교통 디지털 트윈의 개발 폴더입니다.

최신 설계와 실제 데이터 검증 결과는 [설계 v0.2 · 2026-12-08](HelsinkiTrafficTwin_Design_v0.2_2026-12-08.md)에 정리했습니다.

최신 결론은 [착수 검증 보고서](../Traffic_TestArchive/2026-12-11/Docs/FeasibilityGateReport_2026-12-08.md)에 있습니다. **연구·학습 프로젝트의 구현 경로는 확인했지만, 충분한 혼잡 경보 성능과 실제 공사 영향의 정확도까지 요구하면 현재 본개발 착수는 보류 판정입니다.**

앞선 결과는 [91일 품질·85곳 도로·예측·Unreal 검증 보고서](../Traffic_TestArchive/2026-12-11/Docs/ValidationReport_2026-12-08.md), 코드 설명과 재실행 방법은 [검증 코드 읽는 순서](../Traffic_TestArchive/2026-12-11/Validation/README.md)에 있습니다.

## 개발 위치

- 로컬 소스와 분석: `C:\unreal11\Traffic`
- 로컬 Python: `.venv\Scripts\python.exe` (Python 3.12, 기존 설치에서 만든 독립 가상환경)
- VS Code: 이 폴더를 열어 개발합니다.
- 클라우드 배치 폴더: `/home/ubuntu/traffic`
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
- PC 기본 패키지 목록: requirements-local.txt
- 분석·검증용 추가 패키지 목록: Validation/requirements.txt
- 서버 수집용 패키지 목록: requirements-server.txt

가상환경을 준비한 뒤 프로젝트 폴더에서 설치합니다.

PC의 Windows PowerShell:
`.\.venv\Scripts\python.exe -m pip install -r requirements-local.txt -r Validation/requirements.txt`

서버의 Linux 터미널:
프로젝트와 requirements-server.txt를 서버에 배치한 뒤
`./.venv/bin/python -m pip install -r requirements-server.txt`

## 수집기 실행

서버의 /home/ubuntu/traffic 폴더에서
`./.venv/bin/python Collector/mqtt_collect.py`로 실행합니다.

수신 데이터는 Data/mqtt 폴더에 JSONL 형식으로 저장됩니다.
JSONL은 한 줄마다 JSON 데이터 한 건을 기록하는 형식입니다.

Ctrl + C로 수집을 중지합니다.
현재 수집기는 수동 실행 방식이며 자동 실행 서비스는 아직 없습니다.

## 현재 범위

2026-12-08에 Ring I 10곳의 91일 원시 기록 64,552,503건을 검사하고 5분 표로 집계했습니다. 관측소 시작 전을 제외한 일별 파일 841개 중 839개를 확보했습니다. 확장 후보 85곳의 도로망 검사에서는 80곳이 양방향 자동 매칭을 통과했고, Ring I 본선의 인접 18경로를 확인했습니다.

시간을 분리한 11월 시험에서 평균속도 오차는 15분/30분 1.657/1.817km/h였습니다. 별도 혼잡 분류를 새 12월 1~6일에 시험했으나, 확장 입력 탐색 모델의 미래 혼잡 상태 재현율은 44.7%/45.3%, 정밀도는 45.5%/31.6%였습니다. 사고 입력은 학습 사례 부족으로 제외됐으며 실제 첫 혼잡까지의 경고 시간은 다른 지표입니다.

실제 Malmi–Vartiokylä 도로의 SUMO 보정·독립 하류 검증과 18회 비교를 실행했습니다. 10곳의 실제 관측과 SUMO 차량 궤적을 연결한 Unreal 검증 장면도 추가했습니다. Kafka→Spark는 실제 기록 765건을 처리했고, 별도 Airflow DAG는 저장된 결과를 검증했습니다. 세부 실행 파일과 측정 범위는 최신 보고서를 따릅니다.

2026-12-08에 AWS EC2에서 MQTT 수신과 파일 저장을 확인하고 테스트 수집을 중지했습니다. 상시 수집, 자동 재시작, 운영 DB, 백업·보관 기간 설정과 통합 스케줄 구성은 남아 있습니다. 기존 검증 코드는 운영 배포본이 아닙니다.
