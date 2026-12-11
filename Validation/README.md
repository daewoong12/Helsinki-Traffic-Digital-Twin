# 남겨 둔 실행·환경 확인 코드

2026-12-11에 과거 실험 코드와 결과를 [프로젝트 밖 보관 폴더](../../Traffic_TestArchive/2026-12-11/README.md)로 옮겼습니다. 기존 설명서는 [보관된 검증 코드 안내](../../Traffic_TestArchive/2026-12-11/Validation/README.md)에 있습니다.

현재 Unreal 화면과 개발환경에서 사용하는 다음 파일은 유지했습니다.

- `live_server.py`: 실제 교통 데이터를 현재 단일 관측소 화면에 전달하는 HTTP 서버입니다.
- `network_live_server.py`: 실제 교통 데이터를 현재 다구간 화면에 전달하는 HTTP 서버입니다.
- `dev_environment_check.py`: 현재 개발환경을 확인하는 파일입니다.
- `requirements.txt`: 기존 분석·검증 환경의 패키지 설치 목록입니다. 설치된 가상환경도 유지했습니다.

현재 다구간 화면이 읽는 `Data/preflight_20261208/sumo/scene.json`도 그대로 남아 있습니다. 이전 실험을 재실행하려면 보관 폴더의 설명서를 참고해야 합니다.
