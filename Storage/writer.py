"""수신 날짜가 바뀔 때 UTC 파일을 전환하고 원본 메시지를 한 줄씩 보존한다."""
import json
from datetime import timezone


def append_observation(directory, source, record, received_at):
    # JSON 변환을 먼저 마쳐서 잘못된 값으로 빈 파일이 생기지 않게 한다.
    line = json.dumps(record, ensure_ascii=False, allow_nan=False)
    station = str(record[source.station_field])
    if not station.isascii() or not station.isdecimal() or received_at.tzinfo is None:
        raise ValueError("관측소 번호 또는 수신 시간대 확인 필요")
    day = received_at.astimezone(timezone.utc).date()
    path = directory / source.filename(station, day)
    with path.open("a", encoding="utf-8", newline="\n") as output:
        output.write(line + "\n")
    return path
