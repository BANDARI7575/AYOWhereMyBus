"""Isolated encrypted recovery tests with synthetic records."""
from contextlib import closing
from pathlib import Path
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from cryptography.fernet import Fernet

from backend import release_api
from backend.services.push_service import tick
from scripts.ops import backup_community as backup
from scripts.ops import restore_backup as restore


class RestoreRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.root / 'source.sqlite'
        self.archive = self.root / 'community.enc'
        self.key = Fernet.generate_key()
        self.cipher = Fernet(self.key)
        self.destination = self.root / 'recovery' / 'community.sqlite'
        self.now = int(time.time())
        self.original = [
            (1, '1', 'Current', 'approved', self.now - 60, self.now + 60),
            (2, '1', 'Expired by cap', 'approved', self.now - 86401, self.now + 60),
            (3, '1', 'Pending', 'pending', self.now - 10, self.now + 60),
            (4, '1', 'Rejected', 'rejected', self.now - 10, self.now + 60),
        ]
        with patch.object(release_api, 'DB', str(self.source)), release_api.db() as c:
            c.executemany('INSERT INTO reports(id,stop_id,text,state,created,expires) VALUES (?,?,?,?,?,?)',
                          self.original)
            c.execute("INSERT INTO votes VALUES(1,'fixture',1)")
            c.execute("INSERT INTO moderation_audit VALUES(1,'approved',?,'staff','reviewed')",
                      (self.now - 60,))
            c.execute("INSERT INTO moderation_audit VALUES(99,'rejected',?,'staff','spam')",
                      (self.now - 120,))
            c.execute("INSERT INTO push_watches VALUES(1,'fixture','owner','test',?,?)",
                      (self.now, self.now + 3600))
            c.execute("INSERT INTO push_deliveries VALUES(1,'trip',?,1,'sent')", (self.now,))
            c.execute("INSERT INTO worker_status VALUES('push',?)", (self.now,))
            c.execute("INSERT INTO limits VALUES('active',?,'read',17)", (self.now // 60,))
            c.execute("INSERT INTO limits VALUES('stale',?,'read',17)", (self.now // 60 - 30,))
        backup.create_backup(self.source, self.archive, self.cipher, 'release-a', 'key-a',
                             time.monotonic() + 10)

    def restore(self, source=None, release='release-a', key=None, legacy=False, default_key=True):
        args = [sys.executable, 'scripts/ops/restore_backup.py', '--source', str(source or self.archive),
                '--destination', str(self.destination), '--release', release]
        if legacy:
            args.append('--allow-legacy')
        env = dict(os.environ)
        env.pop('BACKUP_ENCRYPTION_KEY', None)
        if default_key or key is not None:
            env['BACKUP_ENCRYPTION_KEY'] = (key or self.key).decode()
        return subprocess.run(args, env=env, capture_output=True, text=True)

    def test_older_recovery_point_preserves_moderation_and_clears_external_state(self):
        # Simulate newer activity after the recovery point, then leave the original untouched.
        with closing(sqlite3.connect(self.source)) as original, original:
            original.execute("UPDATE reports SET state='rejected' WHERE id=1")
        baseline = self.source.read_bytes()
        archive = self.archive.read_bytes()
        result = self.restore()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Reconcile moderation', result.stdout)
        self.assertEqual(self.destination.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.destination.stat().st_mode & 0o777, 0o600)
        with closing(sqlite3.connect(self.destination)) as c:
            self.assertEqual(c.execute('SELECT id,stop_id,text,state,created,expires FROM reports '
                                       'ORDER BY id').fetchall(), self.original)
            self.assertEqual(c.execute('SELECT report_id,state FROM moderation_audit ORDER BY report_id').fetchall(),
                             [(1, 'approved'), (99, 'rejected')])
            for table in ('push_watches', 'push_deliveries', 'worker_status'):
                self.assertEqual(c.execute(f'SELECT count(*) FROM {table}').fetchone(), (0,))
            self.assertEqual(c.execute('SELECT identity,count FROM limits').fetchall(), [('active', 17)])
            self.assertEqual(c.execute('SELECT count FROM geoapify_budget').fetchone(), (500,))
            self.assertEqual(c.execute('SELECT count FROM walking_tile_budget').fetchone(), (1200,))
        self.assertEqual(self.source.read_bytes(), baseline)
        self.assertEqual(self.archive.read_bytes(), archive)
        with patch.object(release_api, 'DB', str(self.destination)), patch(
            'backend.services.push_service.send', side_effect=AssertionError('Unexpected delivery')
        ) as sender:
            self.assertEqual(tick(release_api.db, None, None, sender=sender, now=self.now), 0)
            sender.assert_not_called()
        self.assertNotEqual(self.restore().returncode, 0)

    def test_wrong_missing_corrupt_truncated_or_incompatible_input(self):
        bad = self.root / 'broken.enc'
        archive = self.archive.read_bytes()
        for index, result in enumerate((
            self.restore(key=Fernet.generate_key()),
            self.restore(default_key=False),
            self.restore(release='release-b'),
        )):
            with self.subTest(index=index):
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(self.destination.parent.exists())
        for data in (archive[:len(archive)//2], archive[:-3]+b'bad'):
            bad.write_bytes(data)
            self.assertNotEqual(self.restore(source=bad).returncode, 0)
            self.assertFalse(self.destination.parent.exists())
        with patch.object(restore, 'MAX_ARCHIVE', 16):
            with self.assertRaisesRegex(backup.BackupError, 'exceeds'):
                restore.load_archive(self.archive, self.cipher, 'release-a', False)

    def test_legacy_and_relationship_validation(self):
        _, plain = backup.decode_archive(self.archive.read_bytes(), self.cipher)
        legacy = self.root / 'legacy.enc'
        legacy.write_bytes(self.cipher.encrypt(plain))
        self.assertNotEqual(self.restore(source=legacy).returncode, 0)
        self.assertEqual(self.restore(source=legacy, legacy=True).returncode, 0)
        with closing(sqlite3.connect(':memory:')) as c:
            c.deserialize(plain)
            c.execute("INSERT INTO votes VALUES(777,'fixture',1)")
            c.commit()
            with self.assertRaisesRegex(backup.BackupError, 'relationships'):
                restore.prepare_database(c.serialize(), self.now)
            c.execute('ALTER TABLE votes RENAME TO invalid_votes')
            with self.assertRaisesRegex(backup.BackupError, 'schema'):
                restore.prepare_database(c.serialize(), self.now)

    def test_insufficient_space_and_interrupted_publication(self):
        with patch.object(restore.shutil, 'disk_usage') as space:
            space.return_value.free = 0
            with self.assertRaisesRegex(backup.BackupError, 'Insufficient space'):
                restore.publish_new_directory(self.destination, b'fixture')
        with patch.object(restore.os, 'link', side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                restore.publish_new_directory(self.destination, b'fixture')
        self.assertFalse(self.destination.parent.exists())

    def test_existing_physical_retention_applies_to_isolated_copy(self):
        self.assertEqual(self.restore().returncode, 0)
        physically_old = self.now - 9 * 86400
        old_audit = self.now - 31 * 86400
        with closing(sqlite3.connect(self.destination)) as c, c:
            c.execute('INSERT INTO reports VALUES(5,?,?,?,?,?,?)',
                      ('1', 'Past stored retention', 'approved', physically_old, physically_old, 'other'))
            c.execute("INSERT INTO moderation_audit VALUES(5,'approved',?,'fixture','reviewed')", (old_audit,))
        env = dict(os.environ, COMMUNITY_DB=str(self.destination), AYO_ENV='production',
                   RETENTION_APPROVED='1')
        result = subprocess.run(
            [sys.executable, 'scripts/ops/community_storage.py', '--purge-expired', '--apply'],
            env=env, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        with closing(sqlite3.connect(self.destination)) as c:
            self.assertEqual(c.execute('SELECT id FROM reports ORDER BY id').fetchall(),
                             [(1,), (2,), (3,), (4,)])
            self.assertEqual(c.execute('SELECT count(*) FROM moderation_audit').fetchone(), (2,))

    def test_real_signals_at_restoration_boundaries(self):
        script = """
import os
from pathlib import Path
import signal
import sys

from scripts.ops import restore_backup as restore

phase = sys.argv.pop(1)
send = lambda sig=signal.SIGTERM: os.kill(os.getpid(), sig)
if phase == 'before-temp':
    mkdir = Path.mkdir
    def hooked(path, *args, **kwargs):
        mkdir(path, *args, **kwargs)
        send()
    Path.mkdir = hooked
elif phase == 'writing':
    original = restore.tempfile.NamedTemporaryFile
    def hooked(*args, **kwargs):
        target = original(*args, **kwargs)
        write = target.write
        def interrupted(data):
            middle = len(data)//2
            write(data[:middle])
            send(signal.SIGINT)
            write(data[middle:])
        target.write = interrupted
        return target
    restore.tempfile.NamedTemporaryFile = hooked
elif phase in ('before-link', 'repeat-before-link'):
    sync = os.fsync
    def hooked(fd):
        sync(fd)
        send()
    os.fsync = hooked
    if phase == 'repeat-before-link':
        unlink = Path.unlink
        def again(path, *args, **kwargs):
            send(signal.SIGINT)
            unlink(path, *args, **kwargs)
        Path.unlink = again
elif phase == 'after-link':
    link = os.link
    def hooked(source, final):
        link(source, final)
        assert os.path.samefile(source, final)
        send()
    os.link = hooked
elif phase in ('before-unlink', 'during-unlink', 'repeat'):
    unlink = Path.unlink
    def hooked(path, *args, **kwargs):
        if phase == 'before-unlink':
            send()
        elif phase == 'repeat':
            send(signal.SIGINT)
            send(signal.SIGTERM)
        unlink(path, *args, **kwargs)
        if phase == 'during-unlink':
            send(signal.SIGINT)
    Path.unlink = hooked
elif phase == 'after-cleanup':
    publish = restore.publish_new_directory
    def hooked(*args, **kwargs):
        publish(*args, **kwargs)
        send()
    restore.publish_new_directory = hooked
previous = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
try:
    sys.exit(restore.main())
finally:
    assert all(signal.getsignal(s) == handler for s, handler in previous.items())
"""
        archive = self.archive.read_bytes()
        baseline = self.source.read_bytes()
        phases = {
            'before-temp': (143, False),
            'writing': (130, False),
            'before-link': (143, False),
            'repeat-before-link': (143, False),
            'after-link': (143, True),
            'before-unlink': (143, True),
            'during-unlink': (130, True),
            'after-cleanup': (143, True),
            'repeat': (130, True),
        }
        for phase, (status, published) in phases.items():
            with self.subTest(phase=phase):
                destination = self.root / phase / 'community.sqlite'
                completed = subprocess.run([
                    sys.executable, '-W', 'always::ResourceWarning', '-c', script, phase,
                    '--source', str(self.archive), '--destination', str(destination),
                    '--release', 'release-a',
                ], env=dict(os.environ, BACKUP_ENCRYPTION_KEY=self.key.decode()),
                    capture_output=True, text=True, timeout=10)
                self.assertEqual(completed.returncode, status, completed.stderr)
                self.assertEqual(completed.stdout, '')
                self.assertIn('Restore interrupted', completed.stderr)
                self.assertNotIn('ResourceWarning', completed.stderr)
                self.assertEqual(destination.exists(), published)
                self.assertEqual(list(destination.parent.glob('.restore-*')), [])
                if published:
                    self.assertEqual(destination.parent.stat().st_mode & 0o777, 0o700)
                    self.assertEqual(destination.stat().st_mode & 0o777, 0o600)
                    self.assertEqual(destination.stat().st_nlink, 1)
                    with closing(sqlite3.connect(destination)) as c:
                        self.assertEqual(c.execute('PRAGMA integrity_check').fetchone(), ('ok',))
                        self.assertEqual(c.execute('SELECT id,stop_id,text,state,created,expires '
                                                   'FROM reports ORDER BY id').fetchall(), self.original)
                else:
                    self.assertFalse(destination.parent.exists())
                self.assertEqual(self.archive.read_bytes(), archive)
                self.assertEqual(self.source.read_bytes(), baseline)
