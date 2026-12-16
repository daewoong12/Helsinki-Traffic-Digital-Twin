"""Digitraffic 조회에서 공통으로 필요한 요청자 표시·시간 제한·응답 검사를 담당한다."""
import requests


def fetch_json(path, user, *, params=None, timeout=15):
    # 사용한 요청 주소도 함께 반환해 과거 이력의 조회 조건을 남긴다.
    response = requests.get(
        f"https://tie.digitraffic.fi/api/{path}",
        params=params,
        headers={"Digitraffic-User": f"TrafficTwin/{user}"},
        timeout=timeout,
    )
    response.raise_for_status()
    return response.url, response.json()
