"""Prepare a new isolated recovery copy from an authenticated community archive."""
import argparse
from contextlib import closing
import errno
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import stat
import sys
import tempfile
import time

from cryptography.fernet import Fernet

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.ops.backup_community import (
    BackupError, IDENTIFIER, MAX_ARCHIVE, decode_archive, schema_fingerprint,
    secret_cipher, standalone,
)

from backend.services.geoapify_budget import DAILY_REQUEST_LIMIT as GEO_LIMIT
from backend.services.walking_service import DAILY_REQUEST_LIMIT as WALK_LIMIT, TILE_DAILY_LIMIT

STORAGE_RESERVE = 4 * 1024 * 1024


def load_archive(source, cipher, release, allow_legacy):
    fd = os.open(source.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BackupError('Archive storage is busy; retry after backup or retention.') from None
        return read_archive(source, cipher, release, allow_legacy)
    finally:
        os.close(fd)


def read_archive(source, cipher, release, allow_legacy):
    with os.fdopen(os.open(source, os.O_RDONLY | os.O_NONBLOCK), 'rb') as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise BackupError('Select a regular encrypted archive file.')
        token = handle.read(MAX_ARCHIVE + 1)
    if len(token) > MAX_ARCHIVE:
        raise BackupError('Backup exceeds the reviewed local restore memory profile.')
    manifest, data = decode_archive(token, cipher)
    if manifest is None and not allow_legacy:
        raise BackupError('Legacy archive requires release provenance review and --allow-legacy.')
    if manifest is not None and manifest['release'] != release:
        raise BackupError('Archive release does not match the selected recovery release.')
    return manifest, data


def prepare_database(data, now):
    with closing(sqlite3.connect(':memory:')) as connection:
        connection.deserialize(standalone(data))
        schema_fingerprint(connection)
        connection.execute('PRAGMA temp_store=MEMORY')
        connection.execute('PRAGMA foreign_keys=ON')
        if connection.execute('PRAGMA foreign_key_check').fetchone():
            raise BackupError('Archive contains invalid database relationships.')
        for child, parent, field in (
            ('votes', 'reports', 'report_id'), ('report_flags', 'reports', 'report_id'),
            ('push_deliveries', 'push_watches', 'watch_id'),
        ):
            if connection.execute(
                f'SELECT 1 FROM {child} AS c WHERE NOT EXISTS ('
                f'SELECT 1 FROM {parent} AS p WHERE p.id=c.{field}) LIMIT 1'
            ).fetchone():
                raise BackupError('Archive contains invalid database relationships.')
        # Moderation audits intentionally outlive physically removed reports.
        with connection:
            connection.execute('DELETE FROM push_deliveries')
            connection.execute('DELETE FROM push_watches')
            connection.execute('DELETE FROM worker_status')
            minute = now // 60
            connection.execute(
                "DELETE FROM limits WHERE (kind IN ('read','write','journey') AND bucket<?) "
                "OR (kind IN ('report','vote','flag','push') AND bucket<?)",
                (minute - 2, minute // 60 - 2),
            )
            # A snapshot cannot account for calls made after its capture.
            for table, limit in (
                ('geoapify_budget', GEO_LIMIT), ('walking_budget', WALK_LIMIT),
                ('walking_tile_budget', TILE_DAILY_LIMIT),
            ):
                connection.execute(f'CREATE TABLE IF NOT EXISTS {table}'
                                   '(day INTEGER PRIMARY KEY, count INTEGER NOT NULL)')
                connection.execute(
                    f'INSERT INTO {table} VALUES (?,?) ON CONFLICT(day) DO UPDATE '
                    f'SET count=max(count,excluded.count)', (now // 86400, limit),
                )
        # Remove cleared watch and delivery payloads from free pages as well.
        connection.execute('VACUUM')
        if connection.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
            raise BackupError('Prepared recovery copy failed SQLite integrity validation.')
        return connection.serialize()


def publish_new_directory(destination, data, *, check_cancelled=lambda: None):
    directory = destination.parent
    if directory == Path('.') or not directory.parent.is_dir():
        raise BackupError('Choose a new isolated directory under an existing parent.')
    if shutil.disk_usage(directory.parent).free < len(data) + STORAGE_RESERVE:
        raise BackupError('Insufficient space for the recovery copy.')
    check_cancelled()
    directory.mkdir(mode=0o700)  # Refuse every pre-existing directory, even if empty.
    temporary = None
    published = False
    try:
        check_cancelled()
        with tempfile.NamedTemporaryFile(dir=directory, prefix='.restore-', delete=False) as out:
            temporary = Path(out.name)
            # Ensure little to no plaintext is written if the filesystem cannot reserve room.
            if hasattr(os, 'posix_fallocate'):
                try:
                    os.posix_fallocate(out.fileno(), 0, len(data))
                except OSError as error:
                    if error.errno not in (errno.EOPNOTSUPP, errno.ENOSYS):
                        raise
            check_cancelled()
            out.write(data)
            check_cancelled()
            out.flush()
            os.fsync(out.fileno())
        check_cancelled()
        os.link(temporary, destination)
        published = True
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        if not published:
            directory.rmdir()
        else:
            # Sync after unlink so restart does not normally recover a second name.
            for path in (directory, directory.parent):
                fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
    check_cancelled()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--destination', type=Path, required=True, help='File in a new isolated directory')
    parser.add_argument('--release', required=True, help='Verified source release identifier')
    parser.add_argument('--allow-legacy', action='store_true', help='Attest legacy release provenance')
    parser.add_argument('--key-file', type=Path)
    args = parser.parse_args()

    received = None

    def interrupt(signum, _frame):
        # A signal may arrive between filesystem effects and Python bookkeeping,
        # or during cleanup. Record it without unwinding either operation.
        nonlocal received
        if received is None:
            received = signum

    def check_cancelled():
        if received is not None:
            raise BackupError('Restore interrupted.')

    handled = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
    previous = {signum: signal.signal(signum, interrupt) for signum in handled}
    try:
        return restore(args, parser, check_cancelled, lambda: received, handled)
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def restore(args, parser, check_cancelled, cancellation_signal, handled):
    failure = None
    try:
        if not IDENTIFIER.fullmatch(args.release):
            raise BackupError('Invalid release identifier.')
        if os.path.lexists(args.destination.parent):
            raise BackupError('Choose a new isolated directory. Existing directories are refused.')
        if args.key_file is not None:
            cipher = secret_cipher(args.key_file)
        else:
            key = os.getenv('BACKUP_ENCRYPTION_KEY')
            if not key:
                raise BackupError('A backup key file or BACKUP_ENCRYPTION_KEY is required.')
            cipher = Fernet(key.encode())
        check_cancelled()
        started = time.monotonic()
        manifest, data = load_archive(args.source, cipher, args.release, args.allow_legacy)
        loaded = time.monotonic()
        check_cancelled()
        prepared = prepare_database(data, int(time.time()))
        validated = time.monotonic()
        publish_new_directory(args.destination, prepared, check_cancelled=check_cancelled)
        published = time.monotonic()
    except BackupError as error:
        failure = str(error)
    except (OSError, ValueError, sqlite3.Error):
        failure = 'Restore failed during key, database or filesystem validation.'

    # The output decision occurs after cleanup. Signals already pending take
    # precedence over both failure diagnostics and the success receipt.
    previous_mask = signal.pthread_sigmask(signal.SIG_BLOCK, handled)
    try:
        pending = signal.sigpending().intersection(handled)
        signum = cancellation_signal() or min(pending, default=None)
        if signum is not None:
            if failure not in (None, 'Restore interrupted.'):
                print('A filesystem or validation error also occurred. Inspect the isolated path.',
                      file=sys.stderr)
            parser.exit(128 + signum,
                        'Restore interrupted. Any verified database already published was preserved.\n')
        if failure is not None:
            parser.exit(1, f'{failure}\n')
        print(json.dumps({
            'archive': 'legacy' if manifest is None else 'version 1',
            'capture_utc': None if manifest is None else manifest['captured_utc'],
            'load_and_authenticate_seconds': round(loaded - started, 4),
            'validate_and_prepare_seconds': round(validated - loaded, 4),
            'publish_seconds': round(published - validated, 4),
            'restored_bytes': len(prepared),
        }), flush=True)
        print('Isolated recovery copy prepared. Reconcile moderation before any authorized cutover.',
              flush=True)
        return 0
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)


if __name__ == '__main__':
    sys.exit(main())
