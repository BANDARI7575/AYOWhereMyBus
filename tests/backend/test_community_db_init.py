"""Community database initialization uses isolated stores."""
from contextlib import closing
import gc
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from backend import release_api


class CommunityDatabaseInitializationTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.store = str(Path(folder) / 'community.sqlite')
        self.enterContext(patch.object(release_api, 'DB', self.store))

    def test_healthy_initialization_preserves_transactions(self):
        with release_api.db() as connection:
            self.assertEqual(connection.execute('PRAGMA journal_mode').fetchone()[0], 'wal')
            self.assertEqual(connection.execute('PRAGMA foreign_keys').fetchone()[0], 1)
            connection.execute("INSERT INTO reports(stop_id, text) VALUES ('1', 'Isolated fixture')")
        with release_api.db() as connection:
            self.assertEqual(connection.execute('SELECT text, category FROM reports').fetchone()[:],
                             ('Isolated fixture', 'other'))
        with self.assertRaisesRegex(RuntimeError, 'rollback fixture'):
            with release_api.db() as connection:
                connection.execute('DELETE FROM reports')
                raise RuntimeError('rollback fixture')
        with release_api.db() as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM reports').fetchone()[0], 1)

    def test_incompatible_schema_fails_repeatedly_without_a_residual_write_lock(self):
        with closing(sqlite3.connect(self.store)) as connection, connection:
            connection.execute('CREATE TABLE reports (id INTEGER PRIMARY KEY)')
            connection.execute('INSERT INTO reports VALUES (1)')
        collection_enabled = gc.isenabled()
        gc.disable()
        try:
            for _ in range(5):
                with self.assertRaisesRegex(sqlite3.OperationalError, 'no such column'):
                    release_api.db()
                with closing(sqlite3.connect(self.store, timeout=0)) as connection, connection:
                    connection.execute('BEGIN IMMEDIATE')
                    self.assertEqual(connection.execute('SELECT id FROM reports').fetchall(), [(1,)])
                    self.assertEqual(connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
                    ).fetchall(), [('reports',)])
        finally:
            if collection_enabled:
                gc.enable()

    def test_failure_before_transaction_closes_connection_and_preserves_error(self):
        failure = PermissionError('isolated chmod failure')
        opened = []
        connect = sqlite3.connect

        def observe(*args, **kwargs):
            connection = connect(*args, **kwargs)
            opened.append(connection)
            return connection

        with patch.object(release_api.sqlite3, 'connect', observe), patch.object(release_api.os, 'chmod', side_effect=failure):
            with self.assertRaises(PermissionError) as raised:
                release_api.db()
        self.assertIs(raised.exception, failure)
        self.assertEqual(len(opened), 1)
        with self.assertRaisesRegex(sqlite3.ProgrammingError, 'closed database'):
            opened[0].execute('SELECT 1')
        with release_api.db() as connection:
            self.assertEqual(connection.execute('PRAGMA quick_check').fetchone()[0], 'ok')
