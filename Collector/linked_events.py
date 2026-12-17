"""헬싱키 Linked Events 공개 목록을 한 페이지씩 검증해 전달한다."""
import time
from datetime import UTC, datetime

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

BASE = "https://api.hel.fi/linkedevents/v1/"
PAGE_SIZE = 100


def pages(resource, filters):
    # 일시적인 장애와 요청 제한은 서버가 알린 대기 시간을 지켜 재시도한다.
    retry = Retry(total=4, backoff_factor=2, status_forcelist=(429, 500, 502, 503, 504))
    with requests.Session() as session:
        session.mount("https://", HTTPAdapter(max_retries=retry))
        session.headers["User-Agent"] = "TrafficTwin/Calendar 1.0"
        endpoint = BASE + resource + "/"

        def read_page(url, params=None):
            response = session.get(url, params=params, timeout=(10, 90))
            response.raise_for_status()
            received = datetime.now(UTC).isoformat()
            body = response.json()
            rows = body["data"]
            count = body["meta"]["count"]
            if not isinstance(rows, list) or type(count) is not int or count < len(rows) or (count and not rows):
                raise ValueError(f"목록 응답 확인 필요 | {resource}")
            return (rows, received, response.url, count), body["meta"]["next"]

        url = endpoint
        params = {**filters, "page_size": PAGE_SIZE}
        previous_urls = []
        previous_count = 0
        while url:
            if url in previous_urls or not url.startswith(endpoint):
                raise ValueError(f"잘못된 다음 페이지 | {url}")
            page, next_url = read_page(url, params)
            count = page[3]
            if not previous_urls:
                print(resource, "조회 대상", count)
            yield page

            # 목록이 줄면 아직 못 읽은 항목이 앞 페이지 끝으로 당겨진다.
            # 당겨질 수 있는 범위만 다시 읽고, 진행 방향은 원래 다음 주소로 유지한다.
            if count < previous_count:
                overlap = (previous_count - count + PAGE_SIZE - 1) // PAGE_SIZE
                print(resource, "목록 감소", previous_count - count, "| 앞 페이지 재확인", overlap)
                for previous_url in previous_urls[-overlap:]:
                    time.sleep(1)
                    boundary, _ = read_page(previous_url)
                    yield boundary
            previous_urls.append(page[2])
            previous_count = count

            # 다음 주소에는 검색 조건과 페이지가 이미 포함되어 있다.
            url = next_url
            params = None
            if url:
                time.sleep(1)
