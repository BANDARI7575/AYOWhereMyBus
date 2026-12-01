"""Encrypted online backups use only synthetic stores."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from cryptography.fernet import Fernet

from backend import release_api
from scripts.ops import backup_community as backup


class CommunityBackupTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.directory / 'source.sqlite'
        self.target = self.directory / 'backup.enc'
        self.key = Fernet.generate_key()
        self.cipher = Fernet(self.key)
        self.keyfile = self.directory / 'key'
        self.keyfile.write_bytes(self.key)
        self.keyfile.chmod(0o600)
        with patch.object(release_api, 'DB', str(self.source)), release_api.db() as connection:
            connection.execute("INSERT INTO reports(text) VALUES ('Synthetic')")
        self.writer = self.enterContext(closing(sqlite3.connect(self.source)))
        self.writer.execute("INSERT INTO reports(text) VALUES ('Committed in WAL')")
        self.writer.commit()

    def create(self, deadline=None):
        return backup.create_backup(
            self.source, self.target, self.cipher, 'test-release', 'test-key',
            time.monotonic() + 5 if deadline is None else deadline,
        )

    def test_verified_archive_is_standalone_and_source_is_unchanged(self):
        files = [self.source, Path(str(self.source) + '-wal')]
        before = [path.read_bytes() for path in files]
        self.assertGreater(len(before[1]), 0)
        prior_names = set(self.directory.iterdir())
        size, archive_size, digest = self.create()
        self.assertEqual(set(self.directory.iterdir()) - prior_names, {self.target})
        self.assertEqual(before, [path.read_bytes() for path in files])
        encoded = self.target.read_bytes()
        self.assertEqual(self.target.stat().st_mode & 0o777, 0o600)
        self.assertEqual((len(encoded), backup.sha256(encoded)), (archive_size, digest))
        self.assertNotIn(b'Synthetic', encoded)
        manifest, plain = backup.decode_archive(encoded, self.cipher)
        self.assertEqual(manifest['original_bytes'], size)
        self.assertEqual(manifest['key_id'], 'test-key')
        self.assertEqual(plain[18:20], b'\x01\x01')
        with closing(sqlite3.connect(':memory:')) as snapshot:
            snapshot.deserialize(plain)
            self.assertEqual(snapshot.execute('SELECT count(*) FROM reports').fetchone(), (2,))
        destination = self.directory / 'recovery' / 'restored.sqlite'
        subprocess.run([
            sys.executable, 'scripts/ops/restore_backup.py', '--source', str(self.target),
            '--destination', str(destination), '--key-file', str(self.keyfile), '--release', 'test-release',
        ], check=True, capture_output=True)
        with closing(sqlite3.connect(destination)) as recovered:
            self.assertEqual(recovered.execute('SELECT count(*) FROM reports').fetchone(), (2,))

    def test_transaction_commits_during_chunked_wal_copy(self):
        self.writer.executemany('INSERT INTO reports(text) VALUES (hex(zeroblob(1000)))', [()] * 500)
        self.writer.commit()
        ready, committed = threading.Event(), threading.Event()

        def write():
            if ready.wait(3):
                with closing(sqlite3.connect(self.source)) as connection, connection:
                    connection.executemany("INSERT INTO reports(text) VALUES ('Atomic batch')", [()] * 10)
                committed.set()

        class CoordinatedReader(sqlite3.Connection):
            def backup(self, target, *, progress, **kwargs):
                def coordinate(status, remaining, total):
                    if remaining and not ready.is_set():
                        ready.set()
                        if not committed.wait(3):
                            raise AssertionError('The concurrent write did not commit.')
                    progress(status, remaining, total)
                super().backup(target, progress=coordinate, **kwargs)

        connect = sqlite3.connect

        def open_connection(path, *args, **kwargs):
            if str(path).startswith('file:'):
                kwargs['factory'] = CoordinatedReader
            return connect(path, *args, **kwargs)

        worker = threading.Thread(target=write)
        worker.start()
        try:
            with patch.object(backup.sqlite3, 'connect', open_connection):
                self.create()
        finally:
            worker.join()
        self.assertTrue(committed.is_set())
        _, plain = backup.decode_archive(self.target.read_bytes(), self.cipher)
        with closing(sqlite3.connect(':memory:')) as snapshot:
            snapshot.deserialize(plain)
            self.assertEqual(snapshot.execute(
                "SELECT count(*) FROM reports WHERE text='Atomic batch'"
            ).fetchone(), (10,))

    def test_missing_and_incompatible_sources(self):
        self.source = self.directory / 'missing.sqlite'
        with self.assertRaisesRegex(backup.BackupError, 'source is missing'):
            self.create()
        self.assertFalse(self.source.exists())
        with closing(sqlite3.connect(self.source)) as connection:
            connection.execute('CREATE TABLE reports(id INTEGER)')
        with self.assertRaisesRegex(backup.BackupError, 'Unsupported community schema'):
            self.create()
        self.assertFalse(self.target.exists())

    def test_missing_malformed_and_exposed_keys(self):
        with self.assertRaisesRegex(backup.BackupError, 'required'):
            backup.secret_cipher(None)
        with self.assertRaisesRegex(backup.BackupError, 'Cannot open'):
            backup.secret_cipher(self.directory / 'absent')
        self.keyfile.write_bytes(b'synthetic-invalid-key')
        with self.assertRaisesRegex(backup.BackupError, 'malformed'):
            backup.secret_cipher(self.keyfile)
        self.keyfile.chmod(0o644)
        with self.assertRaisesRegex(backup.BackupError, 'private regular file'):
            backup.secret_cipher(self.keyfile)

    def test_wrong_key_tampering_and_invalid_manifest(self):
        self.create()
        token = self.target.read_bytes()
        with self.assertRaisesRegex(backup.BackupError, 'authentication'):
            backup.decode_archive(token, Fernet(Fernet.generate_key()))
        altered = bytearray(token)
        altered[len(altered) // 2] ^= 1
        with self.assertRaisesRegex(backup.BackupError, 'authentication'):
            backup.decode_archive(bytes(altered), self.cipher)
        manifest, plain = backup.decode_archive(token, self.cipher)
        for update, message in [
            ({'format_version': True}, 'Invalid backup manifest'),
            ({'plaintext_sha256': '0' * 64}, 'checksum mismatch'),
            ({'schema_fingerprint': '0' * 64}, 'fingerprint mismatch'),
        ]:
            with self.subTest(update=update):
                payload = json.dumps({**manifest, **update}).encode() + b'\n' + plain
                with self.assertRaisesRegex(backup.BackupError, message):
                    backup.decode_archive(backup.MAGIC + self.cipher.encrypt(payload), self.cipher)

    def test_interruption_and_collision_preserve_known_good_archive(self):
        self.create()
        known_good = self.target
        baseline = known_good.read_bytes()
        with self.assertRaisesRegex(backup.BackupError, 'already exists'):
            self.create()
        self.target = self.directory / 'new.enc'
        with patch.object(backup.os, 'link', side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                self.create()
        self.assertFalse(self.target.exists())
        self.assertEqual(list(self.directory.glob('.ayo-backup-*')), [])
        self.assertEqual(known_good.read_bytes(), baseline)

    def test_stale_temporary_file_is_removed_under_lock(self):
        orphan = self.directory / '.ayo-backup-abcd1234'
        orphan.write_bytes(b'incomplete ciphertext fixture')
        self.create()
        self.assertFalse(orphan.exists())

    def test_parallel_backup_is_refused(self):
        fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            backup.fcntl.flock(fd, backup.fcntl.LOCK_EX | backup.fcntl.LOCK_NB)
            with self.assertRaisesRegex(backup.BackupError, 'destination lock'):
                self.create()
        finally:
            os.close(fd)
        self.assertFalse(self.target.exists())

    def test_low_disk_oversize_deadline_and_public_directory(self):
        with patch.object(backup.shutil, 'disk_usage') as usage:
            usage.return_value.free = 0
            with self.assertRaisesRegex(backup.BackupError, 'Insufficient free space'):
                self.create()
        with patch.object(backup, 'MAX_BYTES', 1):
            with self.assertRaisesRegex(backup.BackupError, 'supported size'):
                self.create()
        with self.assertRaisesRegex(backup.BackupError, 'deadline exceeded'):
            self.create(time.monotonic() - 1)
        self.directory.chmod(0o755)
        with self.assertRaisesRegex(backup.BackupError, 'directory must be private'):
            self.create()
        self.assertFalse(self.target.exists())

    def test_release_script_stops_before_replacing_app_when_backup_fails(self):
        fake_docker = self.directory / 'docker'
        calls = self.directory / 'calls'
        fake_docker.write_text(
            '#!/bin/sh\n'
            'echo "$*" >> "$DOCKER_CALLS"\n'
            'case " $* " in\n'
            '  *" ps --status running "*) echo ayo:aaaaaaaaaaaaaaaa ;;\n'
            '  *" run "*" backup-wal "*) exit 0 ;;\n'
            '  *" container inspect "*)\n'
            '    for value do name=$value; done\n'
            '    owner=${name#ayo-backup-}; owner=${owner%-wal}\n'
            '    printf \'%s fixture-id {"Running":true}\\n\' "$owner" ;;\n'
            '  *" run "*" backup "*) exit 17 ;;\n'
            'esac\n'
        )
        fake_docker.chmod(0o700)
        env = {
            **os.environ, 'PATH': str(self.directory) + os.pathsep + os.environ['PATH'],
            'DOCKER_CALLS': str(calls), 'AYO_RELEASE_ID': 'bbbbbbbbbbbbbbbb',
            'AYO_SOURCE_RELEASE_ID': 'aaaaaaaaaaaaaaaa', 'AYO_ENV_FILE': 'fixture.env',
            'CADDY_IMAGE': 'fixture', 'AYO_BACKUP_KEY_ID': 'fixture',
        }
        result = subprocess.run(['bash', 'deploy/release.sh', '--apply'], env=env,
                                capture_output=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn(' backup --source ', calls.read_text())
        self.assertNotIn(' up ', calls.read_text())
