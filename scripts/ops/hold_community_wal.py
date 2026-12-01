"""Keep SQLite's WAL sidecars available during one coordinated backup."""
from contextlib import closing
from pathlib import Path
import signal
import sqlite3
import sys
import time

SOURCE = Path('/app/instance/community.sqlite')
READY = Path('/tmp/community-wal-ready')


def main():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    deadline = time.monotonic() + 10
    with closing(sqlite3.connect(SOURCE.as_uri() + '?mode=rw', uri=True, timeout=0.25)) as connection:
        connection.execute('PRAGMA query_only=ON')
        connection.execute('PRAGMA trusted_schema=OFF')
        while True:
            try:
                if connection.execute('PRAGMA journal_mode').fetchone()[0] != 'wal':
                    raise RuntimeError('Expected an existing WAL-mode database.')
                with closing(connection.execute('SELECT id FROM reports LIMIT 1')) as cursor:
                    cursor.fetchall()
                break
            except sqlite3.OperationalError as error:
                if (getattr(error, 'sqlite_errorcode', 0) & 255) not in (
                    sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED
                ) or time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)
        # The cursor is finalized before readiness. An open handle alone does
        # not retain a read transaction or pin the WAL checkpoint horizon.
        READY.touch(exist_ok=False)
        time.sleep(130)


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError, sqlite3.Error):
        sys.exit('Could not coordinate WAL availability for the existing community database.')
