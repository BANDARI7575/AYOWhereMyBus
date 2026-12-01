"""Rebuild a bundled GTFS index into a new private directory and compare logical data."""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.services.transit_engine import Schedule


def fingerprint(database):
    digest = hashlib.sha256()
    counts = {}
    with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as connection:
        if connection.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
            raise ValueError('GTFS index failed SQLite integrity validation.')
        for name, schema in connection.execute(
            "SELECT name, sql FROM sqlite_schema WHERE type='table' ORDER BY name"
        ):
            if not name.isascii() or not name.replace('_', '').isalnum():
                raise ValueError('Unexpected timetable table name.')
            digest.update(json.dumps([name, schema]).encode() + b'\n')
            count = 0
            for row in connection.execute(f'SELECT * FROM "{name}" ORDER BY rowid'):
                digest.update(json.dumps(row, ensure_ascii=False).encode() + b'\n')
                count += 1
            counts[name] = count
        for row in connection.execute(
            "SELECT name,sql FROM sqlite_schema WHERE type='index' ORDER BY name"
        ):
            digest.update(json.dumps(row).encode() + b'\n')
    return counts, digest.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--gtfs', type=Path, required=True)
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--reference', type=Path, help='Verified reference index in separate storage')
    args = parser.parse_args()
    os.umask(0o077)
    directory = args.directory.resolve()
    directory.mkdir(mode=0o700)
    destination = directory / 'schedule.sqlite'
    source_hashes = {}
    for path in sorted(args.gtfs.glob('*.txt')):
        with path.open('rb') as source:
            source_hashes[path.name] = hashlib.file_digest(source, 'sha256').hexdigest()
    started = time.monotonic()
    Schedule(args.gtfs, destination).build()
    build_time = time.monotonic() - started
    counts, digest = fingerprint(destination)
    index_peak = destination.stat().st_size
    if args.reference:
        expected = fingerprint(args.reference.resolve())
    else:
        with tempfile.TemporaryDirectory(dir=directory) as alternate:
            rebuilt = Path(alternate) / 'reference.sqlite'
            Schedule(args.gtfs, rebuilt).build()
            index_peak += rebuilt.stat().st_size
            expected = fingerprint(rebuilt)
    if (counts, digest) != expected:
        raise SystemExit('Rebuilt timetable differs from the verified reference. Do not activate it.')
    print(json.dumps({
        'gtfs_sha256': source_hashes, 'build_seconds': round(build_time, 4),
        'integrity': 'ok', 'file_bytes': destination.stat().st_size, 'peak_index_bytes': index_peak,
        'coverage': Schedule(args.gtfs, destination).timetable_coverage(),
        'table_rows': counts, 'logical_sha256': digest, 'reference_match': True,
        'reference': 'provided' if args.reference else 'independent rebuild',
    }, sort_keys=True))


if __name__ == '__main__':
    main()
