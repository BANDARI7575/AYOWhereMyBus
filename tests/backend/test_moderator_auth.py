"""Moderator startup and request contracts with isolated credentials and stores."""
from contextlib import closing
import base64
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from backend import release_api
from backend.app import app
from backend.paths import PROJECT_ROOT

TOKEN = 'a-synthetic-reviewer-credential-01'
SECOND_TOKEN = 'a-synthetic-reviewer-credential-02'
REDACTION_MARKER = 'synthetic-value-that-must-not-appear-in-logs'
INVALID = (
    ('missing', {}),
    ('empty map', {'MODERATOR_TOKENS': '{}'}),
    ('malformed JSON', {'MODERATOR_TOKENS': '{"reviewer":"' + REDACTION_MARKER}),
    ('blank map', {'MODERATOR_TOKENS': ''}),
    ('invalid map type', {'MODERATOR_TOKENS': '[]'}),
    ('blank shared token', {'MODERATOR_TOKEN': '   '}),
    ('blank named token', {'MODERATOR_TOKENS': '{"reviewer":""}'}),
    ('shared placeholder', {'MODERATOR_TOKEN': 'replace-with-a-long-random-secret'}),
    ('named placeholder', {'MODERATOR_TOKENS': '{"reviewer":"GENERATE_A_RANDOM_32_BYTE_SECRET"}'}),
    ('short production token', {'MODERATOR_TOKEN': 'short-test-value'}),
    ('invalid token type', {'MODERATOR_TOKENS': '{"reviewer":42}'}),
    ('invalid name', {'MODERATOR_TOKENS': json.dumps({REDACTION_MARKER + '!': TOKEN})}),
    ('reserved audit name', {'MODERATOR_TOKEN': TOKEN, 'MODERATOR_NAME': 'system'}),
    ('blank shared name', {'MODERATOR_TOKEN': TOKEN, 'MODERATOR_NAME': ''}),
    ('orphan shared name', {'MODERATOR_NAME': 'reviewer'}),
    ('duplicate names', {'MODERATOR_TOKENS': '{"reviewer":"' + TOKEN + '","reviewer":"' + SECOND_TOKEN + '"}'}),
    ('duplicate tokens', {'MODERATOR_TOKENS': json.dumps({'reviewer': TOKEN, 'other': TOKEN})}),
    ('mixed modes', {'MODERATOR_TOKENS': json.dumps({'reviewer': TOKEN}), 'MODERATOR_TOKEN': SECOND_TOKEN}),
    ('mixed with blank shared token', {'MODERATOR_TOKENS': json.dumps({'reviewer': TOKEN}), 'MODERATOR_TOKEN': ''}),
)


class ModeratorStartupTests(unittest.TestCase):
    def test_production_launcher_validates_and_redacts_configuration(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            index = root / 'schedule.sqlite'
            with closing(sqlite3.connect(index)) as connection, connection:
                for table in ('transfers', 'frequencies', 'stops', 'trips', 'stop_times'):
                    connection.execute(f'CREATE TABLE {table} (id INTEGER)')
            key = ec.generate_private_key(ec.SECP256R1())
            private = root / 'vapid.pem'
            private.write_bytes(key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            ))
            private.chmod(0o600)
            encoded = key.public_key().public_bytes(
                serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint,
            )
            env = {
                'PRIVACY_KEY': 'synthetic-privacy-key-for-startup-test',
                'ALLOWED_HOSTS': 'localhost',
                'SUPPORT_EMAIL': 'test@example.invalid',
                'RETENTION_APPROVED': '1',
                'VAPID_PRIVATE_KEY': str(private),
                'VAPID_PUBLIC_KEY': base64.urlsafe_b64encode(encoded).decode().rstrip('='),
                'VAPID_SUBJECT': 'mailto:test@example.invalid',
                'PUSH_ENCRYPTION_KEY': Fernet.generate_key().decode(),
                'BACKUP_ENCRYPTION_KEY': Fernet.generate_key().decode(),
                'COMMUNITY_DB': str(root / 'community.sqlite'),
                'SCHEDULE_DB': str(index),
            }
            launcher = '''
from runpy import run_path
from unittest.mock import patch
with patch('os.execv') as start_gunicorn:
    run_path('scripts/ops/start_production.py', run_name='__main__')
start_gunicorn.assert_called_once()
print('Gunicorn handoff reached')
'''
            valid = (
                ('shared', {'MODERATOR_TOKEN': TOKEN}),
                ('named', {'MODERATOR_TOKENS': json.dumps({'reviewer': TOKEN, 'other': SECOND_TOKEN})}),
            )
            for accepted, cases in ((False, INVALID), (True, valid)):
                for name, credentials in cases:
                    with self.subTest(name=name):
                        result = subprocess.run(
                            [sys.executable, '-c', launcher], cwd=PROJECT_ROOT,
                            env={**env, **credentials}, text=True, capture_output=True, timeout=20,
                        )
                        output = result.stdout + result.stderr
                        for secret in (TOKEN, SECOND_TOKEN, REDACTION_MARKER):
                            self.assertNotIn(secret, output)
                        if accepted:
                            self.assertEqual(result.returncode, 0, output)
                            self.assertIn('Gunicorn handoff reached', output)
                        else:
                            self.assertNotEqual(result.returncode, 0)
                            self.assertRegex(result.stderr, r'RuntimeError: .*([Mm]oderator|MODERATOR)')
                            self.assertNotIn('Gunicorn handoff reached', output)


class ModeratorRequestTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(release_api, 'DB', str(Path(temporary) / 'community.sqlite')))
        self.enterContext(patch.dict(app.config, {'AYO_PRODUCTION': True}))
        self.client = app.test_client()
        with release_api.db() as connection:
            now = int(time.time())
            for report_id in (1, 2):
                connection.execute(
                    "INSERT INTO reports(id,stop_id,text,state,created,expires) VALUES (?,'1','Fixture','pending',?,?)",
                    (report_id, now, now + 86400),
                )

    def request(self, path, token=None, **kwargs):
        headers = {'Authorization': 'Bearer ' + token} if token is not None else {}
        return self.client.open(path, base_url='https://localhost', headers=headers, **kwargs)

    def test_every_moderation_route_denies_riders_and_incorrect_tokens(self):
        with patch.dict(os.environ, {'MODERATOR_TOKEN': TOKEN}, clear=True):
            for token in (None, REDACTION_MARKER):
                for path in ('reports', 'queue', 'summary', 'audit', 'reports/1'):
                    with self.subTest(path=path, token_supplied=token is not None):
                        options = {'method': 'POST', 'json': {'state': 'approved'}} if path == 'reports/1' else {}
                        response = self.request('/api/moderation/' + path, token, **options)
                        self.assertEqual(response.status_code, 401)
                        self.assertEqual(response.json, {'message': 'Unauthorized'})
        with release_api.db() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM reports WHERE state='pending'").fetchone()[0], 2)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM moderation_audit").fetchone()[0], 0)

    def test_bad_runtime_configuration_never_falls_back_or_logs_credentials(self):
        cases = (
            {'MODERATOR_TOKENS': '{}', 'MODERATOR_TOKEN': TOKEN},
            {'MODERATOR_TOKENS': '{"reviewer":"' + REDACTION_MARKER},
        )
        for env in cases:
            with self.subTest(conflicting='MODERATOR_TOKEN' in env), patch.dict(os.environ, env, clear=True):
                with patch.object(app.logger, 'error') as error, patch.object(app.logger, 'warning') as warning:
                    response = self.request('/api/moderation/queue', TOKEN)
                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(response.json, {'message': 'Unauthorized'})
                    error.assert_not_called()
                    warning.assert_not_called()

    def test_both_modes_moderate_and_audit_with_the_authenticated_actor(self):
        cases = (
            ({'MODERATOR_TOKEN': TOKEN, 'MODERATOR_NAME': 'shift-a'}, TOKEN, 'shift-a', 1, 'approved', 'reviewed'),
            ({'MODERATOR_TOKENS': json.dumps({'first': TOKEN, 'shift-b': SECOND_TOKEN})}, SECOND_TOKEN,
             'shift-b', 2, 'rejected', 'incorrect'),
        )
        for env, token, actor, report_id, state, reason in cases:
            with patch.dict(os.environ, env, clear=True):
                queue = self.request('/api/moderation/queue', token)
                self.assertEqual(queue.status_code, 200)
                self.assertEqual(queue.json['reviewer'], actor)
                self.assertIn(report_id, [report['id'] for report in queue.json['reports']])
                self.assertEqual(self.request('/api/moderation/reports', token).status_code, 200)
                self.assertEqual(self.request('/api/moderation/summary', token).status_code, 200)
                reviewed = self.request(f'/api/moderation/reports/{report_id}', token,
                                        method='POST', json={'state':state, 'reason':reason})
                self.assertEqual(reviewed.json, {'updated': 1})
                audit = self.request('/api/moderation/audit', token)
                latest = audit.json['actions'][0]
                self.assertEqual((latest['report_id'], latest['state'], latest['actor'], latest['reason']),
                                 (report_id, state, actor, reason))
                for response in (queue, reviewed, audit):
                    self.assertNotIn(token, response.get_data(as_text=True))
