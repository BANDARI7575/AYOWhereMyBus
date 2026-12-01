"""Run scheduled AYO backups, verify delivery, and retain authenticated snapshots."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.ops.backup_community import BackupError, IDENTIFIER, MAGIC, MAX_ARCHIVE, decode_archive, secret_cipher, sha256
from scripts.ops.backup_s3 import ObjectInfo, POLICY, S3
from scripts.ops.run_backup_containers import JobError, lock_invocation

DAY = 86400
NAME = re.compile(r'(?:community|pre-release)-[0-9]{8}T[0-9]{6,12}Z(?:-[0-9a-f]{32})?\.sqlite\.enc')
STATUS = '.backup-status.json'


@contextmanager
def directory_lock(directory, *, shared=False):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise BackupError('Backup directory must be private and owned by the operator UID.')
        try:
            fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BackupError('Backup storage is busy.') from None
        yield fd
    finally:
        os.close(fd)


def archive_bytes(path, *, dir_fd=None):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd), 'rb') as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.geteuid():
            raise BackupError('Archive must be a private regular file.')
        if info.st_size > MAX_ARCHIVE:
            raise BackupError('Encrypted archive exceeds its size limit.')
        data = handle.read(MAX_ARCHIVE + 1)
    if len(data) > MAX_ARCHIVE or not data.startswith(MAGIC):
        raise BackupError('Expected a bounded version 1 encrypted archive.')
    return data


def keys_from_environment():
    active = os.environ['AYO_BACKUP_KEY_ID']
    if not IDENTIFIER.fullmatch(active):
        raise BackupError('Invalid active backup key ID.')
    keys = {active: secret_cipher(Path(os.environ['AYO_BACKUP_KEY_FILE']))}
    if directory := os.environ.get('AYO_BACKUP_KEYRING'):
        with directory_lock(Path(directory), shared=True):
            for path in sorted(Path(directory).glob('*.key')):
                if not IDENTIFIER.fullmatch(path.stem) or path.stem in keys or len(keys) >= 8:
                    raise BackupError('Invalid or duplicate backup keyring entry.')
                keys[path.stem] = secret_cipher(path)
    return keys


def verify(data, keys, now):
    for key_id, cipher in keys.items():
        try:
            manifest, _ = decode_archive(data, cipher)
        except BackupError as error:
            if str(error) == 'Archive authentication failed.':
                continue
            raise
        if manifest is None or manifest['key_id'] != key_id:
            raise BackupError('Archive key ID does not match its configured key.')
        captured = datetime.fromisoformat(manifest['captured_utc']).timestamp()
        completed = datetime.fromisoformat(manifest['completed_utc']).timestamp()
        if not 0 < captured <= completed <= now:
            raise BackupError('Authenticated snapshot time is outside the accepted clock window.')
        item = ObjectInfo(sha256(data), len(data))
        return {'captured': captured, 'completed': completed, 'bytes': item.size, 'digest': item.digest,
                'database_bytes': manifest['original_bytes']}
    raise BackupError('Archive is unauthenticated or its key is unavailable.')


def check_record(record, now):
    return (isinstance(record, dict) and type(record.get('captured')) in (int, float)
            and type(record.get('completed')) in (int, float)
            and 0 < record['captured'] <= record['completed'] <= now and type(record.get('bytes')) is int
            and 0 < record['bytes'] <= MAX_ARCHIVE and isinstance(record.get('digest'), str)
            and re.fullmatch(r'[a-f0-9]{64}', record['digest']))


def freshness(status, now):
    if not isinstance(status, dict) or not status.get('version') == 1:
        return 'unknown'
    attempted = status.get('last_attempt')
    if type(attempted) not in (int,float) or not 0 < attempted <= now:
        return 'unknown'
    if not all(check_record(status.get(key), now) for key in ('local', 'remote')):
        return 'unknown'
    if status['remote']['captured'] > status['local']['captured']:
        return 'unknown'
    verified_at = status.get('remote_verified_at')
    if type(verified_at) not in (int,float) or not status['remote']['completed'] <= verified_at <= now:
        return 'unknown'
    age = now - status['remote']['captured']
    return 'breach' if age >= 3600 else 'warning' if age >= 2700 else 'fresh'


def read_status(directory):
    try:
        fd = os.open(directory / STATUS, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    with os.fdopen(fd) as handle:
        info = os.fstat(handle.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or info.st_size > 16384):
            raise BackupError('Invalid private backup status file.')
        status = json.load(handle)
    if not isinstance(status, dict) or status.get('version') != 1:
        raise BackupError('Invalid backup status version.')
    return status


def write_status(directory, value):
    with tempfile.NamedTemporaryFile(dir=directory, prefix='.backup-status-', delete=False, mode='w') as out:
        scratch = Path(out.name)
        try:
            json.dump(value, out, allow_nan=False)
            out.flush()
            os.fsync(out.fileno())
            os.replace(scratch, directory / STATUS)
            fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            scratch.unlink(missing_ok=True)


def choose_retention(records, now):
    days = set()
    plan = []
    for index, (name, record) in enumerate(sorted(
        records, key=lambda entry: (entry[1]['captured'], entry[1]['digest']), reverse=True
    )):
        age = now - record['captured']
        day = int(record['captured']) // DAY
        if age < 0:
            raise BackupError('Future-dated archive; rotation suspended.')
        if index == 0:
            plan.append((name, record, 'keep', 'newest verified recovery point'))
        elif age <= 2 * DAY:
            plan.append((name, record, 'keep', 'within 48 hours'))
        elif age <= 7 * DAY and day not in days:
            plan.append((name, record, 'keep', 'newest verified snapshot for UTC day'))
        else:
            plan.append((name, record, 'remove', 'older than seven days' if age > 7 * DAY
                         else 'superseded on UTC day'))
        days.add(day)
    return plan


@contextmanager
def rotation_lock(directory):
    try:
        invocation = lock_invocation(directory)
    except JobError as error:
        raise BackupError('An active backup owns the invocation lock; rotation deferred.') from error
    try:
        with directory_lock(directory) as fd:
            yield fd
    finally:
        os.close(invocation)


def retain(directory, keys, now, *, apply=False, recently_verified=None, emit=True):
    with rotation_lock(directory) as fd:
        records = []
        for name in sorted(os.listdir(fd)):
            if not NAME.fullmatch(name):
                continue
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode):
                continue
            data = archive_bytes(name, dir_fd=fd)
            records.append((name, verify(data, keys, now)))
        plan = choose_retention(records, now)
        if apply and (not recently_verified or not any(
            record['digest'] == recently_verified and now-record['captured'] < 3600
            for _, record, action, _ in plan if action == 'keep'
        )):
            raise BackupError('Rotation requires a recent verified recovery point.')
        overdue = []
        newest = plan[0][1]['captured'] if plan else None
        for name, record, action, reason in plan:
            if emit:
                print(json.dumps({'archive_id': record['digest'][:16], 'action': action,
                                  'reason': reason, 'dry_run': not apply,
                                  'overdue_seconds': max(0, int(now-record['captured']-7*DAY)),
                                  'newer_verified': newest > record['captured']}))
            if apply and action == 'remove':
                os.unlink(name, dir_fd=fd)
            elif now-record['captured'] > 7 * DAY:
                overdue.append({'digest': record['digest'], 'captured': record['captured'],
                                'newer_verified': newest > record['captured']})
        if apply:
            os.fsync(fd)
        return {'evaluated': len(plan), 'removed': sum(action == 'remove' for _,_,action,_ in plan),
                'overdue': overdue}


def extension_status(status, now):
    valid = {}
    inventory = status.get('retention_inventory', [])
    if isinstance(inventory, list):
        for entry in inventory:
            if (isinstance(entry, dict) and isinstance(entry.get('digest'), str)
                    and re.fullmatch(r'[a-f0-9]{64}', entry['digest'])
                    and type(entry.get('captured')) in (int, float)
                    and 0 < entry['captured'] < now-7*DAY
                    and type(entry.get('newer_verified')) is bool):
                valid[entry['digest']] = entry
    local = status.get('local')
    if check_record(local, now) and now-local['captured'] > 7*DAY:
        valid.setdefault(local['digest'], {**local, 'newer_verified': False})
    decisions = status.get('retention_decisions')
    result = []
    for digest, entry in valid.items():
        decision = decisions.get(digest) if isinstance(decisions, dict) else None
        deadline = decision.get('review_by') if isinstance(decision, dict) else None
        reference = decision.get('reference') if isinstance(decision, dict) else None
        reviewed = (type(deadline) in (int, float) and now < deadline <= now+DAY
                    and isinstance(reference, str) and IDENTIFIER.fullmatch(reference))
        newer = entry['newer_verified'] or bool(
            check_record(local, now) and local['captured'] > entry['captured']
        )
        result.append({
            'archive_id': digest[:16], 'overdue_seconds': int(now-entry['captured']-7*DAY),
            'newer_verified': newer,
            'reason': 'rotation deferred' if newer else 'no newer verified recovery point',
            'review_by': deadline if reviewed else None,
            'operator_action': (
                'review before deadline and reconcile privacy retention'
                if reviewed else 'notify operator, reconcile privacy retention and record a decision'
            ),
        })
    return result


def track_inventory(status, plan):
    overdue = plan['overdue']
    status['retention_inventory'] = overdue[:48]  # Bounded private status; full inventory available on dry run.
    status['overdue_archive_count'] = len(overdue)
    decisions = status.get('retention_decisions', {})
    if not isinstance(decisions, dict):
        decisions = {}
    status['retention_decisions'] = {
        entry['digest']: decisions[entry['digest']] for entry in overdue[:48]
        if entry['digest'] in decisions
    }
    status['retention_inventory_verified'] = True


def acknowledge_extension(directory, args):
    now = time.time()
    deadline = datetime.fromisoformat(args.review_by)
    if deadline.utcoffset() != timezone.utc.utcoffset(None) or not now < deadline.timestamp() <= now+DAY:
        raise BackupError('Exceptional retention review must be a UTC time within the next 24 hours.')
    if not args.decision_ref or not IDENTIFIER.fullmatch(args.decision_ref):
        raise BackupError('A documented operator decision reference is required.')
    plan = retain(directory, keys_from_environment(), now, emit=False)
    if not any(entry['digest'] == args.digest for entry in plan['overdue'][:48]):
        raise BackupError('Decision requires a verified overdue archive in the reported inventory.')
    status = read_status(directory)
    status['version'] = 1
    track_inventory(status, plan)
    status.setdefault('retention_decisions', {})[args.digest] = {
        'reference': args.decision_ref, 'review_by': deadline.timestamp(),
    }
    write_status(directory, status)
    print('Exceptional retention decision recorded. Privacy reconciliation and deadline review remain required.')


@contextmanager
def operation_lock(directory):
    path = directory / '.backup-operation.lock'
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise BackupError('Invalid private backup operation lock.')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BackupError('A scheduled or retention operation already owns the lock.') from None
        yield
    finally:
        os.close(fd)


def transport(*, upload):
    if upload and os.environ.get('AYO_BACKUP_REMOTE_POLICY') != POLICY:
        raise BackupError('Off-server lifecycle and permissions have not been approved.')
    return S3(os.environ['AYO_BACKUP_S3_ENDPOINT'], os.environ['AYO_BACKUP_S3_BUCKET'],
              os.environ['AYO_BACKUP_S3_REGION'], Path(os.environ['AYO_BACKUP_S3_CREDENTIALS']))


def run(directory, args):
    now = time.time()
    status = read_status(directory)
    previous = status.get('last_attempt', now)
    if type(previous) not in (int, float) or not 0 < previous <= now:
        raise BackupError('Clock moved backwards or status is invalid; backup policy suspended.')
    rotation_hold = status.get('rotation_hold', False) or now-previous > DAY
    if args.ack_clock:
        rotation_hold = False
    status.update(version=1, rotation_hold=rotation_hold, last_attempt=now, duration_seconds=None, disk_free=shutil.disk_usage(directory).free,
                  retention='not run', attempt='running')
    write_status(directory, status)
    started = time.monotonic()
    keys = None
    inventory_checked = False
    try:
        keys = keys_from_environment()
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        name = f'community-{stamp}-{uuid.uuid4().hex}.sqlite.enc'
        release = os.environ['AYO_RELEASE_ID']
        with subprocess.Popen(
            ['bash', str(ROOT / 'deploy/backup-community.sh'), '--source', '/app/instance/community.sqlite',
             '--destination', f'/backups/{name}', '--key-file', '/run/backup.key',
             '--release', release, '--key-id', os.environ['AYO_BACKUP_KEY_ID']],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ) as backup:
            try:
                if backup.wait(timeout=180):
                    raise BackupError('Local wrapper failed.')
            except subprocess.TimeoutExpired:
                backup.terminate()
                try:
                    backup.wait(timeout=25)
                except subprocess.TimeoutExpired:
                    backup.kill()
                    backup.wait()
                raise
        with directory_lock(directory, shared=True):
            data = archive_bytes(directory / name)
            record = verify(data, keys, time.time())
            status['local'] = record
            status['attempt'] = 'local verified'
            write_status(directory, status)
            if args.deliver:
                item = ObjectInfo(record['digest'], record['bytes'])
                transport(upload=True).deliver(item, data, directory)
                status['remote'] = record
                status['remote_verified_at'] = time.time()
                status['attempt'] = 'off-server verified'
        if args.apply_retention:
            if rotation_hold:
                status['retention'] = 'clock review required'
                raise BackupError('Rotation remains suspended until a clock review is acknowledged.')
            plan = retain(directory, keys, time.time(), apply=True, recently_verified=record['digest'])
            status['retention'] = {k: plan[k] for k in ('evaluated', 'removed')}
            track_inventory(status, plan)
            inventory_checked = True
        status['consecutive_failures'] = 0
        return 0
    except (BackupError, KeyError, OSError, ValueError, sqlite3.Error, subprocess.SubprocessError):
        previous_failures = status.get('consecutive_failures')
        status['consecutive_failures'] = previous_failures + 1 if (
            type(previous_failures) is int and previous_failures >= 0
        ) else 1
        status['attempt'] += '; failed'
        return 1
    finally:
        if not inventory_checked:
            try:
                track_inventory(status, retain(directory, keys or keys_from_environment(),
                                                time.time(), emit=False))
            except (BackupError, KeyError, OSError, ValueError, sqlite3.Error):
                status['retention_inventory_verified'] = False
        status['duration_seconds'] = round(time.monotonic()-started, 3)
        write_status(directory, status)
        report = summary(status, time.time())
        if report['retention_exceptions']:
            print('Operator alert: archive retention exception requires privacy reconciliation.',
                  file=sys.stderr)
        if not report['retention_inventory_verified']:
            print('Operator alert: backup retention inventory could not be verified.', file=sys.stderr)
        print(json.dumps(report))


def summary(status, now):
    # Deliberately omit paths, object keys, credentials and digests.
    public = {
        key: status.get(key) if type(status.get(key)) in (int, float)
        and 0 <= status[key] and math.isfinite(status[key]) else None
        for key in ('last_attempt', 'duration_seconds', 'disk_free', 'consecutive_failures',
                    'remote_verified_at')
    }
    attempts = ('running', 'local verified', 'off-server verified',
                'running; failed', 'local verified; failed', 'off-server verified; failed')
    public['attempt'] = status.get('attempt') if status.get('attempt') in attempts else None
    rotation = status.get('retention')
    public['retention'] = (
        {k: rotation[k] for k in ('evaluated', 'removed')}
        if isinstance(rotation, dict) and all(type(rotation.get(k)) is int
                                             for k in ('evaluated', 'removed'))
        else rotation if rotation in ('not run', 'clock review required') else None
    )
    for label in ('local', 'remote'):
        record = status.get(label)
        public[label] = {k: record[k] for k in ('captured', 'completed', 'bytes')} if check_record(record, now) else None
    size = (status.get('local') or {}).get('database_bytes') if public['local'] else None
    public['database_near_limit'] = type(size) is int and size >= 24*1024**2
    public['off_server_freshness'] = freshness(status, now)
    public['retention_exceptions'] = extension_status(status, now)
    count = status.get('overdue_archive_count')
    public['overdue_archive_count'] = max(len(public['retention_exceptions']),
                                          count if type(count) is int and count >= 0 else 0)
    public['retention_inventory_verified'] = status.get('retention_inventory_verified') is True
    return public


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['run','retain','status','retrieve','ack-retention'])
    parser.add_argument('--deliver', action='store_true')
    parser.add_argument('--ack-clock', action='store_true', help='Resume rotation after checking UTC time')
    parser.add_argument('--apply-retention', action='store_true')
    parser.add_argument('--digest')
    parser.add_argument('--review-by')
    parser.add_argument('--decision-ref')
    parser.add_argument('--bytes', type=int)
    parser.add_argument('--destination', type=Path)
    args = parser.parse_args()
    if args.action == 'run' and os.environ.get('AYO_BACKUP_DELIVER') == '1':
        args.deliver = True
    try:
        directory = Path(os.environ['AYO_BACKUP_HOST_DIR'])
        with directory_lock(directory, shared=True):
            if args.action == 'status':
                result = summary(read_status(directory), time.time())
                print(json.dumps(result))
                return 0 if (result['off_server_freshness'] == 'fresh'
                             and result['consecutive_failures'] == 0
                             and result['retention_inventory_verified']
                             and not result['overdue_archive_count']) else 1
        with operation_lock(directory):
            if args.action == 'run':
                return run(directory, args)
            if args.action == 'ack-retention':
                if not args.review_by:
                    raise BackupError('A UTC review deadline is required.')
                acknowledge_extension(directory, args)
                return 0
            if args.action == 'retain':
                if args.apply_retention:
                    raise BackupError('Apply retention only after a verified scheduled run.')
                retain(directory, keys_from_environment(), time.time())
                return 0
            if not args.digest or args.bytes is None or args.destination is None:
                raise BackupError('Retrieval requires an object digest, size and new ciphertext path.')
            item = ObjectInfo(args.digest, args.bytes)
            with directory_lock(args.destination.parent, shared=True):
                with tempfile.TemporaryDirectory(dir=args.destination.parent) as temporary:
                    fetched = Path(temporary) / 'archive.enc'
                    os.chmod(fetched.parent, 0o700)
                    data = transport(upload=False).download(item, fetched)
                    verify(data, keys_from_environment(), time.time())
                    fetched.chmod(0o600)
                    with fetched.open('rb') as handle:
                        os.fsync(handle.fileno())
                    os.link(fetched, args.destination)
                    fd = os.open(args.destination.parent, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(fd)
                    finally:
                        os.close(fd)
            print('Retrieved ciphertext authenticated. Use restore_backup.py with a new isolated directory.')
            return 0
    except (BackupError, KeyError, OSError, ValueError, sqlite3.Error):
        if args.action == 'status':
            print(json.dumps(summary({}, time.time())))
        print('Backup policy operation failed. Check protected configuration and storage.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    os.umask(0o077)
    sys.exit(main())
