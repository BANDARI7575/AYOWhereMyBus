"""Create a verified, encrypted online snapshot of the community database."""
import argparse
import base64
from contextlib import closing
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import stat
import tempfile
import time

from cryptography.fernet import Fernet, InvalidToken

MAGIC = b'AYO-COMMUNITY-1\n'
MAX_BYTES = 32 * 1024 * 1024
WARN_BYTES = 24 * 1024 * 1024
MAX_ARCHIVE = 90 * 1024 * 1024  # Also covers the legacy restore profile.
DEADLINE = 90
SQLITE_HEADER = b'SQLite format 3\x00'
IDENTIFIER = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}')
REQUIRED = {
    'reports': 'id stop_id text state created expires category',
    'votes': 'report_id voter value',
    'limits': 'identity bucket kind count',
    'moderation_audit': 'report_id state at actor reason',
    'report_flags': 'report_id identity reason created',
    'push_watches': 'id target owner payload created expires',
    'push_deliveries': 'watch_id trip_key attempted attempts state',
    'worker_status': 'name heartbeat',
}
OPTIONAL = {
    'geoapify_budget': 'day count',
    'walking_tile_budget': 'day count',
    'walking_budget': 'day count',
    'voice_admission': 'day identity count',
}

PRIMARY_KEYS = {
    'reports': ('id',), 'votes': ('report_id', 'voter'),
    'limits': ('identity', 'bucket', 'kind'), 'moderation_audit': (),
    'report_flags': ('report_id', 'identity'), 'push_watches': ('id',),
    'push_deliveries': ('watch_id', 'trip_key'), 'worker_status': ('name',),
    'geoapify_budget': ('day',), 'walking_tile_budget': ('day',),
    'walking_budget': ('day',), 'voice_admission': ('day', 'identity'),
}
INTEGER_COLUMNS = {
    'id', 'report_id', 'watch_id', 'created', 'expires', 'at', 'bucket',
    'count', 'value', 'attempted', 'attempts', 'heartbeat', 'day',
}


class BackupError(Exception):
    """An operator-safe backup failure."""


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def secret_cipher(path):
    if path is None:
        raise BackupError('A dedicated backup key file is required.')
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise BackupError('Cannot open the protected backup key file.') from None
    with os.fdopen(fd, 'rb') as key_file:
        info = os.fstat(key_file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            raise BackupError('The backup key must be a private regular file.')
        raw = key_file.read(129)
    if len(raw) > 128:
        raise BackupError('The backup key is malformed.')
    key = raw.strip()
    if not re.fullmatch(rb'[A-Za-z0-9_-]{43}=', key) or base64.urlsafe_b64encode(
        base64.urlsafe_b64decode(key)
    ) != key:
        raise BackupError('The backup key is malformed.')
    return Fernet(key)


def schema_fingerprint(connection):
    connection.execute('PRAGMA trusted_schema=OFF')
    objects = connection.execute(
        'SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY type, name'
    ).fetchall()
    tables = set()
    for kind, name, table, sql in objects:
        if kind == 'index' and table in REQUIRED.keys() | OPTIONAL.keys():
            continue
        fields = REQUIRED.get(name) or OPTIONAL.get(name)
        if kind != 'table' or not fields or not sql.upper().startswith('CREATE TABLE '):
            raise BackupError('Unsupported community schema.')
        columns = connection.execute('SELECT name, type, pk, hidden FROM pragma_table_xinfo(?)',
                                     (name,)).fetchall()
        expected = {(field, 'INTEGER' if field in INTEGER_COLUMNS else 'TEXT', 0)
                    for field in fields.split()}
        primary = tuple(column for _, column in sorted((pk, col) for col, _, pk, _ in columns if pk))
        if {(col, affinity.upper(), hidden) for col, affinity, _, hidden in columns} != expected or (
            primary != PRIMARY_KEYS[name]
        ):
            raise BackupError('Unsupported community schema.')
        tables.add(name)
    if not REQUIRED.keys() <= tables:
        raise BackupError('Required community tables are missing.')
    return sha256(json.dumps(objects, separators=(',', ':')).encode())


def standalone(data):
    if len(data) < 100 or not data.startswith(SQLITE_HEADER) or data[18:20] not in (
        b'\x01\x01', b'\x02\x02'
    ):
        raise BackupError('Invalid SQLite snapshot header.')
    # SQLite documents this conversion for deserializing complete WAL snapshots.
    if data[18:20] == b'\x02\x02':
        return data[:18] + b'\x01\x01' + data[20:]
    return data


def validate_database(data, *, legacy=False):
    with closing(sqlite3.connect(':memory:')) as connection:
        connection.deserialize(standalone(data))
        connection.execute('PRAGMA trusted_schema=OFF')
        connection.execute('PRAGMA temp_store=MEMORY')
        if legacy:
            if not connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE name='reports' AND type='table'"
            ).fetchone():
                raise BackupError('Legacy archive is not a community database.')
            fingerprint = None
        else:
            fingerprint = schema_fingerprint(connection)
        if connection.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
            raise BackupError('Snapshot failed SQLite integrity validation.')
        return fingerprint


def snapshot(source, deadline):
    captured = datetime.now(timezone.utc).isoformat()
    if time.monotonic() >= deadline:
        raise BackupError('Backup deadline exceeded.')
    if not source.is_file():
        raise BackupError('Community source is missing or is not a regular file.')
    with closing(sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True, timeout=0.25)) as reader:
        reader.execute('PRAGMA trusted_schema=OFF')
        page_size = reader.execute('PRAGMA page_size').fetchone()[0]
        if reader.execute('PRAGMA page_count').fetchone()[0] * page_size > MAX_BYTES:
            raise BackupError('Community database exceeds the supported size.')

        def progress(status, remaining, total):
            if time.monotonic() >= deadline:
                raise BackupError('Backup deadline exceeded.')
            if total * page_size > MAX_BYTES:
                raise BackupError('Community database exceeds the supported size.')

        with closing(sqlite3.connect(':memory:')) as destination:
            destination.execute('PRAGMA temp_store=MEMORY')
            destination.execute(f'PRAGMA page_size={page_size}')
            destination.execute(f'PRAGMA max_page_count={MAX_BYTES // page_size}')
            reader.backup(destination, pages=64, progress=progress, sleep=0.05)
            data = standalone(destination.serialize())
    if len(data) > MAX_BYTES:
        raise BackupError('Community database exceeds the supported size.')
    return captured, data


def decode_archive(token, cipher):
    try:
        if not token.startswith(MAGIC):
            data = cipher.decrypt(token)
            validate_database(data, legacy=True)
            return None, data
        envelope = cipher.decrypt(token[len(MAGIC):])
    except InvalidToken:
        raise BackupError('Archive authentication failed.') from None
    boundary = envelope.find(b'\n', 0, 4096)
    if boundary < 0:
        raise BackupError('Invalid backup manifest.')
    try:
        manifest = json.loads(envelope[:boundary])
        captured = datetime.fromisoformat(manifest['captured_utc'])
        completed = datetime.fromisoformat(manifest['completed_utc'])
        if captured.utcoffset() != timezone.utc.utcoffset(None) or completed.utcoffset() != (
            timezone.utc.utcoffset(None)
        ) or completed < captured:
            raise ValueError
        if type(manifest['format_version']) is not int or manifest['format_version'] != 1:
            raise ValueError
        if manifest['database_type'] != 'community' or not all(
            IDENTIFIER.fullmatch(manifest[field]) for field in ('release', 'key_id', 'sqlite_version')
        ):
            raise ValueError
        data = envelope[boundary + 1:]
        if type(manifest['original_bytes']) is not int or manifest['original_bytes'] != len(data):
            raise ValueError
    except (ValueError, TypeError, KeyError):
        raise BackupError('Invalid backup manifest.') from None
    if len(data) > MAX_BYTES or manifest.get('plaintext_sha256') != sha256(data):
        raise BackupError('Snapshot size or checksum mismatch.')
    if manifest.get('schema_fingerprint') != validate_database(data):
        raise BackupError('Snapshot schema fingerprint mismatch.')
    return manifest, data


def publish(directory_fd, target, token, cipher):
    checksum = sha256(token)
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix='.ayo-backup-', delete=False) as temporary:
        work = Path(temporary.name)
        try:
            temporary.write(token)
            temporary.flush()
            os.fsync(temporary.fileno())
            recorded = work.read_bytes()
            if sha256(recorded) != checksum:
                raise BackupError('Ciphertext checksum mismatch.')
            decode_archive(recorded, cipher)
            os.link(work.name, target.name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
            os.fsync(directory_fd)
        finally:
            work.unlink(missing_ok=True)
    return checksum


def create_backup(source, target, cipher, release, key_id, deadline):
    if not all(IDENTIFIER.fullmatch(value) for value in (release, key_id)):
        raise BackupError('Invalid release or key identifier.')
    directory_fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory_fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise BackupError('Backup directory must be private and owned by the backup user.')
        try:
            fcntl.flock(directory_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BackupError('A backup already holds the destination lock.') from None
        if target.name.startswith('.ayo-backup-'):
            raise BackupError('The destination uses a reserved temporary filename.')
        for name in os.listdir(directory_fd):
            if re.fullmatch(r'\.ayo-backup-[a-z0-9_]{8}', name):
                info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
                if stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid():
                    os.unlink(name, dir_fd=directory_fd)
        if os.path.lexists(target):
            raise BackupError('Backup destination already exists.')
        captured, data = snapshot(source, deadline)
        if shutil.disk_usage(target.parent).free < len(data) * 2 + 4 * 1024 * 1024:
            raise BackupError('Insufficient free space for encrypted backup.')
        fingerprint = validate_database(data)
        manifest = {
            'format_version': 1, 'database_type': 'community',
            'captured_utc': captured, 'completed_utc': datetime.now(timezone.utc).isoformat(),
            'release': release, 'schema_fingerprint': fingerprint, 'sqlite_version': sqlite3.sqlite_version,
            'original_bytes': len(data), 'plaintext_sha256': sha256(data), 'key_id': key_id,
        }
        envelope = json.dumps(manifest, separators=(',', ':'), sort_keys=True).encode() + b'\n' + data
        token = MAGIC + cipher.encrypt(envelope)
        size = len(data)
        del data, envelope
        checksum = publish(directory_fd, target, token, cipher)
        return size, len(token), checksum
    finally:
        os.close(directory_fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--destination', required=True, type=Path)
    parser.add_argument('--key-file', required=True, type=Path)
    parser.add_argument('--release', required=True)
    parser.add_argument('--key-id', required=True)
    args = parser.parse_args()

    def timeout(*_):
        raise BackupError('Backup deadline exceeded.')

    signal.signal(signal.SIGALRM, timeout)
    signal.signal(signal.SIGTERM, timeout)
    signal.alarm(DEADLINE)
    try:
        started = time.monotonic()
        size, archive_size, checksum = create_backup(
            args.source, args.destination, secret_cipher(args.key_file),
            args.release, args.key_id, started + DEADLINE,
        )
    except BackupError as error:
        parser.exit(1, f'{error}\n')
    except (OSError, sqlite3.Error):
        parser.exit(1, 'Backup failed during database or filesystem access.\n')
    finally:
        signal.alarm(0)
    if size >= WARN_BYTES:
        print('Warning: community database is approaching the backup size limit.')
    print(f'Verified encrypted archive: {size} SQLite bytes, {archive_size} archive bytes, '
          f'SHA-256 {checksum}, {time.monotonic() - started:.3f}s')


if __name__ == '__main__':
    main()
