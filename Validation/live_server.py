"""Digitraffic 한 관측소를 Unreal에 전달하는 읽기 전용 localhost 서버."""

import argparse
import json
import math
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import requests


STATION_ID = 23011
SOURCE_URL = f"https://tie.digitraffic.fi/api/tms/v1/stations/{STATION_ID}/data"
MAX_AGE_SECONDS = 600


def utc_now():
    return datetime.now(timezone.utc)


def normalize(raw, *, source, retrieved_at, now):
    if raw.get("id") != STATION_ID:
        raise ValueError("Unexpected station id")
    if source not in {"digitraffic", "recorded"}:
        raise ValueError("Unexpected provenance")
    values = raw.get("sensorValues", [])
    directions = []
    for direction, flow_id, speed_id in ((1, 5116, 5122), (2, 5119, 5125)):
        row = {"direction": direction, "quality": "OK"}
        for name, sensor_id, unit in (("flow", flow_id, "kpl/h"), ("speed", speed_id, "km/h")):
            key = "flow_veh_h" if name == "flow" else "speed_kmh"
            row.update({key: None, f"{name}_measured_at": None, f"{name}_age_seconds": None})
            matches = [s for s in values if s.get("id") == sensor_id]
            try:
                if len(matches) != 1:
                    raise ValueError("Missing or duplicate sensor")
                sensor = matches[0]
                value = sensor["value"]
                stamp = sensor.get("measuredTime", sensor.get("dataTime"))
                measured = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                age = (now - measured).total_seconds()
                if (sensor.get("stationId") != STATION_ID or sensor.get("unit") != unit
                        or isinstance(value, bool) or not isinstance(value, (float, int))
                        or not math.isfinite(value) or value < 0 or age < -30
                        or (name == "speed" and value > 250)):
                    raise ValueError("Invalid sensor value, timestamp or unit")
                row.update({key: value, f"{name}_measured_at": stamp, f"{name}_age_seconds": round(age, 1)})
                if age > MAX_AGE_SECONDS and row["quality"] != "INVALID":
                    row["quality"] = "STALE"
            except (KeyError, TypeError, ValueError, AttributeError):
                row["quality"] = "INVALID"
        # 통행량이 0이면 이전 차량의 속도를 현재 속도로 오해하지 않게 숨긴다.
        if row["flow_veh_h"] == 0:
            row["speed_kmh"] = None
            if row["quality"] == "OK":
                row["quality"] = "NO_TRAFFIC"
        directions.append(row)
    quality = {row["quality"] for row in directions}
    status = "INVALID" if "INVALID" in quality else "STALE" if "STALE" in quality else "LIVE"
    if source == "recorded":
        status = "REPLAY" if status == "LIVE" else "REPLAY_" + status
    return {"station_id": STATION_ID, "status": status, "source": source,
            "source_url": SOURCE_URL, "retrieved_at": retrieved_at.isoformat(),
            "evaluated_at": now.isoformat(), "max_age_seconds": MAX_AGE_SECONDS,
            "directions": directions}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--input", type=Path, help="기록 파일 재생. LIVE로 표시하지 않음")
    parser.add_argument("--evidence", type=Path, default=Path("Data/validation_20261208/unreal"))
    args = parser.parse_args()
    args.evidence.mkdir(parents=True, exist_ok=True)
    cached = None
    fetched_at = None
    attempted_at = 0.0
    fetch_error = None
    session = requests.Session()
    session.headers["Digitraffic-User"] = "TrafficTwin-local-validation"

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            nonlocal cached, fetched_at, attempted_at, fetch_error
            if self.path != "/traffic":
                self.send_error(404)
                return
            now = utc_now()
            code = 200
            try:
                if args.input:
                    raw = json.loads(args.input.read_text(encoding="utf-8"))
                    retrieved = datetime.fromtimestamp(args.input.stat().st_mtime, timezone.utc)
                    payload = normalize(raw, source="recorded", retrieved_at=retrieved, now=now)
                else:
                    # Unreal은 2초마다 보지만 공개 API 호출은 최소 30초 간격으로 제한한다.
                    if time.monotonic() - attempted_at >= 30 or attempted_at == 0:
                        attempted_at = time.monotonic()
                        try:
                            response = session.get(SOURCE_URL, timeout=(5, 12))
                            response.raise_for_status()
                            cached = response.json()
                            fetched_at = utc_now()
                            fetch_error = None
                            stamp = fetched_at.strftime("%Y%m%dT%H%M%S%fZ")
                            (args.evidence / f"source_{stamp}.json").write_text(json.dumps(cached, ensure_ascii=False, indent=2), encoding="utf-8")
                        except (requests.RequestException, ValueError) as error:
                            fetch_error = str(error)
                    if fetch_error or cached is None:
                        raise ValueError(fetch_error or "No observation received")
                    payload = normalize(cached, source="digitraffic", retrieved_at=fetched_at, now=utc_now())
            except (OSError, ValueError, TypeError, AttributeError) as error:
                code = 502
                payload = {"status": "SOURCE_ERROR", "source_url": SOURCE_URL, "error": str(error), "evaluated_at": utc_now().isoformat()}
            body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            with (args.evidence / "responses.jsonl").open("a", encoding="utf-8") as evidence:
                evidence.write(json.dumps({"http_status": code, "payload": payload}, ensure_ascii=False) + "\n")

    server = HTTPServer(("127.0.0.1", args.port), Handler)
    print(f"http://127.0.0.1:{server.server_port}/traffic source={'recorded' if args.input else 'digitraffic'}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        session.close()


if __name__ == "__main__":
    main()
