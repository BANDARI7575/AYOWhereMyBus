"""Run in a network-disabled AYO image with separate synthetic source/recovery volumes."""
from contextlib import ExitStack, closing
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import resource
import select
import secrets
import signal
import shutil
import sqlite3
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from cryptography.fernet import Fernet

sys.path.insert(0, '/app')
from backend import release_api
from backend.services.transit_engine import Schedule, TZ, service_epoch
from scripts.ops.backup_community import create_backup

SOURCE, RECOVERY = Path('/original'), Path('/recovery')
assert SOURCE.stat().st_dev != RECOVERY.stat().st_dev or SOURCE.stat().st_ino != RECOVERY.stat().st_ino
assert not list(SOURCE.iterdir()) and not list(RECOVERY.iterdir())
started = time.monotonic()
assert len(sys.argv) == 2
release = sys.argv[1]
key = Fernet.generate_key()
key_file = SOURCE / 'key'
key_file.write_bytes(key)
key_file.chmod(0o600)
archive = SOURCE / 'community.enc'
source_db = SOURCE / 'community.sqlite'
release_api.DB = str(source_db)
now = int(time.time())
with release_api.db() as connection:
    connection.executemany(
        'INSERT INTO reports VALUES(?,?,?,?,?,?,?)',
        [(1,'15','Synthetic current','approved',now-20,now+3600,'other'),
         (2,'15','Synthetic expired','approved',now-86401,now+3600,'other'),
         (3,'15','Synthetic pending','pending',now-20,now+3600,'other'),
         (4,'15','Synthetic rejected','rejected',now-20,now+3600,'other')],
    )
    connection.execute("INSERT INTO moderation_audit VALUES(1,'approved',?,'fixture','reviewed')", (now,))
    connection.execute("INSERT INTO push_watches VALUES(1,'offline','fixture','never send',?,?)", (now, now+3600))
    connection.execute("INSERT INTO push_deliveries VALUES(1,'fixture-trip',?,1,'sent')", (now,))
    connection.execute("INSERT INTO worker_status VALUES('push',?)", (now,))
create_backup(source_db, archive, Fernet(key), release, 'fixture', time.monotonic()+10)
# Original remains available and unchanged while recovery proceeds.
original_hash = hashlib.sha256(source_db.read_bytes()).hexdigest()
recovery_started = time.monotonic()
retrieved = RECOVERY / 'retrieved.enc'
shutil.copyfile(archive, retrieved)
retrieved.chmod(0o600)
retrieval = time.monotonic() - recovery_started

def python(script, *args, **kwargs):
    return subprocess.run([sys.executable, script, *map(str, args)], check=True, text=True,
                          capture_output=True, **kwargs).stdout

corrupt = RECOVERY / 'corrupt-fixture.sqlite'
corrupt.write_bytes(b'synthetic corruption')
with closing(sqlite3.connect(corrupt)) as broken:
    try:
        broken.execute('PRAGMA integrity_check').fetchall()
    except sqlite3.DatabaseError:
        pass
    else:
        raise AssertionError('The deliberately corrupt database was accepted.')

failed = RECOVERY / 'failed-release' / 'community.sqlite'
rejected = subprocess.run([sys.executable,'scripts/ops/restore_backup.py','--source',str(retrieved),
                           '--destination',str(failed),'--key-file',str(key_file),
                           '--release','wrong-release'], capture_output=True, check=False)
assert rejected.returncode and not failed.parent.exists()
interrupted = RECOVERY / 'interrupted' / 'community.sqlite'
child = subprocess.Popen([sys.executable, '-c',
    'import os, sys; from scripts.ops import restore_backup as r; '
    'sync=os.fsync; '
    'r.os.fsync=lambda fd: (sync(fd), print("before publication", flush=True), sys.stdin.readline()); '
    'r.main()',
    '--source', str(retrieved), '--destination', str(interrupted),
    '--key-file', str(key_file), '--release', release],
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
try:
    assert select.select([child.stdout], [], [], 8)[0]
    assert child.stdout.readline().strip() == 'before publication'
    child.send_signal(signal.SIGTERM)
    _, error = child.communicate(input='continue\n', timeout=5)
    assert child.returncode == 143 and 'Restore interrupted' in error and not interrupted.parent.exists()
finally:
    if child.poll() is None:
        child.kill()
        child.communicate()
print('fault drills: corrupt database, incompatible release, pre-publication SIGTERM', flush=True)

target = RECOVERY / 'isolated' / 'community.sqlite'
output = python('scripts/ops/restore_backup.py', '--source', retrieved, '--destination', target,
                '--key-file', key_file, '--release', release)
print('restore', output.splitlines()[0], flush=True)
schedule_dir = RECOVERY / 'index'
schedule_result = python('scripts/ops/verify_schedule_recovery.py', '--gtfs', '/app/data/google_transit',
                         '--directory', schedule_dir)
print('schedule', schedule_result.strip(), flush=True)
db = schedule_dir / 'schedule.sqlite'
schedule = Schedule('/app/data/google_transit', db)
today = datetime.now(TZ)
active = schedule.services(today.date())
assert active
with schedule.connect() as connection:
    rows = connection.execute(
        "SELECT t.service_id,a.stop_id,b.stop_id,a.departure_time FROM trips t "
        "JOIN stop_times a USING(trip_id) JOIN stop_times b ON b.trip_id=t.trip_id "
        "AND CAST(b.stop_sequence AS INT)=CAST(a.stop_sequence AS INT)+1 "
        "WHERE a.departure_time BETWEEN '07:00:00' AND '22:00:00' AND a.stop_id != b.stop_id"
    )
    for service, origin, destination, clock in rows:
        epoch = service_epoch(today.date(), clock)
        if service in active and today.timestamp()+120 < epoch < today.timestamp()+5400:
            break
    else:
        raise AssertionError('No suitable scheduled sample in the recovery drill time window.')

python('scripts/ops/generate_push_keys.py', '--directory', RECOVERY/'push', '--contact',
       'synthetic@example.invalid')
env = dict(os.environ, AYO_ENV='production', AYO_PROVIDER_MODE='direct', AYO_REALTIME_ENABLED='0',
           AYO_WALKING_ENABLED='0', AYO_VOICE_SPEND_APPROVED='0', ALLOWED_HOSTS='127.0.0.1',
           RETENTION_APPROVED='1', SUPPORT_EMAIL='synthetic@example.invalid', PRIVACY_KEY=secrets.token_hex(32),
           MODERATOR_TOKEN=secrets.token_hex(32), BACKUP_ENCRYPTION_KEY=key.decode(),
           PROXY_HOPS='1', BIND_HOST='127.0.0.1', COMMUNITY_DB=str(target), SCHEDULE_DB=str(db))
env.update(line.split('=', 1) for line in (RECOVERY/'push'/'push.env').read_text().splitlines())

def request(path, data=None, auth=False):
    headers = {'X-Forwarded-Proto': 'https', 'Content-Type': 'application/json'}
    if auth:
        headers['Authorization'] = 'Bearer '+env['MODERATOR_TOKEN']
    request = Request('http://127.0.0.1:8000'+path,
                      data=None if data is None else json.dumps(data).encode(), headers=headers)
    try:
        with urlopen(request, timeout=8) as response:
            body = response.read()
            return response.status, json.loads(body) if path.startswith('/api/') else body
    except HTTPError as error:
        error.close()
        return error.code, None

def await_response(path, predicate):
    for _ in range(120):
        try:
            status, result = request(path)
            if predicate(status, result):
                return
        except OSError:
            pass
        time.sleep(0.1)
    raise AssertionError(f'Recovery service did not reach the required state at {path}')

def start(stack, script):
    child = subprocess.Popen([sys.executable, script], env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    stack.callback(stop, child)
    return child

def stop(child):
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=8)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()

with ExitStack() as stack:
    t = time.monotonic()
    app = start(stack, 'scripts/ops/start_production.py')
    await_response('/api/health', lambda status, _: status == 200)
    app_time = time.monotonic()-t
    assert request('/api/ready')[0] == 503
    t = time.monotonic()
    worker = start(stack, 'scripts/ops/run_alerts.py')
    await_response('/api/ready', lambda status, body: status == 200 and body['background_worker_healthy'])
    worker_time = time.monotonic()-t
    duplicate = subprocess.run([sys.executable,'scripts/ops/run_alerts.py'], env=env,
                               capture_output=True, timeout=5)
    assert duplicate.returncode and b'already owns' in duplicate.stderr
    t = time.monotonic()
    status, nearby = request('/api/explore/stops?lat=43.039&lon=-87.906&radius=0.5')
    assert status == 200 and nearby['stops']
    status, departures = request(f'/api/stops/{origin}/departures')
    assert status == 200 and departures['departures']
    assert all(dep['data_type']=='scheduled' for dep in departures['departures'])
    depart_at = datetime.fromtimestamp(epoch-60,TZ).isoformat()
    status, journey = request('/api/journeys?'+urlencode({'from':origin,'to':destination,'depart_at':depart_at}))
    assert status == 200 and any(leg['type']=='bus' for leg in journey['legs'])
    assert [r['id'] for r in request('/api/winter/reports')[1]['reports']]==[1]
    assert request('/api/winter/reports/nearby',{'stop_ids':['15']})[1]['count']==1
    assert request('/api/moderation/reports')[0]==401
    assert [r['id'] for r in request('/api/moderation/reports',auth=True)[1]['reports']]==[3]
    assert request('/api/moderation/reports/3',{'state':'approved'},auth=True)[1]['updated']==1
    assert request('/')[0]==200
    with closing(sqlite3.connect(target)) as connection:
        assert connection.execute('PRAGMA integrity_check').fetchone()==('ok',)
        assert connection.execute('SELECT count(*) FROM moderation_audit').fetchone()==(2,)
        for table in ('push_watches','push_deliveries'):
            assert connection.execute(f'SELECT count(*) FROM {table}').fetchone()==(0,)
    assert target.stat().st_uid==10001 and target.stat().st_mode & 0o777 == 0o600
    smoke_time = time.monotonic()-t
    stop(worker)
    assert request('/api/ready')[0] == 503
    stop(app)
    new_app = start(stack, 'scripts/ops/start_production.py')
    await_response('/api/health', lambda status, _: status == 200)
    new_worker = start(stack, 'scripts/ops/run_alerts.py')
    await_response('/api/ready', lambda status, body: status == 200 and body['background_worker_healthy'])

assert hashlib.sha256(source_db.read_bytes()).hexdigest()==original_hash
assert archive.read_bytes()==retrieved.read_bytes()
print('measurements', json.dumps({
    'retrieval_seconds': round(retrieval, 4), 'app_seconds': round(app_time,4),
    'worker_seconds': round(worker_time,4), 'smoke_seconds': round(smoke_time,4),
    'recovery_seconds_including_failure_checks': round(time.monotonic()-recovery_started,4),
    'fixture_and_recovery_seconds': round(time.monotonic()-started,4),
    'peak_cgroup_bytes': int(Path('/sys/fs/cgroup/memory.peak').read_text()),
    'peak_child_rss_kib': resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
    'final_recovery_file_bytes': sum(p.stat().st_size for p in RECOVERY.rglob('*') if p.is_file()),
}), flush=True)
