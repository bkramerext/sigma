"""Offline project and execution fence checks using the real collaboration DB."""

import sqlite3
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from sigma import cloud_auth, cloud_workspaces, project_collaboration, projects
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_project_fence import (
    ExecutionIdentity,
    execution_locator,
    project_admission_fence,
)


class ProjectFenceTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.workspace = cloud_workspaces.Workspace(
            "workspace", "owner-hash", root, "member@example.invalid", "owner"
        )
        self.principal = cloud_auth.Principal("owner", "member@example.invalid", "member")
        token = cloud_workspaces.bind_workspace(self.workspace)
        stack.callback(cloud_workspaces.reset, token)
        stack.enter_context(
            patch.object(cloud_auth, "current_principal", return_value=self.principal)
        )
        stack.enter_context(patch.object(cloud_workspaces, "storage_root", return_value=root))
        self.browser = BrowserAuthority("owner", "epoch", "fixture")
        self.view = projects.initialize_project(root / "fixture.sigma", "Fixture", "Question")
        self.path = self.view.path
        self.project_id = self.view.project.id
        project_collaboration.register_owner(self.view)
        self.execution = ExecutionIdentity("session", str(uuid4()))
        project_collaboration.reserve_execution_run(
            self.path,
            self.execution.kind,
            self.execution.run_id,
            0,
            model="gpt-6.1-sol",
            thinking="high",
        )
        self.locator = execution_locator(self.browser, self.path)
        self.database = root / "workspaces.sqlite3"

    def fence(self):
        return project_admission_fence(
            self.browser, self.project_id, self.path, self.execution, self.locator
        )

    def test_real_competing_acl_writer_blocked_inside_fence(self):
        with self.fence():
            db = sqlite3.connect(self.database, isolation_level=None, timeout=0)
            try:
                with self.assertRaises(sqlite3.OperationalError):
                    db.execute("BEGIN IMMEDIATE")
            finally:
                db.close()
        db = sqlite3.connect(self.database, isolation_level=None, timeout=0)
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute("ROLLBACK")
        finally:
            db.close()

    def test_discarded_or_foreign_execution_rejected(self):
        with project_collaboration._db() as db:
            db.execute(
                "UPDATE shared_run_reservations SET runner_hash='other' WHERE run_id=?",
                (self.execution.run_id,),
            )
        with self.assertRaises(projects.ProjectError), self.fence():
            self.fail("Foreign runner admitted")
        with project_collaboration._db() as db:
            db.execute(
                "UPDATE shared_run_reservations SET runner_hash=NULL,status='discarded' WHERE run_id=?",
                (self.execution.run_id,),
            )
        with self.assertRaises(projects.ProjectError), self.fence():
            self.fail("Discarded execution admitted")

    def test_reserved_session_attribution_and_foreign_or_completed_artifact(self):
        project_collaboration.note_execution_artifact_author(
            self.path, "session", self.execution.run_id, self.execution.run_id
        )
        with self.fence():
            pass
        with project_collaboration._db() as db:
            db.execute(
                "UPDATE shared_run_reservations SET artifact_id='foreign' WHERE run_id=?",
                (self.execution.run_id,),
            )
        with self.assertRaises(projects.ProjectError), self.fence():
            self.fail("Foreign artifact admitted")
        with project_collaboration._db() as db:
            db.execute(
                "UPDATE shared_run_reservations SET artifact_id=?,status='complete' WHERE run_id=?",
                (self.execution.run_id, self.execution.run_id),
            )
        with self.assertRaises(projects.ProjectError), self.fence():
            self.fail("Completed execution admitted")

    def test_project_identity_and_locator_mismatch_rejected(self):
        for project_id, locator in (("different", self.locator), (self.project_id, "other.sigma")):
            with (
                self.assertRaises(projects.ProjectError),
                project_admission_fence(
                    self.browser, project_id, self.path, self.execution, locator
                ),
            ):
                self.fail("Mismatched project admitted")


if __name__ == "__main__":
    unittest.main()
