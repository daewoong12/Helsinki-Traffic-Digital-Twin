from getpass import getpass

import fastapi
import uvicorn
import psycopg
from confluent_kafka.admin import AdminClient

# API 코드를 만들고 실행하는 두 패키지를 정상적으로 불러왔는지 확인합니다.
print("FastAPI / Uvicorn 불러오기 : 성공")

# 비밀번호가 터미널 화면에 그대로 표시되지 않게 입력받습니다.
password = getpass(".env에 적은 DB 비밀번호: ")

# 이 Python은 PC에서 실행하므로 PC에 공개한 5432번 포트로 접속합니다.
# 연결이 되지 않을 때 계속 기다리지 않도록 10초 제한을 둡니다.
with psycopg.connect(
    host="127.0.0.1",
    port=5432,
    dbname="traffic",
    user="traffic",
    password=password,
    connect_timeout=10,
) as connection:
    # 데이터를 변경하지 않는 계산으로 DB 연결과 SQL 실행을 확인합니다.
    result = connection.execute("SELECT 1").fetchone()
    assert result == (1,), f"DB 응답을 확인하세요: {result}"
    print("PostgreSQL 연결과 조회: 성공")

# PC에서 접속하므로 Kafka의 외부 접속 포트인 9092를 사용합니다.
client = AdminClient({"bootstrap.servers": "127.0.0.1:9092"})
metadata = client.list_topics(timeout=10)

# 서버 정보가 실제로 반환돼야 연결 성공으로 판단합니다.
assert metadata.brokers, "Kafka 서버 정보를 받지 못했습니다."
print(f"Kafka 연결: 성공 / 서버 {len(metadata.brokers)}대")