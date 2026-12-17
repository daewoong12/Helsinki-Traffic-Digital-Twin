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
- 교통 10곳, 도로 기상 5곳, 사고·돌발상황·공사를 세 서비스에서 독립적으로 수집합니다.
- 서버 작업 폴더: /home/ubuntu/traffic
- EC2에서 실시간 원본은 `~/traffic/Data/mqtt`에, API로 처음 확보한 공지는 `~/traffic/Data/history/traffic_messages`에 기록합니다. `~/traffic-tools`에서 실행하는 마감 작업은 같은 데이터 폴더의 `archive`에 압축본을, `archive_state`에 처리 상태를 저장합니다. 두 작업 폴더 모두 사용 중입니다.

## PC에서 데이터를 찾는 곳

**교통·도로 기상·공지 원본은 `Data/raw`에서 엽니다.** `raw`는 가공 전 원본을 뜻합니다. 자료 종류를 고르고 UTC(협정 세계시) 수신 날짜를 선택하세요. 예를 들어 `2026-12-16` 폴더는 한국 시각 16일 오전 9시부터 17일 오전 9시 직전까지 받은 기록입니다.

```text
Data/
├── raw/                       가공 전 원본 · 검사와 분석 시작점
│   ├── ring1/YYYY-MM-DD/      관측소별 교통 원본
│   ├── road_weather/YYYY-MM-DD/  관측소별 도로 기상 원본
│   └── traffic_messages/YYYY-MM-DD/  사고·돌발상황·공사 공지
├── archive/                   날짜별 압축 백업과 검증 목록
├── history/                   API로 따로 조회한 과거 이력
├── processed/                 과거 이력에서 만든 측정 날짜별 분석용 CSV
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
| `--sensors` | 각 관측소와 센서의 갱신 시각과 공백 내역 |
| `--at "2026-12-16 09:00:00"` | 지정한 한국 시각 직전 24시간. `--date`와 함께 쓰지 않습니다. |

예를 들어 EC2의 `Data/mqtt/road_weather/weather_1055_2026-12-16.jsonl`은 PC에서 `Data/raw/road_weather/2026-12-16/weather_1055_2026-12-16.jsonl`로 읽습니다. PC에 이전 `Data/mqtt` 사본을 만들 필요가 없습니다. 파일은 JSON 한 줄에 수신 기록 한 건을 담습니다.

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
| 점검 | PC에서는 `Validation/check_raw.py`가 교통·기상·공지 원본을 함께 검사합니다. 교통·기상 개별 검사도 같은 코드를 사용합니다. EC2 기상 수집기의 `--check`는 실시간 수집 폴더의 최근 15분을 읽습니다. |
| 교통 공지 | `Collector/collect_traffic_messages.py`에서 공사·교통 공지를 함께 받고 `Storage/traffic_messages.py`에서 두 경로의 같은 버전을 한 번만 저장합니다. |
| 운영 | `Infra/systemd/`에는 수집기 세 개와 마감 압축용 서비스·타이머의 설치 파일이 있습니다. EC2의 `Pipeline.archive_daily`와 PC의 `Pipeline.sync_archives`는 `Config/settings.py`의 `ARCHIVE_START`를 공유합니다. 공지 판정은 `Storage/message_archive.py`가 담당합니다. 두 작업 모두 원본을 보존합니다. |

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
