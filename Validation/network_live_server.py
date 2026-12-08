"""Ring I 관측소 10곳의 Digitraffic 스냅샷을 localhost에서 조회한다."""

import argparse
import gzip
import json
import math
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import Request, urlopen


SOURCE_URL = "https://tie.digitraffic.fi/api/tms/v1/stations/data"
MAX_AGE_SECONDS = 600
STATIONS = (
    (23118, "Keilaniemi"), (20036, "Laajalahti"), (23116, "Leppävaara"),
    (23126, "Konala"), (23145, "Kannelmäki"), (23146, "Länsi-Pakila"),
    (23147, "Pakila"), (23148, "Pukinmäki"), (23149, "Malmi"), (23011, "Vartiokylä"),
)


def utc_now():
    return datetime.now(timezone.utc)


def normalize(raw, retrieved, now, *, source):
    identities = [station["id"] for station in raw["stations"]]
    by_id = {station["id"]: station.get("sensorValues", []) for station in raw["stations"]}
    stations = []
    for station_id, name in STATIONS:
        values = by_id.get(station_id, []) if identities.count(station_id) == 1 else []
        directions = []
        for direction, flow_id, speed_id in ((1, 5116, 5122), (2, 5119, 5125)):
            row = {"direction": direction, "quality": "OK"}
            stale, invalid = False, False
            for metric, key, number, unit in (("flow", "flow_veh_h", flow_id, "kpl/h"),
                                               ("speed", "speed_kmh", speed_id, "km/h")):
                row.update({key: None, f"{metric}_measured_at": None})
                matches = [sensor for sensor in values if isinstance(sensor, dict) and sensor.get("id") == number]
                try:
                    if len(matches) != 1:
                        raise ValueError("Missing or duplicate sensor")
                    sensor = matches[0]
                    stamp = sensor["measuredTime"]
                    measured = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                    age = (now - measured).total_seconds()
                    value = sensor["value"]
                    if (sensor["stationId"] != station_id or sensor["unit"] != unit
                            or type(value) not in (int, float) or not math.isfinite(value)
                            or value < 0 or (metric == "speed" and value > 250) or age < -30):
                        raise ValueError("Invalid sensor value, timestamp or unit")
                    row.update({key: value, f"{metric}_measured_at": stamp})
                    stale |= age > MAX_AGE_SECONDS
                except (AttributeError, KeyError, TypeError, ValueError):
                    invalid = True
            no_traffic = row["flow_veh_h"] == 0
            # 0대 측정에 남아 있는 마지막 차량 속도를 현재값으로 표시하지 않는다.
            if no_traffic:
                row["speed_kmh"] = None
            row["quality"] = "INVALID" if invalid else "STALE" if stale else "NO_TRAFFIC" if no_traffic else "OK"
            directions.append(row)
        qualities = {row["quality"] for row in directions}
        status = "INVALID" if "INVALID" in qualities else "STALE" if "STALE" in qualities else "LIVE"
        if source == "recorded":
            status = "REPLAY" if status == "LIVE" else "REPLAY_" + status
        stations.append({"station_id": station_id, "name": name, "status": status, "directions": directions})
    return {"source": source, "source_url": SOURCE_URL, "retrieved_at": retrieved.isoformat(),
            "evaluated_at": now.isoformat(), "max_age_seconds": MAX_AGE_SECONDS, "stations": stations}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--input", type=Path, help="로컬 JSON 기록 재생")
    parser.add_argument("--evidence", type=Path, default=Path("Data/preflight_20261208/unreal/live"))
    args = parser.parse_args()
    args.evidence.mkdir(parents=True, exist_ok=True)
    # 실패한 폴링은 기존 값과 교체한다. 성공 시각을 갱신해 오래된 자료를 숨기지 않는다.
    snapshot = (None, None, "Waiting for Digitraffic")
    stopped = threading.Event()
    evidence_lock = threading.Lock()

    def refresh():
        nonlocal snapshot
        request = Request(SOURCE_URL, headers={"Accept": "application/json", "Accept-Encoding": "gzip",
                                               "Digitraffic-User": "TrafficTwin-local-validation"})
        while not stopped.is_set():
            try:
                with urlopen(request, timeout=12) as response:
                    body = response.read()
                    if response.headers.get("Content-Encoding") == "gzip":
                        body = gzip.decompress(body)
                raw, fetched = json.loads(body), utc_now()
                normalize(raw, fetched, fetched, source="digitraffic")
                snapshot = (raw, fetched, None)
                selected = {number for number, _ in STATIONS}
                evidence = {**raw, "stations": [s for s in raw["stations"] if s["id"] in selected]}
                (args.evidence / f"source_{fetched:%Y%m%dT%H%M%S%fZ}.json").write_text(
                    json.dumps(evidence, ensure_ascii=False, allow_nan=False), encoding="utf-8")
            except (OSError, EOFError, ValueError, TypeError, KeyError, AttributeError) as error:
                snapshot = (None, None, str(error))
            stopped.wait(45)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/traffic":
                self.send_error(404)
                return
            now = utc_now()
            source = "recorded" if args.input else "digitraffic"
            try:
                if args.input:
                    raw = json.loads(args.input.read_text(encoding="utf-8"))
                    fetched = datetime.fromtimestamp(args.input.stat().st_mtime, timezone.utc)
                else:
                    raw, fetched, error = snapshot
                    if error:
                        raise ValueError(error)
                payload = normalize(raw, fetched, now, source=source)
                code = 200
            except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
                code = 502
                payload = {"status": "SOURCE_ERROR", "source": source, "source_url": SOURCE_URL,
                           "error": str(error), "evaluated_at": now.isoformat()}
            body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            with evidence_lock, (args.evidence / "responses.jsonl").open("a", encoding="utf-8") as log:
                log.write(json.dumps({"http_status": code, "payload": payload}, ensure_ascii=False) + "\n")

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        print(f"Ring I observations http://127.0.0.1:{args.port}/traffic", flush=True)
        if not args.input:
            threading.Thread(target=refresh, daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stopped.set()


if __name__ == "__main__":
    main()
