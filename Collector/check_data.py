# Python의 딕셔너리와 JSON 문자열을 서로 변환하는 기본 도구입니다.
import json

# 파일과 폴더의 경로를 다루는 기본 도구입니다.
from pathlib import Path

# 인터넷 서버에 HTTP 요청을 보내는 패키지입니다.
import requests


# 관측소 23011의 현재 교통 측정값을 요청할 주소입니다.
url = "https://tie.digitraffic.fi/api/tms/v1/stations/23011/data"

# headers는 요청과 함께 서버에 전달하는 부가 정보입니다.
headers = {
    "Accept": "application/json",  # JSON 형식으로 응답받겠다는 뜻입니다.
    "Accept-Encoding": "gzip",    # 압축된 응답을 받을 수 있다는 뜻입니다.
    "Digitraffic-User": "HelsinkiTrafficTwin-Setup",  # 우리 프로그램의 식별 이름입니다.
}

# 서버에 데이터를 요청합니다.
# timeout은 연결·수신 과정에서 무한정 기다리지 않도록 제한합니다.
response = requests.get(url, headers=headers, timeout=20)

# HTTP 오류가 있으면 여기서 중단합니다.
# 오류 응답을 정상 데이터처럼 저장하지 않기 위한 확인입니다.
response.raise_for_status()

# JSON 응답을 Python에서 사용할 수 있는 자료구조로 변환합니다.
data = response.json()


# 이번 실습에서 예상한 응답인지 검사합니다.
# assert 뒤의 조건이 거짓이면 설명 문구와 함께 실행이 중단됩니다.
assert isinstance(data, dict), "예상한 JSON 형식이 아닙니다."
assert data.get("id") == 23011, "요청한 관측소와 다른 응답입니다."
assert (
    isinstance(data.get("sensorValues"), list)
    and data["sensorValues"]
), "센서값이 없습니다."


# __file__은 현재 실행 중인 check_data.py의 위치입니다.
# parents[0]은 Collector 폴더, parents[1]은 Traffic 폴더입니다.
# 따라서 저장 폴더는 C:\unreal11\Traffic\Data가 됩니다.
output_dir = Path(__file__).resolve().parents[1] / "Data"

# 폴더가 없으면 만들고, 이미 있으면 그대로 사용합니다.
output_dir.mkdir(exist_ok=True)

# 저장할 파일 이름을 정합니다.
output_path = output_dir / "tms_23011_sample.json"

# Python 자료구조를 읽기 좋은 JSON 문자열로 변환합니다.
# ensure_ascii=False: 한글 같은 문자를 그대로 표현합니다.
# indent=2: 들여쓰기를 넣어 사람이 읽기 쉽게 만듭니다.
json_text = json.dumps(data, ensure_ascii=False, indent=2)

# UTF-8 문자 인코딩으로 파일에 저장합니다.
# 같은 이름의 파일이 있으면 이번 응답으로 덮어씁니다.
output_path.write_text(json_text, encoding="utf-8")

# 처리 결과를 터미널에 출력합니다.
print("관측소:", data["id"])
print("데이터 갱신 시각:", data.get("dataUpdatedTime"))
print("센서값 개수:", len(data["sensorValues"]))
print("저장 위치:", output_path)