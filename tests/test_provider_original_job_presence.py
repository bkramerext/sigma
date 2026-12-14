"""Read-only original identity presence, including orphaned local evidence."""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sigma import cloud_research
from sigma.provider_settlement_proof import read_original_job_presence


class OriginalJobPresenceTests(unittest.TestCase):
    def test_read_only_presence_and_orphans(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ledger.sqlite"
            with patch.object(cloud_research, "_database", return_value=path):
                self.assertEqual(read_original_job_presence(session_id="run"), "unavailable")
                self.assertFalse(path.exists())
                with sqlite3.connect(path) as db:
                    db.execute("CREATE TABLE jobs(session_id TEXT)")
                    db.execute("CREATE TABLE calls(session_id TEXT)")
                self.assertEqual(read_original_job_presence(session_id="run"), "absent")
                for table, column in (
                    ("jobs", "session_id"),
                    ("calls", "session_id"),
                    ("admitted_research_jobs_v1", "session_id"),
                    ("provider_job_caps_v1", "job_id"),
                    ("provider_job_input_caps_v1", "job_id"),
                    ("provider_job_input_policy_v1", "job_id"),
                    ("admitted_research_auxiliary_intents_v1", "session_id"),
                ):
                    with self.subTest(table=table):
                        with sqlite3.connect(path) as db:
                            db.execute(f"CREATE TABLE IF NOT EXISTS {table}({column} TEXT)")
                            db.execute(f"INSERT INTO {table} VALUES ('run')")
                        before = path.read_bytes()
                        self.assertEqual(read_original_job_presence(session_id="run"), "present")
                        self.assertEqual(read_original_job_presence(session_id="other"), "absent")
                        self.assertEqual(path.read_bytes(), before)
                        with sqlite3.connect(path) as db:
                            db.execute(f"DELETE FROM {table}")
                with sqlite3.connect(path) as db:
                    db.execute("CREATE TABLE provider_attempts_v1(job_id TEXT,operation_id TEXT)")
                    db.execute("INSERT INTO provider_attempts_v1 VALUES ('other','run')")
                self.assertEqual(read_original_job_presence(session_id="run"), "present")
                with sqlite3.connect(path) as db:
                    db.execute("DROP TABLE provider_attempts_v1")
                    db.execute("CREATE TABLE provider_attempts_v1(unexpected TEXT)")
                self.assertEqual(read_original_job_presence(session_id="run"), "unavailable")
