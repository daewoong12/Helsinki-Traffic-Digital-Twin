"""실제 저장 자료로 로컬 재시작·중복·중단 복구와 운영 전제를 검사합니다."""
import gzip
import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

import psutil

from Validation.history import download_day, write_json
from Validation.network_live_server import normalize

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT/'Data/preflight_20261208/operations'


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    # 검증용 DB를 매번 새로 만들며 사용자의 운영 DB에는 접근하지 않습니다.
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    db = OUT/f'restart_{stamp}.sqlite3'
    sources = sorted((ROOT/'Data/preflight_20261208/unreal/live').glob('source_*.json'))
    if len(sources) < 2:
        raise ValueError('실제 수집 스냅샷 두 개 이상이 필요합니다.')
    connection = sqlite3.connect(db)
    connection.execute('CREATE TABLE snapshots (digest TEXT PRIMARY KEY, body TEXT NOT NULL)')
    connection.execute('CREATE TABLE interrupted (value INTEGER)')
    bodies = [(hashlib.sha256(p.read_bytes()).hexdigest(),p.read_text(encoding='utf-8')) for p in sources]
    connection.executemany('INSERT OR IGNORE INTO snapshots VALUES (?,?)',bodies)
    connection.commit()
    unique = connection.execute('SELECT count(*) FROM snapshots').fetchone()[0]
    connection.close()
    check = subprocess.run([sys.executable,'-c','import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); print(c.execute("SELECT count(*) FROM snapshots").fetchone()[0])',str(db)],capture_output=True,text=True,check=True)
    assert int(check.stdout) == unique
    connection = sqlite3.connect(db)
    before = connection.total_changes
    connection.executemany('INSERT OR IGNORE INTO snapshots VALUES (?,?)',bodies)
    duplicate_changes = connection.total_changes-before
    connection.commit()
    connection.close()
    assert duplicate_changes == 0
    # 별도 프로세스가 COMMIT 전에 갑자기 종료돼도 이전 정상 자료를 유지해야 합니다.
    crash = subprocess.run([sys.executable,'-c','import sqlite3,sys,os; c=sqlite3.connect(sys.argv[1]); c.execute("INSERT INTO interrupted VALUES (1)"); os._exit(9)',str(db)],capture_output=True)
    connection = sqlite3.connect(db)
    after_crash = connection.execute('SELECT count(*) FROM interrupted').fetchone()[0]
    integrity = connection.execute('PRAGMA integrity_check').fetchone()[0]
    connection.close()
    assert crash.returncode == 9 and after_crash == 0 and integrity == 'ok'
    source_root = ROOT/'Data/preflight_20261208/holdout/traffic'
    cached_file = source_root/'raw/raw_23011_2026-12-06.csv.gz'
    original_sha = hashlib.sha256(gzip.decompress(cached_file.read_bytes())).hexdigest()
    with patch('Validation.history.requests.get',side_effect=AssertionError('캐시 복구에서 네트워크 접근 금지')):
        reused = download_day({'id':23011,'tms_number':11},date(2026,12,6),root=source_root)
    assert reused['status'] == 'cached' and reused['sha256'] == original_sha
    timeline = []
    for path in sources:
        fetched = datetime.strptime(path.stem.removeprefix('source_'),'%Y%m%dT%H%M%S%fZ').replace(tzinfo=timezone.utc)
        payload = normalize(json.loads(path.read_text(encoding='utf-8')),fetched,fetched,source='digitraffic')
        statuses = [s['status'] for s in payload['stations']]
        timeline.append({'retrieved_utc':fetched.isoformat(),'live_stations':statuses.count('LIVE'),
                         'stale_stations':statuses.count('STALE'),'invalid_stations':statuses.count('INVALID'),
                         'snapshot_bytes':path.stat().st_size})
    first,last = (datetime.fromisoformat(timeline[i]['retrieved_utc']) for i in [0,-1])
    disk, memory = shutil.disk_usage(ROOT), psutil.virtual_memory()
    ssh = {'tested_command':'ssh -o BatchMode=yes -o ConnectTimeout=10 traffic-oracle true'}
    try:
        remote = subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=10','traffic-oracle','true'],capture_output=True,text=True,timeout=20)
        ssh.update(return_code=remote.returncode,reachable=remote.returncode==0,
                   failure_kind=None if remote.returncode==0 else 'connection_timeout' if 'timed out' in remote.stderr.lower() else 'ssh_failed')
    except (OSError,subprocess.TimeoutExpired) as error:
        ssh.update(reachable=False,failure_kind=type(error).__name__)
    docker = Path.home() / 'AppData/Local/Programs/DockerDesktop/resources/bin/docker.exe'
    docker_state = {'cli_exists':docker.exists()}
    if docker.exists():
        try:
            probe = subprocess.run([str(docker),'version','--format','{{json .Server}}'],capture_output=True,text=True,timeout=15)
            docker_state.update(server_reachable=probe.returncode==0)
        except (OSError,subprocess.TimeoutExpired):
            docker_state['server_reachable'] = False
    manifest = json.loads((source_root/'manifest.json').read_text(encoding='utf-8'))
    missing = [{'station_id':x['station_id'],'date':x['date'],'status':x['status'],'http_status':x.get('http_status')} for x in manifest if x['status'] not in {'cached','downloaded','reused'}]
    result = {'checked_utc':datetime.now(timezone.utc).isoformat(),
        'persistence_spike':{'db':str(db.relative_to(ROOT)),'input_snapshots':len(sources),'unique_bodies':unique,
            'independent_process_read_count':int(check.stdout),'duplicate_insert_count':duplicate_changes,
            'uncommitted_crash_rows_after_restart':after_crash,'sqlite_integrity':integrity,
            'historical_cache_resumed_without_network':True,'cached_body_sha256':original_sha},
        'live_collection':{'seconds_observed':(last-first).total_seconds(),'snapshots':len(timeline),
            'first_utc':first.isoformat(),'last_utc':last.isoformat(),'min_live_stations':min(r['live_stations'] for r in timeline),
            'max_live_stations':max(r['live_stations'] for r in timeline),'max_stale_stations':max(r['stale_stations'] for r in timeline),
            'bytes_written':sum(r['snapshot_bytes'] for r in timeline),'timeline':timeline},
        'hardware':{'ram_total_bytes':memory.total,'ram_available_bytes':memory.available,'disk_free_bytes':disk.free,'logical_cpus':psutil.cpu_count()},
        'remote_ssh':ssh,'docker':docker_state,'new_history_unavailable_at_fetch':missing,
        'input_contract':{'historical':'fixed 5-minute bins from daily raw vehicle records',
            'live':'moving last-five-minute computational speeds and counts extrapolated to vehicles/hour',
            'count_unit_conversion':'flow_veh_h / 12 gives last-five-minute count, only for the same sensor window',
            'equivalence_proven':False,'individual_vehicle_live_positions_available':False},
        'limits':['저장·중복·강제 중단 복구는 별도 SQLite 실험이며 운영 수집 서비스 구축 완료가 아님',
            '실제 관측 기간만 단기 가동 증거이며 주·월 단위 가용성 보장이 아님',
            '실시간 수집 중 빠진 이동창을 과거 일별 파일로 동일하게 복구할 수 있다는 증거 없음',
            '5분 이동창 끝시각과 관측소별 전송 지연을 맞춘 실시간 예측 성능은 별도 전향 시험 필요',
            '원격 연결 실패는 계정/무료서버 자체의 영구적 불가능을 뜻하지 않음']}
    write_json(OUT/'summary.json',result)
    print(json.dumps({k:v for k,v in result.items() if k!='live_collection'},ensure_ascii=False))


if __name__ == '__main__':
    main()
