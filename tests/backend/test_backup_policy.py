"""Backup policy cases use private synthetic storage and authenticated test archives."""
from contextlib import closing, redirect_stdout
from datetime import datetime, timezone
import io
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import subprocess
import sys
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from cryptography.fernet import Fernet

from backend import release_api
from scripts.ops import backup_community as backup, backup_policy as policy
from scripts.ops import restore_backup
from scripts.ops import run_backup_containers
from scripts.ops.backup_s3 import S3, ObjectInfo


class BackupPolicyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.dest = self.root/'archives'
        self.dest.mkdir(mode=0o700)
        self.source = self.root/'synthetic.sqlite'
        self.key = Fernet.generate_key()
        self.fernet = Fernet(self.key)
        self.keys = {'fixture': self.fernet}
        self.now = int(time.time())
        with patch.object(release_api, 'DB', str(self.source)), release_api.db() as c:
            c.execute("INSERT INTO reports(text) VALUES('Synthetic recovery record')")
        target = self.root/'seed.enc'
        backup.create_backup(self.source, target, self.fernet, 'fixture-release', 'fixture',
                             time.monotonic()+5)
        self.manifest, self.data = backup.decode_archive(target.read_bytes(), self.fernet)

    def make(self, name, captured):
        instant = datetime.fromtimestamp(captured, timezone.utc).isoformat()
        manifest = {**self.manifest, 'captured_utc': instant, 'completed_utc': instant}
        payload = json.dumps(manifest).encode()+b'\n'+self.data
        archive = self.dest/name
        archive.write_bytes(backup.MAGIC+self.fernet.encrypt(payload))
        archive.chmod(0o600)
        return archive

    def test_retention_uses_authenticated_capture_and_preserves_newest(self):
        now = self.now // policy.DAY * policy.DAY + 100
        inputs = [
            ('community-20000101T000000Z.sqlite.enc', now),
            ('community-20000101T003000Z.sqlite.enc', now-2*policy.DAY),
            ('community-20000101T010000Z.sqlite.enc', now-2*policy.DAY-1),
            ('pre-release-20000101T010010Z.sqlite.enc', now-2*policy.DAY-2),
            ('pre-release-20000101T010020Z.sqlite.enc', now-7*policy.DAY),
            ('community-20000101T010030Z.sqlite.enc', now-7*policy.DAY-1),
        ]
        paths = [self.make(*entry) for entry in inputs]
        expected = [paths[i].name for i in (0,1,4)]
        newest = backup.sha256(paths[0].read_bytes())
        unrelated = self.dest/'notes.txt'
        unrelated.write_text('unrelated')
        symlink = self.dest/'community-20000101T020000Z.sqlite.enc'
        symlink.symlink_to(unrelated)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(policy.retain(self.dest,self.keys,now)['removed'], 3)
            self.assertTrue(all(p.exists() for p in paths))
            policy.retain(self.dest,self.keys,now,apply=True,recently_verified=newest)
        self.assertEqual(sorted(p.name for p in paths if p.exists()), sorted(expected))
        self.assertTrue(symlink.is_symlink())
        self.assertEqual(unrelated.read_text(), 'unrelated')

    def test_bad_future_busy_and_stale_run_cannot_delete(self):
        now=self.now
        old=self.make('community-20000101T000000Z.sqlite.enc',now-8*policy.DAY)
        newest=self.make('community-20000101T003000Z.sqlite.enc',now)
        digest=backup.sha256(newest.read_bytes())
        with self.assertRaises(backup.BackupError):
            policy.retain(self.dest,self.keys,now,apply=True)
        with policy.directory_lock(self.dest,shared=True):
            with self.assertRaisesRegex(backup.BackupError,'busy'):
                policy.retain(self.dest,self.keys,now)
        with policy.directory_lock(self.dest):
            with self.assertRaisesRegex(backup.BackupError,'busy'):
                restore_backup.load_archive(newest,self.fernet,'fixture-release',False)
        future=self.make('community-20000101T010000Z.sqlite.enc',now+1)
        with self.assertRaisesRegex(backup.BackupError,'clock'):
            policy.retain(self.dest,self.keys,now,apply=True,recently_verified=digest)
        future.write_bytes(b'corrupt')
        with self.assertRaises(backup.BackupError):
            policy.retain(self.dest,self.keys,now,apply=True,recently_verified=digest)
        self.assertTrue(old.is_file() and newest.is_file())
        with redirect_stdout(io.StringIO()):
            only=policy.choose_retention([('old',{'captured':now-9*policy.DAY,'digest':'a'})],now)
        self.assertEqual(only[0][2],'keep')

    def test_freshness_uses_remote_snapshot_capture_and_fails_closed(self):
        now=self.now
        remote={'captured':now-2700,'completed':now-2600,'bytes':120,'digest':'a'*64}
        status={'version':1,'last_attempt':now,'remote_verified_at':now,'remote':remote,
                'local':{'captured':now,'completed':now,'bytes':123,'digest':'b'*64,
                         'database_bytes':24*1024**2}}
        self.assertEqual(policy.freshness(status,now),'warning')
        self.assertEqual(policy.freshness(status,now+900),'breach')
        self.assertEqual(policy.freshness(status,now-1),'unknown')  # Future attempt.
        self.assertEqual(policy.freshness({**status,'remote':None},now),'unknown')
        self.assertEqual(policy.freshness({**status,'remote_verified_at':None},now),'unknown')
        self.assertTrue(policy.summary(status,now)['database_near_limit'])
        self.assertNotIn('digest',json.dumps(policy.summary(status,now)))

    def test_shared_host_lock_refuses_second_wrapper_and_rotation(self):
        with patch.dict(os.environ, {'AYO_BACKUP_HOST_DIR':str(self.dest)}):
            fd = run_backup_containers.lock_invocation()
            try:
                with self.assertRaisesRegex(run_backup_containers.JobError,'active'):
                    run_backup_containers.lock_invocation()
                with self.assertRaisesRegex(backup.BackupError,'rotation deferred'):
                    policy.retain(self.dest,self.keys,self.now)
            finally:
                os.close(fd)

    def test_systemd_units_keep_half_hour_catch_up_without_physical_retention(self):
        timer = (policy.ROOT/'deploy'/'ayo-maintenance.timer').read_text()
        service = (policy.ROOT/'deploy'/'ayo-maintenance.service').read_text()
        self.assertIn('OnCalendar=*-*-* *:00,30:00 UTC',timer)
        self.assertIn('Persistent=true',timer)
        self.assertIn('backup_policy.py run --apply-retention',service)
        self.assertNotIn('purge-expired',service)
        self.assertIn('TimeoutStartSec=8min',service)

    def test_receipt_and_transport_reject_invalid_remote_configuration(self):
        with self.assertRaisesRegex(backup.BackupError,'HTTPS'):
            S3('http://localhost:8000','fixture-bucket','auto',self.root/'credentials')
        with self.assertRaisesRegex(backup.BackupError,'receipt'):
            _ = ObjectInfo('../escape', 80).key
        with patch.dict(os.environ, {'AYO_BACKUP_REMOTE_POLICY':'unreviewed'}):
            with self.assertRaisesRegex(backup.BackupError,'not been approved'):
                policy.transport(upload=True)

    def test_extended_retention_requires_review_and_clears_after_rotation(self):
        old = self.make('community-20000101T000000Z.sqlite.enc', self.now-8*policy.DAY)
        unrelated = self.dest/'unrelated.enc'
        unrelated.write_bytes(b'unrelated')
        status = {}
        report = policy.retain(self.dest, self.keys, self.now, emit=False)
        policy.track_inventory(status, report)
        exception, = policy.extension_status(status, self.now)
        self.assertEqual(exception['overdue_seconds'], policy.DAY)
        self.assertFalse(exception['newer_verified'])
        self.assertIn('notify operator', exception['operator_action'])
        self.assertTrue(old.is_file())
        digest = backup.sha256(old.read_bytes())
        deadline = datetime.fromtimestamp(self.now+3600, timezone.utc).isoformat()
        args = SimpleNamespace(digest=digest, review_by=deadline, decision_ref='incident-fixture')
        with patch.object(policy, 'keys_from_environment', return_value=self.keys), patch(
            'scripts.ops.backup_policy.time.time', return_value=self.now
        ), redirect_stdout(io.StringIO()):
            with self.assertRaises(backup.BackupError):
                policy.acknowledge_extension(self.dest, SimpleNamespace(
                    digest=digest, review_by='2020-01-01T00:00:00+00:00', decision_ref='incident-fixture'))
            policy.acknowledge_extension(self.dest,args)
        status = policy.read_status(self.dest)
        reviewed, = policy.extension_status(status, self.now)
        self.assertEqual(reviewed['review_by'], self.now+3600)
        self.assertIn('notify operator', policy.extension_status(status, self.now+3600)[0]['operator_action'])
        newest = self.make('community-20000101T010000Z.sqlite.enc', self.now-60)
        plan = policy.retain(self.dest,self.keys,self.now,emit=False)
        policy.track_inventory(status, plan)
        self.assertTrue(policy.extension_status(status,self.now)[0]['newer_verified'])
        policy.track_inventory(status,policy.retain(
            self.dest,self.keys,self.now,apply=True,recently_verified=backup.sha256(newest.read_bytes()),
            emit=False))
        self.assertEqual(policy.extension_status(status,self.now), [])
        self.assertFalse(old.exists())
        self.assertTrue(newest.exists() and unrelated.exists())

    def test_physical_only_approval_and_lock_are_independent_of_backups(self):
        cmd = [sys.executable, 'scripts/ops/maintenance.py', '--physical-only']
        env = dict(os.environ, COMMUNITY_DB=str(self.source), AYO_ENV='production',
                   AYO_BACKUP_HOST_DIR='/unavailable-backup-dir')
        env.pop('RETENTION_APPROVED', None)
        for setting in (None, 'true', '0'):
            if setting is not None:
                env['RETENTION_APPROVED'] = setting
            result = subprocess.run(cmd,env=env,capture_output=True,text=True)
            self.assertNotEqual(result.returncode,0)
            self.assertIn('RETENTION_APPROVED=1',result.stderr)
        env['RETENTION_APPROVED'] = '1'
        with (self.root/'.physical-retention.lock').open('wb') as lock:
            os.fchmod(lock.fileno(),0o600)
            fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
            duplicate = subprocess.run(cmd,env=env,capture_output=True,text=True)
            self.assertNotEqual(duplicate.returncode,0)
            self.assertIn('Physical retention failed',duplicate.stderr)
        with closing(sqlite3.connect(self.source)) as c, c:
            c.execute('UPDATE reports SET expires=?',(self.now-8*policy.DAY,))
        with patch.dict(os.environ,{'AYO_BACKUP_HOST_DIR':str(self.dest)}):
            fd=run_backup_containers.lock_invocation()
            try:
                result=subprocess.run(cmd,env=env,capture_output=True,text=True)
                self.assertEqual(result.returncode,0,result.stderr)
            finally:
                os.close(fd)
        with closing(sqlite3.connect(self.source)) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM reports').fetchone(),(0,))
        self.assertFalse((self.dest/policy.STATUS).exists())

    def test_physical_cutoffs_preserve_exact_boundary_and_audit(self):
        cutoff=self.now-7*policy.DAY
        audits=self.now-30*policy.DAY
        with closing(sqlite3.connect(self.source)) as c, c:
            c.execute('DELETE FROM reports')
            c.executemany('INSERT INTO reports(id,expires) VALUES(?,?)',
                          [(1,cutoff-1),(2,cutoff),(3,cutoff+1)])
            c.executemany('INSERT INTO moderation_audit(report_id,at) VALUES(?,?)',
                          [(1,audits-1),(2,audits),(3,audits+1)])
        script = 'import runpy,time,sys; fixed=int(sys.argv.pop(1)); time.time=lambda: fixed; runpy.run_path("scripts/ops/community_storage.py",run_name="__main__")'
        env=dict(os.environ, COMMUNITY_DB=str(self.source), AYO_ENV='production',RETENTION_APPROVED='1')
        result=subprocess.run([sys.executable,'-c',script,str(self.now),'--purge-expired','--apply'],
                              env=env,capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        with closing(sqlite3.connect(self.source)) as c:
            self.assertEqual(c.execute('SELECT id FROM reports ORDER BY id').fetchall(),[(2,),(3,)])
            self.assertEqual(c.execute('SELECT report_id FROM moderation_audit ORDER BY report_id').fetchall(),[(2,),(3,)])

    def test_physical_service_is_daily_and_runs_only_the_purge(self):
        timer=(policy.ROOT/'deploy'/'ayo-physical-retention.timer').read_text()
        service=(policy.ROOT/'deploy'/'ayo-physical-retention.service').read_text()
        self.assertIn('OnCalendar=daily',timer)
        self.assertIn('Persistent=true',timer)
        self.assertIn('maintenance.py --physical-only',service)
        self.assertNotIn('backup_policy.py',service)

    def test_physical_purge_handles_sqlite_contention_and_live_reader(self):
        cmd = [sys.executable, 'scripts/ops/maintenance.py', '--physical-only']
        env = dict(os.environ, COMMUNITY_DB=str(self.source), AYO_ENV='production',
                   RETENTION_APPROVED='1')
        with closing(sqlite3.connect(self.source)) as writer:
            writer.execute('UPDATE reports SET expires=?',(self.now-8*policy.DAY,))
            writer.commit()
            writer.execute('BEGIN IMMEDIATE')
            blocked = subprocess.run(cmd,env=env,capture_output=True,text=True,timeout=15)
            self.assertNotEqual(blocked.returncode,0)
            self.assertIn('Physical retention failed',blocked.stderr)
            self.assertEqual(writer.execute('SELECT count(*) FROM reports').fetchone(),(1,))
            writer.rollback()
        uri = self.source.as_uri()+'?mode=ro'
        with closing(sqlite3.connect(uri,uri=True)) as reader:
            reader.execute('BEGIN')
            self.assertEqual(reader.execute('SELECT count(*) FROM reports').fetchone(),(1,))
            result = subprocess.run(cmd,env=env,capture_output=True,text=True,timeout=15)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(reader.execute('SELECT count(*) FROM reports').fetchone(),(1,))
        with closing(sqlite3.connect(uri,uri=True)) as reader:
            self.assertEqual(reader.execute('SELECT count(*) FROM reports').fetchone(),(0,))

    def test_failed_backup_reports_fully_verified_old_archive_as_exception(self):
        from contextlib import redirect_stderr

        old = self.make('community-20000101T000000Z.sqlite.enc',self.now-8*policy.DAY)
        original = old.read_bytes()
        output, errors = io.StringIO(), io.StringIO()
        args = SimpleNamespace(ack_clock=False,apply_retention=True,deliver=False)
        env = {'AYO_RELEASE_ID':'fixture-release','AYO_BACKUP_KEY_ID':'fixture'}
        with patch.dict(os.environ,env), patch.object(policy,'keys_from_environment',return_value=self.keys), patch(
            'scripts.ops.backup_policy.subprocess.Popen',side_effect=OSError()
        ), redirect_stdout(output), redirect_stderr(errors):
            self.assertEqual(policy.run(self.dest,args),1)
        self.assertEqual(old.read_bytes(),original)
        self.assertIn('Operator alert',errors.getvalue())
        report=json.loads(output.getvalue())
        self.assertEqual(report['overdue_archive_count'],1)
        self.assertFalse(report['retention_exceptions'][0]['newer_verified'])
        self.assertIsNone(report['retention_exceptions'][0]['review_by'])
        self.assertEqual(report['attempt'],'running; failed')
