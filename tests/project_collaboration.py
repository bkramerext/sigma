"""Adversarial shared-project lease, revision, and membership tests (no provider calls)."""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
import os
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, cast
from unittest import TestCase, main
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from sigma import project_bundle
from sigma import project_collaboration as shared
from sigma.cloud_auth import Principal
from sigma.cloud_workspaces import Workspace
from sigma.projects import ProjectError


class CollaborationTests(TestCase):
    def setUp(self) -> None:
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = str(self.root / "shared.json")
        self.owner = Principal(subject="google-owner", email="owner@example.org", role="member")
        self.other = Principal(subject="google-other", email="other@example.org", role="member")
        self.outsider = Principal(
            subject="google-outsider", email="outsider@example.org", role="member"
        )
        self.workspace = Workspace(
            workspace_id="owner-workspace",
            subject_hash="owner-hash",
            path=self.root,
            email=self.owner.email,
            verified_subject=self.owner.subject,
        )
        self.clock = [1000.0]

        def connect(root: Path) -> sqlite3.Connection:
            connection = sqlite3.connect(
                root / "collaboration.sqlite3", timeout=10, isolation_level=None
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA busy_timeout=10000")
            return connection

        for target, value in (
            ("sigma.project_collaboration.cloud_workspaces.storage_root", self.root),
            ("sigma.project_collaboration.cloud_workspaces._connect", connect),
            ("sigma.project_collaboration.cloud_workspaces.current", self.workspace),
            ("sigma.project_collaboration.cloud_auth.current_principal", self.owner),
            ("sigma.project_collaboration.time.time", lambda: self.clock[0]),
            (
                "sigma.projects.inspect_project",
                lambda path: SimpleNamespace(
                    path=str(path),
                    project=SimpleNamespace(
                        id="saved-project",
                        ai_model="gpt-6.1-sol",
                        reasoning_effort="high",
                    ),
                ),
            ),
        ):
            patcher = patch(target, value) if callable(value) else patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        with shared._db() as db:
            db.execute(
                """INSERT INTO shared_projects
                (path,project_id,owner_hash,owner_email,model,thinking,last_writer,updated_at)
                VALUES (?,?,?,?,?,?,?,?)""",
                (
                    self.path,
                    "saved-project",
                    "owner-hash",
                    self.owner.email,
                    "gpt-6.1-sol",
                    "high",
                    self.owner.email,
                    self.clock[0],
                ),
            )
            db.execute(
                "INSERT INTO shared_collaborators(path,email) VALUES (?,?)",
                (self.path, self.other.email),
            )

    def test_deleted_published_paper_run_is_tombstoned_without_reusing_number(self) -> None:
        """Deleting a saved PDF must not resurrect its run as a phantom draft."""
        published_id = uuid4().hex
        published_run = uuid4().hex
        unrelated_run = uuid4().hex
        with shared._db() as db:
            for run_id, number, artifact_id in (
                (published_run, 15, published_id),
                (unrelated_run, 16, uuid4().hex),
            ):
                db.execute(
                    """INSERT INTO shared_run_reservations
                       (path, kind, run_id, number, creator_hash, creator_email,
                        model, thinking, created_at, status, artifact_id)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        self.path,
                        "paper",
                        run_id,
                        number,
                        self.workspace.subject_hash,
                        self.owner.email,
                        "fixture-model",
                        "medium",
                        self.clock[0],
                        "complete",
                        artifact_id,
                    ),
                )
        with patch("sigma.projects.project_path", return_value=Path(self.path)):
            shared.tombstone_deleted_paper_run(self.path, published_id)
            # Deleting the same id twice never changes a different reservation.
            shared.tombstone_deleted_paper_run(self.path, published_id)
        with shared._db() as db:
            deleted = db.execute(
                "SELECT number, status, artifact_id FROM shared_run_reservations WHERE run_id=?",
                (published_run,),
            ).fetchone()
            other = db.execute(
                "SELECT number, status FROM shared_run_reservations WHERE run_id=?",
                (unrelated_run,),
            ).fetchone()
        self.assertEqual(
            (deleted["number"], deleted["status"], deleted["artifact_id"]),
            (15, "discarded", published_id),
        )
        self.assertEqual((other["number"], other["status"]), (16, "complete"))

    def test_unreadable_paper_recovery_requires_completed_authorized_reservation(self) -> None:
        """Corruption cannot bypass creator, project owner or active-worker gates."""
        from sigma import papers

        paper_id, run_id = uuid4().hex, uuid4().hex
        with shared._db() as db:
            db.execute(
                """INSERT INTO shared_run_reservations
                   (path, kind, run_id, number, creator_hash, creator_email,
                    model, thinking, created_at, status, artifact_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    self.path,
                    "paper",
                    run_id,
                    19,
                    self.workspace.subject_hash,
                    self.owner.email,
                    "fixture-model",
                    "medium",
                    self.clock[0],
                    "complete",
                    paper_id,
                ),
            )
        with (
            patch("sigma.projects.project_path", return_value=Path(self.path)),
            patch.object(papers, "progress_status", return_value={"status": "complete"}),
        ):
            self.assertEqual(shared.require_unreadable_paper_manager(self.path, paper_id), run_id)
            with (
                patch.object(papers, "progress_status", return_value={"status": "active"}),
                self.assertRaisesRegex(ProjectError, "Stop this paper"),
            ):
                shared.require_unreadable_paper_manager(self.path, paper_id)
            with self.assertRaisesRegex(ProjectError, "no completed publication reservation"):
                shared.require_unreadable_paper_manager(self.path, uuid4().hex)
            colleague = Workspace(
                workspace_id="other-workspace",
                subject_hash="other-hash",
                path=self.root,
                email=self.other.email,
                verified_subject=self.other.subject,
            )
            with (
                patch(
                    "sigma.project_collaboration.cloud_workspaces.current",
                    return_value=colleague,
                ),
                patch(
                    "sigma.project_collaboration.cloud_auth.current_principal",
                    return_value=self.other,
                ),
                self.assertRaisesRegex(ProjectError, "Only the paper creator"),
            ):
                shared.require_unreadable_paper_manager(self.path, paper_id)

    def test_collaboration_reads_do_not_wait_for_sqlite_writer(self) -> None:
        """Schema DDL cannot run during ordinary read/poll requests."""
        with shared._db() as db:
            self.assertIsNotNone(db.execute("SELECT 1 FROM shared_projects LIMIT 1").fetchone())
        holder = sqlite3.connect(
            self.root / "collaboration.sqlite3", timeout=5, isolation_level=None
        )
        try:
            holder.execute("BEGIN IMMEDIATE")
            start = time.monotonic()
            with shared._db() as reader:
                self.assertIsNotNone(
                    reader.execute("SELECT 1 FROM shared_projects LIMIT 1").fetchone()
                )
            self.assertLess(
                time.monotonic() - start,
                1.0,
                "An existing collaboration read waited for a SQLite writer",
            )
        finally:
            holder.rollback()
            holder.close()

    def test_open_project_settings_does_not_take_writer_for_unchanged_digest(self) -> None:
        """Revision verification is read-only until the project actually drifts."""
        known = "a" * 64
        with shared._db() as db:
            db.execute(
                "UPDATE shared_projects SET project_sha256=? WHERE path=?",
                (known, self.path),
            )
        holder = sqlite3.connect(
            self.root / "collaboration.sqlite3", timeout=5, isolation_level=None
        )
        try:
            holder.execute("BEGIN IMMEDIATE")
            with patch.object(shared, "_project_digest", return_value=known):
                start = time.monotonic()
                summary = shared.summary(self.path, verify_revision=True)
            self.assertEqual(summary["revision"], 0)
            self.assertLess(
                time.monotonic() - start,
                1.0,
                "Opening Project Settings took the global SQLite writer lock",
            )
        finally:
            holder.rollback()
            holder.close()

    def test_spawned_async_task_does_not_inherit_parent_sqlite_transaction(self) -> None:
        """ContextVar inheritance must not permit a child task to bypass fencing."""
        with shared.write_guard(self.path):
            self.assertIsNotNone(shared._current_write_transaction())

            async def child() -> bool:
                return shared._current_write_transaction() is None

            self.assertTrue(asyncio.run(child()))

    def test_nested_fenced_checkpoint_reuses_same_project_file_lock(self) -> None:
        """Nested Paper checkpoints cannot deadlock on their own file lock."""
        from sigma.projects import project_write_lock

        @shared.fenced_checkpoint
        def checkpoint(path: str) -> str:
            return "persisted"

        with (
            patch("sigma.projects.project_path", return_value=Path(self.path)),
            project_write_lock(self.path),
            project_write_lock(self.path),
        ):
            self.assertEqual(checkpoint(self.path), "persisted")

    def test_waiting_project_lock_does_not_hold_global_writer(self) -> None:
        """The file-lock waiter must not block independent SQLite writes."""
        from sigma.projects import project_write_lock

        lock_path = self.root / ".shared.json.sigma-write.lock"
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        requested = threading.Event()
        finished = threading.Event()
        writer_finished = threading.Event()
        errors: list[BaseException] = []

        def waiting_project_writer() -> None:
            try:
                requested.set()
                with project_write_lock(self.path):
                    finished.set()
            except (OSError, sqlite3.Error, ValueError) as exc:
                errors.append(exc)
                finished.set()

        def unrelated_writer() -> None:
            try:
                with shared._db() as db:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute(
                        "UPDATE shared_projects SET revision=revision+1 WHERE path=?",
                        (self.path,),
                    )
                    db.commit()
            except (OSError, sqlite3.Error, ValueError) as exc:
                errors.append(exc)
            finally:
                writer_finished.set()

        first = threading.Thread(target=waiting_project_writer, daemon=True)
        second = threading.Thread(target=unrelated_writer, daemon=True)
        try:
            with patch("sigma.projects.project_path", return_value=Path(self.path)):
                first.start()
                self.assertTrue(requested.wait(1))
                time.sleep(0.1)
                second.start()
                self.assertTrue(
                    writer_finished.wait(1),
                    "A blocked project file lock held the global SQLite writer",
                )
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
            first.join(timeout=5)
            second.join(timeout=5)
        self.assertFalse(errors, str(errors))
        self.assertTrue(finished.is_set())

    def test_collaborator_alone_sees_shared_project_in_saved(self) -> None:
        """An invitation is durable and does not depend on owner's login session."""
        from contextlib import contextmanager

        from sigma import recents

        project_id = str(uuid4())
        with shared._db() as db:
            db.execute(
                "UPDATE shared_projects SET project_id=? WHERE path=?",
                (project_id, self.path),
            )
            db.execute("DELETE FROM shared_collaborators WHERE path=?", (self.path,))

        # Z saves N as collaborator; afterward no owner session is present.
        shared.save_settings(
            self.path,
            self.revision(),
            [self.other.email],
            "gpt-6.1-sol",
            "high",
            "Xenopus Tadpoles",
        )

        @contextmanager
        def empty_saved_index():
            yield {"version": 2, "entries": [], "pins": {}, "bootstrapped_roots": {}}

        colleague = Workspace(
            workspace_id="collaborator-workspace",
            subject_hash="collaborator-hash",
            path=self.root / "colleague",
            email=self.other.email,
            verified_subject=self.other.subject,
        )
        project = SimpleNamespace(
            id=project_id,
            title="Xenopus Tadpoles",
            investigation_type="biology",
            project_type_snapshot=None,
            active_order=(),
            difficulty="hard",
        )
        with (
            patch("sigma.project_collaboration.cloud_workspaces.current", return_value=colleague),
            patch(
                "sigma.project_collaboration.cloud_auth.current_principal", return_value=self.other
            ),
            patch("sigma.recents._index", empty_saved_index),
            patch(
                "sigma.recents._project_header",
                return_value=SimpleNamespace(
                    path=self.path,
                    id=project.id,
                    title=project.title,
                    investigation_type=project.investigation_type,
                    project_type_snapshot=project.project_type_snapshot,
                    strategy_count=len(project.active_order),
                    difficulty=project.difficulty,
                    ai_model="test-model",
                    reasoning_effort="high",
                ),
            ),
        ):
            invited, visible = shared.shared_listing()
            self.assertEqual(invited, [{"path": self.path, "id": project_id}])
            self.assertIn(self.path, visible)
            self.assertTrue(shared.authorized_shared_path(Path(self.path)))
            result = recents.recent_projects(lightweight=True)["projects"]
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["title"], "Xenopus Tadpoles")
        self.assertTrue(result[0]["available"])
        self.assertTrue(result[0]["shared"])

    def test_saved_listing_uses_single_db_snapshot_for_owner_and_collaborator(self) -> None:
        with patch.object(shared, "_db", wraps=shared._db) as db_calls:
            invited, shared_paths = shared.shared_listing()
        self.assertEqual(invited, [])
        self.assertEqual(shared_paths, {self.path})
        self.assertEqual(db_calls.call_count, 1)
        colleague = Workspace(
            workspace_id="collaborator-workspace",
            subject_hash="collaborator-hash",
            path=self.root,
            email=self.other.email,
            verified_subject=self.other.subject,
        )
        with (
            patch("sigma.project_collaboration.cloud_workspaces.current", return_value=colleague),
            patch(
                "sigma.project_collaboration.cloud_auth.current_principal", return_value=self.other
            ),
        ):
            invited, shared_paths = shared.shared_listing()
        self.assertEqual(invited, [{"path": self.path, "id": "saved-project"}])
        self.assertEqual(shared_paths, {self.path})

    def test_artifact_attribution_tracks_authenticated_actor_without_replacing_creator(
        self,
    ) -> None:
        shared.note_artifact_author(self.path, "strategy", "strategy-one")
        shared.note_artifact_author(self.path, "paper", "paper-one", created_only=True)
        self.assertEqual(
            shared.summary(self.path)["artifact_authors"]["strategy"]["strategy-one"],
            self.owner.email,
        )
        colleague = Workspace(
            workspace_id="collaborator-workspace",
            subject_hash="collaborator-hash",
            path=self.root,
            email=self.other.email,
            verified_subject=self.other.subject,
        )
        with (
            patch("sigma.project_collaboration.cloud_workspaces.current", return_value=colleague),
            patch(
                "sigma.project_collaboration.cloud_auth.current_principal",
                return_value=self.other,
            ),
        ):
            shared.note_artifact_author(self.path, "strategy", "strategy-one")
            shared.note_artifact_author(self.path, "paper", "paper-one", created_only=True)
            attribution = shared.summary(self.path)["artifact_authors"]
            self.assertEqual(attribution["strategy"]["strategy-one"], self.other.email)
            self.assertEqual(attribution["paper"]["paper-one"], self.owner.email)

        with shared._db() as db:
            db.execute("DELETE FROM shared_collaborators WHERE path=?", (self.path,))
        self.assertFalse(shared.summary(self.path)["shared"])
        self.assertEqual(
            shared.summary(self.path)["artifact_authors"]["paper"]["paper-one"],
            self.owner.email,
        )
        self.assertEqual(shared.collaborator_identity(self.path), self.owner.email)

    def test_original_creator_and_owner_terminal_deletion_fence(self) -> None:
        """Creator remains stable; owner may delete only completed other-user work."""
        colleague = Workspace(
            workspace_id="collaborator-workspace",
            subject_hash="collaborator-hash",
            path=self.root,
            email=self.other.email,
            verified_subject=self.other.subject,
        )
        with (
            patch("sigma.project_collaboration.cloud_workspaces.current", return_value=colleague),
            patch(
                "sigma.project_collaboration.cloud_auth.current_principal",
                return_value=self.other,
            ),
        ):
            shared.note_artifact_author(self.path, "session", "other-session", created_only=True)
            shared.note_artifact_author(self.path, "paper", "other-paper", created_only=True)
            shared.reserve_paper_draft(self.path, "saved-project", resuming=False)
            shared.require_execution_operator(
                self.path, "session", "other-session", "Research session"
            )
            shared.require_artifact_manager(
                self.path, "session", "other-session", owner_terminal=False
            )
        # An unrelated collaborator cannot control or delete the other run.
        with (
            patch(
                "sigma.project_collaboration.cloud_auth.current_principal",
                return_value=self.owner,
            ),
        ):
            self.assertRaisesRegex(
                ProjectError,
                "Only the original execution creator",
                shared.require_execution_operator,
                self.path,
                "session",
                "other-session",
                "Research session",
            )
            self.assertRaisesRegex(
                ProjectError,
                "Only the creator",
                shared.require_artifact_manager,
                self.path,
                "session",
                "other-session",
                owner_terminal=False,
            )
            # Completed or ended work may be removed by the project owner.
            shared.require_artifact_manager(
                self.path, "session", "other-session", owner_terminal=True
            )
            shared.require_artifact_manager(self.path, "paper", "other-paper")
            self.assertRaisesRegex(
                ProjectError,
                "Only the original paper creator",
                shared.reserve_paper_draft,
                self.path,
                "saved-project",
                resuming=True,
            )
            # A score or post-processing action cannot replace the author.
            shared.note_artifact_author(self.path, "session", "other-session")
            shared.note_artifact_author(self.path, "paper", "other-paper")
            authors = shared.summary(self.path)["artifact_authors"]
            self.assertEqual(authors["session"]["other-session"], self.other.email)
            self.assertEqual(authors["paper"]["other-paper"], self.other.email)
            self.assertEqual(authors["paper_draft"]["saved-project"], self.other.email)

    def test_run_reservations_allocate_unique_numbers_under_race(self) -> None:
        """Two different verified users can reserve without number collisions."""
        first, second = uuid4().hex, uuid4().hex
        colleague = Workspace(
            workspace_id="collaborator-workspace",
            subject_hash="collaborator-hash",
            path=self.root,
            email=self.other.email,
            verified_subject=self.other.subject,
        )
        principal_context: ContextVar[Principal] = ContextVar(
            "reservation_actor", default=self.owner
        )
        workspace_context: ContextVar[Workspace] = ContextVar(
            "reservation_workspace", default=self.workspace
        )
        barrier = threading.Barrier(2)

        def reserve(item: tuple[str, Principal, Workspace]) -> dict[str, Any]:
            run_id, principal, workspace = item
            principal_context.set(principal)
            workspace_context.set(workspace)
            barrier.wait(timeout=5)
            result = shared.reserve_execution_run(
                self.path, "paper", run_id, 2, model="paper-model", thinking="high"
            )
            assert result is not None
            return result

        with (
            patch(
                "sigma.project_collaboration.cloud_workspaces.current",
                side_effect=workspace_context.get,
            ),
            patch(
                "sigma.project_collaboration.cloud_auth.current_principal",
                side_effect=principal_context.get,
            ),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            reservations = list(
                pool.map(
                    reserve,
                    [
                        (first, self.owner, self.workspace),
                        (second, self.other, colleague),
                    ],
                )
            )
        self.assertEqual({record["number"] for record in reservations}, {3, 4})
        self.assertEqual(
            {record["creator_email"] for record in reservations},
            {self.owner.email, self.other.email},
        )

        # Retrying the original owner's request must not consume a number or
        # replace the originally chosen model/thinking.
        replay = shared.reserve_execution_run(
            self.path, "paper", first, 99, model="later-model", thinking="low"
        )
        self.assertEqual(replay, reservations[0])
        third = shared.reserve_execution_run(
            self.path, "paper", uuid4().hex, 2, model="paper-model", thinking="high"
        )
        assert third is not None
        self.assertEqual(third["number"], 5)

    def test_paper_reservation_replay_detects_publication_without_second_acl_read(self) -> None:
        """The atomic reservation returns publication state for solo and shared projects."""
        for with_collaborator in (False, True):
            with self.subTest(collaborator=with_collaborator):
                with shared._db() as db:
                    db.execute("DELETE FROM shared_collaborators WHERE path=?", (self.path,))
                    if with_collaborator:
                        db.execute(
                            "INSERT INTO shared_collaborators(path,email) VALUES (?,?)",
                            (self.path, self.other.email),
                        )
                run_id = uuid4().hex
                receipt = shared.reserve_execution_run(
                    self.path, "paper", run_id, 0, model="paper-model", thinking="high"
                )
                assert receipt is not None
                self.assertEqual(receipt["status"], "reserved")
                self.assertIsNone(receipt["artifact_id"])
                with shared._db() as db:
                    db.execute(
                        "UPDATE shared_run_reservations SET status='complete', artifact_id=? "
                        "WHERE path=? AND kind='paper' AND run_id=?",
                        ("published-paper", self.path, run_id),
                    )
                retry = shared.reserve_execution_run(
                    self.path, "paper", run_id, 99, model="changed-model", thinking="low"
                )
                assert retry is not None
                self.assertEqual(retry["artifact_id"], "published-paper")
                self.assertEqual(retry["status"], "complete")
                self.assertEqual(retry["number"], receipt["number"])
                self.assertEqual(retry["model"], "paper-model")

    def test_idle_paper_cleanup_ignores_other_paper_lease_only(self) -> None:
        """Confirm removal can commit while a different paper is executing."""
        from sigma import papers

        run_id = uuid4().hex
        receipt = shared.reserve_execution_run(
            self.path, "paper", run_id, 0, model="paper-model", thinking="medium"
        )
        assert receipt is not None
        token = shared.acquire_lease(self.path, "Paper generation")
        assert token is not None
        try:
            with (
                papers.paper_run_scope(run_id),
                self.assertRaisesRegex(ProjectError, "being used"),
                shared.write_guard(self.path),
            ):
                pass
            with (
                papers.paper_run_scope(run_id),
                shared.terminal_paper_cleanup(self.path, run_id),
                shared.write_guard(self.path),
            ):
                pass
            with (
                papers.paper_run_scope(run_id),
                self.assertRaisesRegex(ProjectError, "being used"),
                shared.write_guard(self.path),
            ):
                pass
            with (
                papers.paper_run_scope(run_id),
                shared.terminal_paper_cleanup(self.path, uuid4().hex),
                self.assertRaisesRegex(ProjectError, "different execution"),
                shared.write_guard(self.path),
            ):
                pass
        finally:
            shared.release_lease(self.path, token)

    def test_fresh_paper_source_read_does_not_grant_write_authority(self) -> None:
        """Fresh preflight may read imported identity, not write a checkpoint."""
        from sigma import papers, research_supplied_evidence
        from sigma.projects import project_read_lock, project_write_lock

        entry = {"id": "uploaded-link:" + "a" * 32, "url": "https://example.org/source"}
        run_id = uuid4().hex
        with (
            papers.paper_run_scope(run_id),
            patch.object(research_supplied_evidence, "_imported_payload", return_value=None),
        ):
            # The native guard used to reject this read: no reservation yet.
            with (
                self.assertRaisesRegex(ProjectError, "another executor"),
                project_write_lock(self.path, advance_revision=False),
            ):
                pass
            with project_read_lock(self.path):
                self.assertEqual(
                    research_supplied_evidence.source_descriptor(self.path, entry),
                    {**entry, "import_sha256": None},
                )
                # Reentrant file access must never grant write authority.
                with (
                    self.assertRaisesRegex(ProjectError, "another executor"),
                    project_write_lock(self.path),
                ):
                    pass
        outsider_root = self.root / "outsider"
        outsider_root.mkdir()
        outsider_workspace = Workspace(
            workspace_id="outsider-workspace",
            subject_hash="outsider-hash",
            path=outsider_root,
            email=self.outsider.email,
            verified_subject=self.outsider.subject,
        )
        with (
            patch("sigma.cloud_workspaces.current", return_value=outsider_workspace),
            patch("sigma.cloud_auth.current_principal", return_value=self.outsider),
            self.assertRaisesRegex(ProjectError, "access denied"),
            project_read_lock(self.path),
        ):
            pass
        with shared._db() as db:
            self.assertIsNone(
                db.execute(
                    "SELECT 1 FROM shared_run_reservations WHERE path=? AND run_id=?",
                    (self.path, run_id),
                ).fetchone()
            )

    def test_authored_project_edit_is_independent_of_active_paper_lease(self) -> None:
        """Human description edits serialize briefly but need not stop research."""
        token = shared.acquire_lease(self.path, "Paper generation")
        assert token is not None
        try:
            with (
                self.assertRaisesRegex(ProjectError, "being used"),
                shared.write_guard(self.path),
            ):
                pass
            # The document-edit path is deliberately separate from execution
            # checkpoints. It still checks project membership and deletion.
            with shared.write_guard(self.path, allow_project_edit=True):
                pass
            with shared._db() as db:
                db.execute(
                    "UPDATE shared_leases SET activity='Project deletion' WHERE path=?",
                    (self.path,),
                )
            with (
                self.assertRaisesRegex(ProjectError, "deletion is in progress"),
                shared.write_guard(self.path, allow_project_edit=True),
            ):
                pass
        finally:
            shared.release_lease(self.path, token)

    def test_stopped_paper_can_be_resumed_by_collaborator_without_transferring_authorship(
        self,
    ) -> None:
        """Resume changes the executor, not the creator; session rules stay unchanged."""
        run_id = uuid4().hex
        original = shared.reserve_execution_run(
            self.path, "paper", run_id, 0, model="original-model", thinking="high"
        )
        assert original is not None
        with shared._db() as db:
            db.execute(
                "INSERT OR IGNORE INTO shared_collaborators(path, email) VALUES (?, ?)",
                (self.path, self.other.email),
            )
        colleague = Workspace(
            workspace_id="collaborator-workspace",
            subject_hash="collaborator-hash",
            path=self.root,
            email=self.other.email,
            verified_subject=self.other.subject,
        )
        with (
            patch("sigma.project_collaboration.cloud_workspaces.current", return_value=colleague),
            patch(
                "sigma.project_collaboration.cloud_auth.current_principal", return_value=self.other
            ),
        ):
            # Reading work does not grant control over another executor.
            member_view = shared.execution_run(self.path, "paper", run_id)
            assert member_view is not None
            self.assertEqual(member_view["creator_email"], self.owner.email)
            with self.assertRaisesRegex(ProjectError, "original execution creator"):
                shared.reserve_execution_run(
                    self.path, "paper", run_id, 0, model="new-model", thinking="low"
                )
            claimed = shared.reserve_execution_run(
                self.path,
                "paper",
                run_id,
                0,
                model="new-model",
                thinking="low",
                resume_stopped_paper=True,
            )
            assert claimed is not None
            self.assertEqual(claimed["creator_email"], original["creator_email"])
            self.assertEqual(claimed["number"], original["number"])
            self.assertEqual(claimed["model"], original["model"])
            self.assertIsNotNone(shared.execution_run(self.path, "paper", run_id, operator=True))
            self.assertEqual(
                shared.list_execution_runs(self.path, "paper")[0]["runner_email"], self.other.email
            )
        with self.assertRaisesRegex(ProjectError, "running this execution"):
            shared.execution_run(self.path, "paper", run_id, operator=True)
        original_view = shared.execution_run(self.path, "paper", run_id)
        assert original_view is not None
        self.assertEqual(original_view["creator_email"], self.owner.email)

    def test_run_reservations_keep_owner_before_and_after_sharing(self) -> None:
        """The creator, not the project owner or current lease, owns a run."""
        with shared._db() as db:
            db.execute("DELETE FROM shared_collaborators WHERE path=?", (self.path,))
        original = uuid4().hex
        first = shared.reserve_execution_run(
            self.path, "session", original, 0, model="owner-model", thinking="high"
        )
        assert first is not None
        with shared._db() as db:
            db.execute(
                "INSERT INTO shared_collaborators(path, email) VALUES (?, ?)",
                (self.path, self.other.email),
            )
        colleague = Workspace(
            workspace_id="collaborator-workspace",
            subject_hash="collaborator-hash",
            path=self.root,
            email=self.other.email,
            verified_subject=self.other.subject,
        )
        with (
            patch("sigma.project_collaboration.cloud_workspaces.current", return_value=colleague),
            patch(
                "sigma.project_collaboration.cloud_auth.current_principal",
                return_value=self.other,
            ),
        ):
            with self.assertRaisesRegex(ProjectError, "original execution creator"):
                shared.reserve_execution_run(
                    self.path, "session", original, 0, model="other-model", thinking="low"
                )
            second = shared.reserve_execution_run(
                self.path, "session", uuid4().hex, 0, model="other-model", thinking="low"
            )
        assert second is not None
        self.assertEqual(first["number"], 1)
        self.assertEqual(first["creator_email"], self.owner.email)
        self.assertEqual(second["number"], 2)
        self.assertEqual(second["creator_email"], self.other.email)

    def revision(self) -> int:
        with shared._db() as db:
            return int(
                db.execute(
                    "SELECT revision FROM shared_projects WHERE path=?", (self.path,)
                ).fetchone()["revision"]
            )

    def test_pre_collaboration_saved_bundle_survives_sharing_and_revocation(self) -> None:
        """Existing work must never be repacked or rewritten by the ACL ledger."""
        legacy_members = {
            "project.json": (
                b'{"schema_version":8,"id":"saved-project",'
                b'"title":"Older saved research","ai_model":"legacy-model"}'
            ),
            "research-sessions/old-session.json": (
                b'{"id":"old-session","status":"paused",'
                b'"created_by":"owner@example.org","calls_used":3}'
            ),
            "artifacts/generated_papers/old-paper.tex": (
                b"\\\\documentclass{article}\\n\\\\begin{document}Old paper\\\\end{document}\\n"
            ),
            "artifacts/generated_papers/old-paper.json": (
                b'{"paper_id":"old-paper","paper_version":3,"created_by":"owner@example.org"}'
            ),
            "research-qa/old-answer.json": (
                b'{"qa_id":"old-answer","created_by":"owner@example.org"}'
            ),
            "source-materials/old-notes.md": b"# Research source retained unchanged\\n",
            "artifacts/original-evidence.bin": bytes(range(256)),
        }
        saved = Path(self.path)
        saved.write_text(
            json.dumps(project_bundle.portable_bundle(legacy_members), sort_keys=True),
            encoding="utf-8",
        )
        original_bytes = saved.read_bytes()
        decoded_members = {
            name: project_bundle.read_file(self.path, name) for name in legacy_members
        }
        self.assertEqual(json.loads(decoded_members["project.json"])["id"], "saved-project")

        # A historical project gains collaboration metadata without migrating,
        # renaming, or touching any of its saved Session/Paper/Q/A/evidence.
        shared.summary(self.path, verify_revision=True)
        run_id = uuid4().hex
        receipt = shared.reserve_execution_run(
            self.path, "paper", run_id, 0, model="new-model", thinking="low"
        )
        assert receipt is not None
        self.assertEqual(receipt["creator_email"], self.owner.email)

        colleague = Workspace(
            workspace_id="collaborator-workspace",
            subject_hash="collaborator-hash",
            path=self.root,
            email=self.other.email,
            verified_subject=self.other.subject,
        )
        with (
            patch("sigma.project_collaboration.cloud_workspaces.current", return_value=colleague),
            patch(
                "sigma.project_collaboration.cloud_auth.current_principal",
                return_value=self.other,
            ),
        ):
            shared.summary(self.path, verify_revision=True)
            with self.assertRaises(ProjectError):
                shared.discard_execution_run(self.path, "paper", run_id)

        with shared._db() as db:
            db.execute(
                "DELETE FROM shared_collaborators WHERE path=? AND email=?",
                (self.path, self.other.email),
            )
        with (
            patch("sigma.project_collaboration.cloud_workspaces.current", return_value=colleague),
            patch(
                "sigma.project_collaboration.cloud_auth.current_principal",
                return_value=self.other,
            ),
            self.assertRaisesRegex(ValueError, "Project not found or access denied"),
        ):
            shared.summary(self.path)

        shared.summary(self.path, verify_revision=True)
        self.assertEqual(saved.read_bytes(), original_bytes)
        for name, data in decoded_members.items():
            self.assertEqual(
                project_bundle.read_file(self.path, name),
                data,
                f"Pre-collaboration saved member changed: {name}",
            )

    def test_owner_reopen_is_read_only_and_rejects_identity_drift(self) -> None:
        view = SimpleNamespace(
            path=self.path,
            project=SimpleNamespace(
                id="saved-project",
                ai_model="gpt-6.1-sol",
                reasoning_effort="high",
            ),
        )
        # Project polling/opening should never hash the project or write the
        # shared SQLite row when ownership has already been established.
        with patch.object(
            shared, "_project_digest", side_effect=AssertionError("unneeded bundle scan")
        ):
            shared.register_owner(view)
        with self.assertRaisesRegex(ValueError, "identity has changed"):
            shared.register_owner(
                SimpleNamespace(
                    path=self.path,
                    project=SimpleNamespace(id="different-project"),
                )
            )

    def test_fence_prevents_stale_worker_and_foreign_writes(self) -> None:
        first = shared.acquire_lease(self.path, "Research session")
        self.assertIsNotNone(first)
        self.assertEqual(self.revision(), 1)
        with self.assertRaisesRegex(ProjectError, "being used"):
            shared.acquire_lease(self.path, "Paper generation")
        with (
            shared.bind_lease(self.path, first),
            shared.write_guard(self.path, expected_revision=1),
        ):
            pass
        self.assertEqual(self.revision(), 2)
        self.clock[0] += shared.LEASE_SECONDS + 1
        next_token = shared.acquire_lease(self.path, "Paper generation")
        self.assertNotEqual(first, next_token)
        before = self.revision()
        with (
            shared.bind_lease(self.path, first),
            self.assertRaisesRegex(ProjectError, "lease was lost"),
            shared.write_guard(self.path),
        ):
            self.fail("Stale worker entered the persistence boundary")
        self.assertEqual(self.revision(), before)
        with shared.bind_lease(self.path, next_token), shared.write_guard(self.path):
            pass
        self.assertEqual(self.revision(), before + 1)

    def test_nested_write_commits_one_revision_and_rolls_back_metadata(self) -> None:
        with (
            shared.write_guard(self.path, expected_revision=0),
            shared.write_guard(self.path),
            shared._db() as check,
        ):
            # The outer SQLite transaction is still uncommitted.
            self.assertEqual(
                check.execute(
                    "SELECT revision FROM shared_projects WHERE path=?", (self.path,)
                ).fetchone()["revision"],
                0,
            )
        self.assertEqual(self.revision(), 1)
        with (
            self.assertRaisesRegex(RuntimeError, "deliberate failure"),
            shared.write_guard(self.path, expected_revision=1) as db,
        ):
            assert db is not None
            db.execute(
                "UPDATE shared_projects SET thinking=? WHERE path=?",
                ("medium", self.path),
            )
            raise RuntimeError("deliberate failure")
        with shared._db() as db:
            row = db.execute(
                "SELECT thinking,revision FROM shared_projects WHERE path=?", (self.path,)
            ).fetchone()
            self.assertEqual((row["thinking"], row["revision"]), ("high", 1))

    def test_compare_and_swap_rejects_stale_settings(self) -> None:
        with shared.write_guard(self.path, expected_revision=0):
            pass
        with (
            self.assertRaisesRegex(ProjectError, "saved by owner@example.org"),
            shared.write_guard(self.path, expected_revision=0),
        ):
            self.fail("Stale editor was allowed to persist")
        self.assertEqual(self.revision(), 1)

    def test_membership_changes_are_transactional_and_owner_immutable(self) -> None:
        with self.assertRaisesRegex(ProjectError, "owner"):
            shared.save_settings(self.path, 0, [self.owner.email], "gpt-6.1-sol", "high", "Study")
        self.assertEqual(self.revision(), 0)
        result = shared.save_settings(
            self.path, 0, ["new@example.net"], "gpt-6.1-sol", "medium", "Study"
        )
        self.assertTrue(result["changed"])
        self.assertEqual(result["revision"], 1)
        with shared._db() as db:
            members = [
                row["email"]
                for row in db.execute(
                    "SELECT email FROM shared_collaborators WHERE path=?", (self.path,)
                )
            ]
            queued = [
                row["event"]
                for row in db.execute("SELECT event FROM shared_email_outbox ORDER BY event")
            ]
        self.assertEqual(members, ["new@example.net"])
        self.assertEqual(queued, ["added", "removed"])
        with self.assertRaisesRegex(ProjectError, "saved by"):
            shared.save_settings(self.path, 0, ["new@example.net"], "gpt-6.1-sol", "high", "Study")

    def test_only_owner_or_original_inviter_can_remove_collaborator(self) -> None:
        owner_invited = "owner-invited@example.org"
        other_invited = "other-invited@example.org"
        # Legacy collaborator has no verified inviter, so only owner may remove.
        with shared._db() as db:
            legacy = db.execute(
                "SELECT added_by FROM shared_collaborators WHERE path=? AND email=?",
                (self.path, self.other.email),
            ).fetchone()
            self.assertIsNone(legacy["added_by"])

        shared.save_settings(
            self.path,
            self.revision(),
            [self.other.email, owner_invited],
            "gpt-6.1-sol",
            "high",
            "Study",
        )
        self.assertEqual(
            shared.summary(self.path)["removable_collaborators"],
            [self.other.email, owner_invited],
        )

        workspace = Workspace(
            workspace_id="other-workspace",
            subject_hash="other-hash",
            path=self.root,
            email=self.other.email,
            verified_subject=self.other.subject,
        )
        with (
            patch("sigma.project_collaboration.cloud_workspaces.current", return_value=workspace),
            patch(
                "sigma.project_collaboration.cloud_auth.current_principal",
                return_value=self.other,
            ),
        ):
            # A collaborator may invite someone and subsequently remove that invitee.
            shared.save_settings(
                self.path,
                self.revision(),
                [self.other.email, owner_invited, other_invited],
                "gpt-6.1-sol",
                "high",
                "Study",
            )
            self.assertEqual(
                shared.summary(self.path)["removable_collaborators"],
                [other_invited, self.other.email],
            )
            revision = self.revision()
            with self.assertRaisesRegex(ProjectError, "Only the owner"):
                shared.save_settings(
                    self.path,
                    revision,
                    [self.other.email, other_invited, "unrelated@example.org"],
                    "gpt-6.1-sol",
                    "high",
                    "Study",
                )
            self.assertEqual(self.revision(), revision)
            with shared._db() as db:
                self.assertIsNone(
                    db.execute(
                        "SELECT 1 FROM shared_collaborators WHERE path=? AND email=?",
                        (self.path, "unrelated@example.org"),
                    ).fetchone()
                )
            # Editing model/thinking must not silently replace inviter provenance.
            shared.save_settings(
                self.path,
                revision,
                [self.other.email, owner_invited, other_invited],
                "gpt-6.1-sol",
                "medium",
                "Study",
            )
            with shared._db() as db:
                inviter = db.execute(
                    "SELECT added_by FROM shared_collaborators WHERE path=? AND email=?",
                    (self.path, other_invited),
                ).fetchone()
                self.assertEqual(inviter["added_by"], self.other.email)
            shared.save_settings(
                self.path,
                self.revision(),
                [self.other.email, owner_invited],
                "gpt-6.1-sol",
                "medium",
                "Study",
            )

        # Owner can override an inviter's choice and remove any invitee.
        with shared._db() as db:
            members = {
                record["email"]: record["added_by"]
                for record in db.execute(
                    "SELECT email,added_by FROM shared_collaborators WHERE path=?", (self.path,)
                )
            }
        self.assertEqual(members, {self.other.email: None, owner_invited: self.owner.email})
        shared.save_settings(self.path, self.revision(), [], "gpt-6.1-sol", "medium", "Study")
        self.assertEqual(shared.summary(self.path)["collaborators"], [])

    def test_owner_can_remove_invitee_added_by_another_collaborator(self) -> None:
        inviter = Workspace(
            workspace_id="other-workspace",
            subject_hash="other-hash",
            path=self.root,
            email=self.other.email,
            verified_subject=self.other.subject,
        )
        with (
            patch("sigma.project_collaboration.cloud_workspaces.current", return_value=inviter),
            patch(
                "sigma.project_collaboration.cloud_auth.current_principal",
                return_value=self.other,
            ),
        ):
            shared.save_settings(
                self.path,
                self.revision(),
                ["invitee@example.org", self.other.email],
                "gpt-6.1-sol",
                "high",
                "Study",
            )
        self.assertEqual(
            shared.summary(self.path)["removable_collaborators"],
            ["invitee@example.org", self.other.email],
        )
        shared.save_settings(
            self.path, self.revision(), [self.other.email], "gpt-6.1-sol", "high", "Study"
        )
        self.assertEqual(shared.summary(self.path)["collaborators"], [self.other.email])

    def test_collaboration_email_uses_shared_transport_and_retries_failures(self) -> None:
        shared.save_settings(self.path, 0, ["new@example.net"], "gpt-6.1-sol", "high", "Study")
        messages: list[tuple[str, str, str | None]] = []

        def deliver(message, *, recipients):
            html_part = message.get_body(preferencelist=("html",))
            messages.append(
                (
                    recipients[0],
                    message.get_body(preferencelist=("plain",)).get_content(),
                    html_part.get_content() if html_part is not None else None,
                )
            )

        with (
            patch(
                "sigma.project_collaboration.cloud_workspaces.account_scoping_enabled",
                return_value=True,
            ),
            patch(
                "sigma.project_collaboration.cloud_auth.config",
                return_value=SimpleNamespace(origin="https://sigma.example.org"),
            ),
            patch(
                "sigma.mail_transport.send_message", side_effect=RuntimeError("temporary")
            ) as mail,
        ):
            self.assertTrue(shared.drain_notifications())
            # A failed email must not prevent the next queued notice.
            self.assertEqual(mail.call_count, 2)
        self.clock[0] += 61
        with (
            patch(
                "sigma.project_collaboration.cloud_workspaces.account_scoping_enabled",
                return_value=True,
            ),
            patch(
                "sigma.project_collaboration.cloud_auth.config",
                return_value=SimpleNamespace(origin="https://sigma.example.org"),
            ),
            patch("sigma.mail_transport.send_message", side_effect=deliver),
        ):
            self.assertEqual(shared.drain_notifications(), [])
            self.assertEqual(shared.drain_notifications(), [])
        self.assertEqual(
            {recipient for recipient, _, _ in messages},
            {"new@example.net", "other@example.org"},
        )
        added = next((plain, html) for email, plain, html in messages if email == "new@example.net")
        removed = next(
            (plain, html) for email, plain, html in messages if email == "other@example.org"
        )
        added_html = added[1]
        assert added_html is not None
        self.assertIn("/project?path=", added[0])
        self.assertIn(">Study</a>", added_html)
        self.assertIn('href="https://sigma.example.org/project?path=', added_html)
        self.assertIn("invited_email=new%40example.net", added[0])
        self.assertIn("invited_email=new%40example.net", added_html)
        self.assertNotIn("invited_email=", removed[0])
        self.assertNotIn("“Study”", added[0])
        self.assertNotIn("“Study”", added_html)
        self.assertIn("“Study”", removed[0])
        self.assertIsNone(removed[1])
        with shared._db() as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM shared_email_outbox WHERE sent_at>0").fetchone()[
                    0
                ],
                2,
            )

    def test_added_collaborator_email_links_title_from_local_loopback(self) -> None:
        title = "Why Do Xenopus Tadpoles Temporarily Lose Tail Regeneration? v10"
        shared.save_settings(self.path, 0, ["new@example.net"], "gpt-6.1-sol", "high", title)
        delivered = []

        def capture(message, *, recipients):
            delivered.append((recipients[0], message))

        with (
            patch(
                "sigma.project_collaboration.cloud_workspaces.account_scoping_enabled",
                return_value=True,
            ),
            patch(
                "sigma.project_collaboration.cloud_auth.config",
                return_value=SimpleNamespace(origin="http://127.0.0.1:8844"),
            ),
            patch("sigma.mail_transport.send_message", side_effect=capture),
        ):
            self.assertEqual(shared.drain_notifications(), [])

        message = next(
            message for recipient, message in delivered if recipient == "new@example.net"
        )
        plain = message.get_body(preferencelist=("plain",)).get_content()
        html = message.get_body(preferencelist=("html",)).get_content()
        self.assertIn(f"SIGMA project {title}.", plain)
        self.assertIn("Open project: http://127.0.0.1:8844/project?path=", plain)
        self.assertIn('href="http://127.0.0.1:8844/project?path=', html)
        self.assertIn(f">{title}</a>", html)
        self.assertIn("invited_email=new%40example.net", plain)
        self.assertIn("invited_email=new%40example.net", html)
        self.assertNotIn(f"“{title}”", html)
        self.assertNotIn("Sign in to SIGMA with this Google account", plain)

    def test_project_deletion_fences_execution_and_revokes_membership(self) -> None:
        with shared._db() as db:
            db.execute(
                """INSERT INTO shared_email_outbox
                (id,recipient,project_path,project_title,event,created_at)
                VALUES (?,?,?,?,?,?)""",
                ("pending-add", self.other.email, self.path, "Study", "added", self.clock[0]),
            )
        token = shared.acquire_lease(self.path, "Project deletion")
        self.assertIsNotNone(token)
        with self.assertRaisesRegex(ProjectError, "being used"):
            shared.acquire_lease(self.path, "Research session")
        with shared.bind_lease(self.path, token):
            shared.forget_project(self.path, "Study")
        shared.release_lease(self.path, token)
        with shared._db() as db:
            self.assertIsNone(
                db.execute("SELECT * FROM shared_projects WHERE path=?", (self.path,)).fetchone()
            )
            self.assertIsNone(
                db.execute("SELECT * FROM shared_leases WHERE path=?", (self.path,)).fetchone()
            )
            records = list(
                db.execute("SELECT recipient,project_title,event FROM shared_email_outbox")
            )
            self.assertEqual(
                [(row["recipient"], row["project_title"], row["event"]) for row in records],
                [(self.other.email, "Study", "removed")],
            )

    def test_notification_claim_is_single_dispatch_across_workers(self) -> None:
        import time

        with shared._db() as db:
            db.execute(
                """INSERT INTO shared_email_outbox
                (id,recipient,project_path,project_title,event,created_at)
                VALUES (?,?,?,?,?,?)""",
                ("single-notice", self.other.email, self.path, "Study", "added", self.clock[0]),
            )
        calls: list[str] = []

        def deliver(_message, *, recipients):
            calls.append(recipients[0])
            time.sleep(0.04)

        with (
            patch(
                "sigma.project_collaboration.cloud_workspaces.account_scoping_enabled",
                return_value=True,
            ),
            patch(
                "sigma.project_collaboration.cloud_auth.config",
                return_value=SimpleNamespace(origin="https://sigma.example.org"),
            ),
            patch("sigma.mail_transport.send_message", side_effect=deliver),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            list(pool.map(lambda _: shared.drain_notifications(), range(2)))
        self.assertEqual(calls, [self.other.email])

    def test_deleted_project_rejects_stale_worker_even_without_workspace(self) -> None:
        token = shared.acquire_lease(self.path, "Project deletion")
        self.assertIsNotNone(token)
        with shared.bind_lease(self.path, token), shared.finalize_deletion(self.path, "Study"):
            pass
        with (
            shared.bind_lease(self.path, token),
            self.assertRaisesRegex(ProjectError, "deleted or its execution lease was lost"),
            shared.write_guard(self.path),
        ):
            self.fail("A removed collaboration catalog allowed a stale worker")
        with (
            patch("sigma.project_collaboration.cloud_workspaces.current", return_value=None),
            shared.bind_lease(self.path, token),
            self.assertRaisesRegex(ProjectError, "execution context was lost"),
            shared.write_guard(self.path),
        ):
            self.fail("An unbound worker bypassed lease fencing")

    def test_deletion_is_authorized_before_acquiring_lease(self) -> None:
        collaborator_workspace = replace(
            self.workspace,
            subject_hash="other-hash",
            path=self.root / "other-account",
            verified_subject=self.other.subject,
            email=self.other.email,
        )
        with (
            patch(
                "sigma.project_collaboration.cloud_workspaces.current",
                return_value=collaborator_workspace,
            ),
            patch(
                "sigma.project_collaboration.cloud_auth.current_principal",
                return_value=self.other,
            ),
            self.assertRaisesRegex(ProjectError, "Only the project owner"),
        ):
            shared.acquire_lease(self.path, "Project deletion")
        self.assertEqual(self.revision(), 0)

    def test_deletion_publication_rolls_back_metadata_if_file_removal_fails(self) -> None:
        token = shared.acquire_lease(self.path, "Project deletion")
        self.assertIsNotNone(token)
        with (
            shared.bind_lease(self.path, token),
            self.assertRaisesRegex(OSError, "simulated unlink"),
            shared.finalize_deletion(self.path, "Study"),
        ):
            raise OSError("simulated unlink")
        with shared._db() as db:
            self.assertIsNotNone(
                db.execute("SELECT 1 FROM shared_projects WHERE path=?", (self.path,)).fetchone()
            )
            self.assertIsNotNone(
                db.execute("SELECT 1 FROM shared_leases WHERE path=?", (self.path,)).fetchone()
            )
        shared.release_lease(self.path, token)

    def test_expired_deletion_lease_blocks_destructive_publication(self) -> None:
        token = shared.acquire_lease(self.path, "Project deletion")
        self.assertIsNotNone(token)
        self.clock[0] += shared.LEASE_SECONDS + 1
        with (
            shared.bind_lease(self.path, token),
            self.assertRaisesRegex(ProjectError, "lease was lost"),
            shared.finalize_deletion(self.path, "Study"),
        ):
            self.fail("A stale deletion lease published removal")
        with shared._db() as db:
            self.assertIsNotNone(
                db.execute("SELECT 1 FROM shared_projects WHERE path=?", (self.path,)).fetchone()
            )

    def test_deletion_heartbeat_renews_independent_of_event_loop(self) -> None:
        with (
            patch("sigma.project_collaboration.LEASE_SECONDS", 0.09),
            patch("sigma.project_collaboration.renew_lease", return_value=True) as renew,
            shared.keep_lease(self.path, "deletion-token"),
        ):
            time.sleep(0.11)
        self.assertGreaterEqual(renew.call_count, 1)

    def test_failed_invitation_backoff_does_not_block_others(self) -> None:
        with shared._db() as db:
            db.executemany(
                """INSERT INTO shared_email_outbox
                (id,recipient,project_path,project_title,event,created_at)
                VALUES (?,?,?,?,?,?)""",
                [
                    ("a-poison", "poison@example.net", self.path, "Study", "added", 900),
                    ("b-good", "good@example.net", self.path, "Study", "added", 901),
                ],
            )
        delivered: list[str] = []

        def transport(_message, *, recipients):
            if recipients[0] == "poison@example.net":
                raise RuntimeError("refused")
            delivered.append(recipients[0])

        with (
            patch(
                "sigma.project_collaboration.cloud_workspaces.account_scoping_enabled",
                return_value=True,
            ),
            patch(
                "sigma.project_collaboration.cloud_auth.config",
                return_value=SimpleNamespace(origin="https://sigma.example.org"),
            ),
            patch("sigma.mail_transport.send_message", side_effect=transport),
        ):
            self.assertTrue(shared.drain_notifications())
            self.assertEqual(delivered, ["good@example.net"])
            with shared._db() as db:
                poison = db.execute(
                    "SELECT attempts,retry_after,failed_at "
                    "FROM shared_email_outbox WHERE id='a-poison'"
                ).fetchone()
                self.assertEqual(poison["attempts"], 1)
                self.assertGreater(poison["retry_after"], self.clock[0])
                self.assertIsNone(poison["failed_at"])
            self.clock[0] += 61
            self.assertTrue(shared.drain_notifications())
            self.clock[0] += 121
            self.assertTrue(shared.drain_notifications())
            self.clock[0] += 10000
            self.assertEqual(shared.drain_notifications(), [])
        with shared._db() as db:
            poison = db.execute(
                "SELECT attempts,failed_at FROM shared_email_outbox WHERE id='a-poison'"
            ).fetchone()
            self.assertEqual(poison["attempts"], shared.MAX_NOTIFICATION_ATTEMPTS)
            self.assertIsNotNone(poison["failed_at"])
        self.assertEqual(delivered, ["good@example.net"])

    def test_legacy_collaboration_outbox_is_upgraded_in_place(self) -> None:
        with shared._db() as db:
            db.execute("DROP TABLE shared_email_outbox")
            db.execute(
                """CREATE TABLE shared_email_outbox (
                    id TEXT PRIMARY KEY,
                    recipient TEXT NOT NULL,
                    project_path TEXT NOT NULL,
                    project_title TEXT NOT NULL,
                    event TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    sent_at REAL
                )"""
            )
            db.execute(
                """INSERT INTO shared_email_outbox
                (id,recipient,project_path,project_title,event,created_at)
                VALUES ('old','old@example.org',?,'Study','added',?)""",
                (self.path, self.clock[0]),
            )
        with shared._db() as db:
            record = db.execute(
                "SELECT attempts,retry_after,failed_at FROM shared_email_outbox WHERE id='old'"
            ).fetchone()
            self.assertEqual(record["attempts"], 0)
            self.assertEqual(record["retry_after"], 0)
            self.assertIsNone(record["failed_at"])

    def test_successful_api_save_and_delete_do_not_send_mail_inline(self) -> None:
        from sigma import api

        view = SimpleNamespace(project=SimpleNamespace(investigation_type="default"))
        request = SimpleNamespace(
            path=self.path,
            investigation_type="default",
            title="Study",
            problem="Research problem",
            ai_model="gpt-6.1-sol",
            reasoning_effort="high",
            expected=SimpleNamespace(model_dump=lambda **_kw: {}),
            difficulty=None,
            show_advanced_outcome_details=None,
            desired_outcomes=None,
            paper_requirements=None,
            expected_revision=0,
            collaborators=[self.other.email],
        )
        with (
            patch("sigma.api.inspect_project", return_value=view),
            patch("sigma.api.update_project", return_value=view),
            patch("sigma.project_collaboration.register_owner", return_value=None),
            patch("sigma.api.asdict", return_value={"saved": True}),
            patch(
                "sigma.project_collaboration.drain_notifications",
                side_effect=AssertionError(),
            ),
        ):
            self.assertEqual(
                api.update_project_view(cast(api.UpdateProjectRequest, request)), {"saved": True}
            )

        deletion = SimpleNamespace(path=self.path, expected_project_id="saved-project")
        with (
            patch("sigma.projects.project_path", return_value=Path(self.path).resolve()),
            patch("sigma.projects.projects_root", return_value=self.root),
            patch("sigma.project_collaboration.acquire_lease", return_value=None),
            patch("sigma.api._delete_project_unleased", new_callable=AsyncMock) as delete,
            patch(
                "sigma.project_collaboration.drain_notifications",
                side_effect=AssertionError(),
            ),
        ):
            delete.return_value = {"deleted": True}
            self.assertEqual(
                asyncio.run(api.delete_project_view(cast(api.DeleteProjectRequest, deletion))),
                {"deleted": True},
            )

    def test_revision_recovers_file_publication_after_sqlite_rollback(self) -> None:
        original = b'{"schema_version":8,"id":"before"}'
        updated = b'{"schema_version":8,"id":"after"}'
        Path(self.path).write_text(
            json.dumps(project_bundle.portable_bundle({"project.json": original})),
            encoding="utf-8",
        )
        initial_digest = shared._project_digest(self.path)
        self.assertIsNotNone(initial_digest)
        with shared._db() as db:
            db.execute(
                "UPDATE shared_projects SET project_sha256=? WHERE path=?",
                (initial_digest, self.path),
            )
        # A crash after os.replace but before SQLite COMMIT leaves the new
        # file behind. This represents precisely that interrupted publication.
        Path(self.path).write_text(
            json.dumps(project_bundle.portable_bundle({"project.json": updated})),
            encoding="utf-8",
        )
        with (
            self.assertRaisesRegex(ProjectError, "saved by recovered project file update"),
            shared.write_guard(self.path, expected_revision=0),
        ):
            pass
        # A later authenticated read establishes the new revision durably.
        recovered = shared.summary(self.path, verify_revision=True)
        self.assertEqual(recovered["revision"], 1)
        self.assertEqual(self.revision(), 1)
        with shared._db() as db:
            digest = db.execute(
                "SELECT project_sha256 FROM shared_projects WHERE path=?", (self.path,)
            ).fetchone()["project_sha256"]
        self.assertEqual(digest, hashlib.sha256(b'{"id":"after","schema_version":8}').hexdigest())
        self.assertEqual(
            json.loads(project_bundle.read_file(self.path, "project.json")),
            json.loads(updated),
        )

    def test_publication_records_project_digest_in_same_write(self) -> None:
        contents = b'{"schema_version":8,"id":"committed"}'
        with shared.write_guard(self.path, expected_revision=0):
            Path(self.path).write_text(
                json.dumps(project_bundle.portable_bundle({"project.json": contents})),
                encoding="utf-8",
            )
            shared.note_project_published(self.path, contents)
        self.assertEqual(self.revision(), 1)
        with shared._db() as db:
            digest = db.execute(
                "SELECT project_sha256 FROM shared_projects WHERE path=?", (self.path,)
            ).fetchone()["project_sha256"]
        self.assertEqual(
            digest, hashlib.sha256(b'{"id":"committed","schema_version":8}').hexdigest()
        )
        self.assertEqual(shared.summary(self.path, verify_revision=True)["revision"], 1)
        # Session and paper sidecars share the .json bundle but must not
        # invalidate the project's settings revision.
        project_bundle.write_file(
            self.path, "research-sessions/finished.json", b'{"status":"ended"}'
        )
        project_bundle.write_file(self.path, "papers/finished.json", b'{"status":"ready"}')
        self.assertEqual(shared.summary(self.path, verify_revision=True)["revision"], 1)

    def test_two_verified_accounts_share_access_and_handoff_after_expiry(self) -> None:
        other_workspace = replace(
            self.workspace,
            path=self.root / "other-account",
            subject_hash="other-hash",
            verified_subject=self.other.subject,
            email=self.other.email,
        )
        token = shared.acquire_lease(self.path, "Research session")
        self.assertIsNotNone(token)
        with (
            patch(
                "sigma.project_collaboration.cloud_workspaces.current",
                return_value=other_workspace,
            ),
            patch(
                "sigma.project_collaboration.cloud_auth.current_principal",
                return_value=self.other,
            ),
        ):
            self.assertTrue(shared.authorized_shared_path(Path(self.path)))
            self.assertIn(self.path, [item["path"] for item in shared.shared_with_me()])
            with self.assertRaisesRegex(ProjectError, "being used"):
                shared.acquire_lease(self.path, "Paper generation")
            self.clock[0] += shared.LEASE_SECONDS + 1
            next_token = shared.acquire_lease(self.path, "Paper generation")
            self.assertIsNotNone(next_token)
            with shared.bind_lease(self.path, next_token), shared.write_guard(self.path):
                pass
        with (
            shared.bind_lease(self.path, token),
            self.assertRaisesRegex(ProjectError, "lease was lost"),
            shared.write_guard(self.path),
        ):
            pass
        shared.release_lease(self.path, next_token)

    def test_failed_notification_is_visible_and_retry_requires_membership(self) -> None:
        with shared._db() as db:
            db.execute(
                """INSERT INTO shared_email_outbox
                (id,recipient,project_path,project_title,event,created_at,attempts,failed_at)
                VALUES (?,?,?,?,?,?,?,?)""",
                ("failed-notice", "other@example.org", self.path, "Study", "added", 1, 3, 999),
            )
        self.assertEqual(shared.summary(self.path)["failed_notifications"], 1)
        outsider_workspace = replace(
            self.workspace,
            subject_hash="outsider-hash",
            verified_subject=self.outsider.subject,
            email=self.outsider.email,
        )
        with (
            patch(
                "sigma.project_collaboration.cloud_workspaces.current",
                return_value=outsider_workspace,
            ),
            patch(
                "sigma.project_collaboration.cloud_auth.current_principal",
                return_value=self.outsider,
            ),
            self.assertRaisesRegex(ValueError, "access denied"),
        ):
            shared.retry_failed_notifications(self.path)
        self.assertEqual(shared.retry_failed_notifications(self.path), 1)
        self.assertEqual(shared.summary(self.path)["failed_notifications"], 0)
        with shared._db() as db:
            row = db.execute(
                "SELECT attempts,failed_at FROM shared_email_outbox WHERE id='failed-notice'"
            ).fetchone()
        self.assertEqual(row["attempts"], 0)
        self.assertIsNone(row["failed_at"])

    def test_local_summary_explicitly_has_no_collaborator_or_failed_mail(self) -> None:
        with patch("sigma.project_collaboration.cloud_workspaces.current", return_value=None):
            data = shared.summary(self.path)
        self.assertIsNone(data["owner"])
        self.assertEqual(data["collaborators"], [])
        self.assertEqual(data["failed_notifications"], 0)

    def test_global_research_limits_save_does_not_take_project_lease(self) -> None:
        from sigma import research_sessions

        token = shared.acquire_lease(self.path, "Research session")
        self.assertIsNotNone(token)
        before = self.revision()
        with patch(
            "sigma.global_research_settings.save",
            return_value={"research_rounds": 3},
        ) as save:
            saved = research_sessions.save_limits(self.path, {"research_rounds": 3})
        self.assertEqual(saved["research_rounds"], 3)
        save.assert_called_once_with({"research_rounds": 3})
        self.assertEqual(self.revision(), before)
        shared.release_lease(self.path, token)

    def test_gmail_validation_and_acl(self) -> None:
        self.assertEqual(
            shared.normalize_collaborator(" SCARKRA01@TAMU.EDU "), "scarkra01@tamu.edu"
        )
        self.assertEqual(shared.normalize_collaborator("brian@gmail.com"), "brian@gmail.com")
        for address in ("a..b@gmail.com", "bad@@gmail.com", "foo@-evil.org"):
            with self.subTest(address=address), self.assertRaises(ValueError):
                shared.normalize_collaborator(address)
        self.assertTrue(shared.authorized_shared_path(Path(self.path)))
        with patch(
            "sigma.project_collaboration.cloud_auth.current_principal", return_value=self.outsider
        ):
            self.assertFalse(shared.authorized_shared_path(Path(self.path)))

    def test_collaborator_sees_owner_paper_activity_before_and_after_share(self) -> None:
        """A creator stays visible to another account without lease attribution."""
        from sigma import papers, recents

        shared.reserve_paper_draft(self.path, "saved-project", resuming=False)
        project = SimpleNamespace(
            id="saved-project", ai_model="gpt-6.1-sol", reasoning_effort="high"
        )
        with (
            patch.object(
                papers,
                "progress_status",
                return_value={"model": "gpt-paper", "reasoning_effort": "low"},
            ),
            patch.object(papers, "next_paper_number_for_activity", return_value=2),
        ):
            # Zero collaborators must not erase the original owner's authorship.
            with shared._db() as db:
                db.execute("DELETE FROM shared_collaborators WHERE path=?", (self.path,))
            owner_runs = recents.project_activity_runs(
                self.path,
                project=project,
                paper_status="active",
                session_active=False,
                pending_answers=[],
            )
            self.assertEqual(owner_runs[0]["creator"], self.owner.email)
            with shared._db() as db:
                db.execute(
                    "INSERT INTO shared_collaborators(path,email) VALUES (?,?)",
                    (self.path, self.other.email),
                )
            colleague = Workspace(
                workspace_id="collaborator-workspace",
                subject_hash="collaborator-hash",
                path=self.root,
                email=self.other.email,
                verified_subject=self.other.subject,
            )
            with (
                patch(
                    "sigma.project_collaboration.cloud_workspaces.current",
                    return_value=colleague,
                ),
                patch(
                    "sigma.project_collaboration.cloud_auth.current_principal",
                    return_value=self.other,
                ),
            ):
                collaborator_runs = recents.project_activity_runs(
                    self.path,
                    project=project,
                    paper_status="active",
                    session_active=False,
                    pending_answers=[],
                )
            self.assertEqual(collaborator_runs[0]["creator"], self.owner.email)
            self.assertEqual(collaborator_runs[0]["model"], "gpt-paper")

    def test_deterministic_restyle_reservation_fence(self) -> None:
        from sigma import paper_restyle, papers

        Path(self.path).write_text("{}", encoding="utf-8")
        first, second = uuid4().hex, uuid4().hex
        owner = shared.reserve_execution_run(
            self.path, "paper", first, 0, model="deterministic-render", thinking="none"
        )
        assert owner is not None
        with (
            papers.paper_run_scope(first, number=owner["number"] + 1),
            self.assertRaisesRegex(ProjectError, "reservation changed"),
        ):
            paper_restyle._fence_reservation(self.path, first)
        collaborator = Workspace(
            workspace_id="collaborator-workspace",
            subject_hash="collaborator-hash",
            path=self.root,
            email=self.other.email,
            verified_subject=self.other.subject,
        )
        with (
            patch(
                "sigma.project_collaboration.cloud_workspaces.current", return_value=collaborator
            ),
            patch(
                "sigma.project_collaboration.cloud_auth.current_principal", return_value=self.other
            ),
        ):
            other = shared.reserve_execution_run(
                self.path, "paper", second, 0, model="deterministic-render", thinking="none"
            )
            assert other is not None
            self.assertNotEqual(owner["number"], other["number"])
            with (
                papers.paper_run_scope(first, number=owner["number"]),
                self.assertRaisesRegex(ProjectError, "another executor"),
            ):
                paper_restyle._fence_reservation(self.path, first)
            shared.discard_execution_run(self.path, "paper", second)
            with (
                papers.paper_run_scope(second, number=other["number"]),
                self.assertRaisesRegex(ProjectError, "discarded"),
            ):
                paper_restyle._fence_reservation(self.path, second)
        with papers.paper_run_scope(first, number=owner["number"]):
            with shared.write_guard(self.path):
                paper_restyle._fence_reservation(self.path, first)
                paper_restyle._fence_reservation(self.path, first, published=True)
            with shared.write_guard(self.path):
                paper_restyle._fence_reservation(self.path, first, published=True)
        receipt = shared.reserve_execution_run(
            self.path, "paper", first, 0, model="deterministic-render", thinking="none"
        )
        assert receipt is not None
        self.assertEqual(receipt["artifact_id"], first)
        self.assertEqual(receipt["status"], "complete")
        self.assertEqual(receipt["number"], owner["number"])

    def test_scoped_paper_creator_fence_and_discard_does_not_resurrect(self) -> None:
        """A verified collaborator cannot write the other creator's checkpoint."""
        from sigma import papers

        Path(self.path).write_text("{}", encoding="utf-8")
        run_owner, run_other = uuid4().hex, uuid4().hex
        owner = shared.reserve_execution_run(
            self.path, "paper", run_owner, 2, model="paper-owner", thinking="high"
        )
        assert owner is not None
        collaborator = Workspace(
            workspace_id="collaborator-workspace",
            subject_hash="collaborator-hash",
            path=self.root,
            email=self.other.email,
            verified_subject=self.other.subject,
        )
        with papers.paper_run_scope(run_owner):
            papers._write_queue_status(self.path, "queued", papers._now())
        with (
            patch(
                "sigma.project_collaboration.cloud_workspaces.current", return_value=collaborator
            ),
            patch(
                "sigma.project_collaboration.cloud_auth.current_principal", return_value=self.other
            ),
        ):
            other = shared.reserve_execution_run(
                self.path, "paper", run_other, 2, model="paper-other", thinking="medium"
            )
            assert other is not None
            self.assertEqual(other["number"], owner["number"] + 1)
            with papers.paper_run_scope(run_other):
                papers._write_queue_status(self.path, "queued", papers._now())
            with (
                papers.paper_run_scope(run_owner),
                self.assertRaisesRegex(ProjectError, "another executor"),
            ):
                papers._write_queue_status(self.path, "queued", papers._now())
            seen = papers.run_progress_list(self.path)
            self.assertEqual(
                [(row["number"], row["creator_email"]) for row in seen],
                [(owner["number"], self.owner.email), (other["number"], self.other.email)],
            )
            self.assertFalse(seen[0]["can_control"])
            self.assertTrue(seen[1]["can_control"])
            shared.discard_execution_run(self.path, "paper", run_other)
            self.assertEqual(
                [row["run_id"] for row in papers.run_progress_list(self.path)], [run_owner]
            )
            with self.assertRaisesRegex(ProjectError, "Discarded"):
                shared.reserve_execution_run(
                    self.path, "paper", run_other, 2, model="new", thinking="low"
                )
        with self.assertRaisesRegex(ProjectError, "Only the creator"):
            shared.discard_execution_run(self.path, "paper", run_other)
        latest = shared.reserve_execution_run(
            self.path, "paper", uuid4().hex, 2, model="next", thinking="low"
        )
        assert latest is not None
        self.assertEqual(latest["number"], other["number"] + 1)

    def test_revocation_fences_live_paper_and_session_creators(self) -> None:
        """Owner can remove an active creator; stale workers and replays stay fenced."""
        from sigma import papers

        Path(self.path).write_text("{}", encoding="utf-8")
        private = self.root / "collaborator-private"
        private.mkdir()
        member = Workspace(
            workspace_id="collaborator-workspace",
            subject_hash="collaborator-hash",
            path=private,
            email=self.other.email,
            verified_subject=self.other.subject,
        )
        paper_run = uuid4().hex
        session_run = str(uuid4())
        with (
            patch("sigma.project_collaboration.cloud_workspaces.current", return_value=member),
            patch(
                "sigma.project_collaboration.cloud_auth.current_principal",
                return_value=self.other,
            ),
        ):
            paper_receipt = shared.reserve_execution_run(
                self.path, "paper", paper_run, 0, model="fixture-paper", thinking="low"
            )
            session_receipt = shared.reserve_execution_run(
                self.path, "session", session_run, 0, model="fixture-session", thinking="low"
            )
            assert paper_receipt and session_receipt
            with papers.paper_run_scope(paper_run):
                papers._write_queue_status(self.path, "queued", papers._now())
            shared.require_execution_operator(self.path, "session", session_run, "research")
            token = shared.acquire_lease(self.path, "Paper generation")
            assert token is not None
            with shared.bind_lease(self.path, token), shared.write_guard(self.path):
                pass

        # The test's .json fixture is not a real bundle; leave its queue
        # sidecar intact while allowing the ordinary digest checker to run.
        Path(self.path).unlink()
        revision = self.revision()
        result = shared.save_settings(
            self.path,
            revision,
            [],
            "gpt-6.1-sol",
            "high",
            "Study",
            allow_active_lease=True,
        )
        self.assertEqual(result["revision"], revision + 1)
        self.assertEqual(shared.summary(self.path)["collaborators"], [])

        with (
            patch("sigma.project_collaboration.cloud_workspaces.current", return_value=member),
            patch(
                "sigma.project_collaboration.cloud_auth.current_principal",
                return_value=self.other,
            ),
            shared.bind_lease(self.path, token),
        ):
            with self.assertRaisesRegex(ValueError, "access denied"):
                shared.require_execution_operator(self.path, "session", session_run, "research")
            with self.assertRaises(ValueError):
                shared.execution_run(self.path, "paper", paper_run, operator=True)
            with self.assertRaises(ValueError), papers.paper_run_scope(paper_run):
                papers._write_queue_status(self.path, "running", papers._now())
            with self.assertRaises(ValueError), shared.write_guard(self.path):
                pass
            for kind, run_id in (("paper", paper_run), ("session", session_run)):
                with self.subTest(kind=kind), self.assertRaises(ValueError):
                    shared.reserve_execution_run(
                        self.path, kind, run_id, 0, model="replay", thinking="low"
                    )
            with self.assertRaises(ValueError):
                shared.reserve_execution_run(
                    self.path, "session", str(uuid4()), 1, model="stale", thinking="low"
                )
            self.assertFalse(shared.renew_lease(self.path, token))

        # Revocation preserves owner visibility and immutable creator identity.
        for kind, run_id in (("paper", paper_run), ("session", session_run)):
            rows = shared.list_execution_runs(self.path, kind)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["creator_email"], self.other.email)
            self.assertEqual(rows[0]["run_id"], run_id)
            self.assertEqual(rows[0]["status"], "reserved")
        with papers.paper_run_scope(paper_run):
            queued = papers._read_queue_status(self.path)
        assert queued is not None
        self.assertEqual(queued["status"], "queued")

    def test_owner_can_revoke_during_active_research_session_lease(self) -> None:
        """Revocation works during a Research lease, not just Paper execution."""
        Path(self.path).write_text("{}", encoding="utf-8")
        private = self.root / "research-collaborator-private"
        private.mkdir()
        member = Workspace(
            workspace_id="research-collaborator",
            subject_hash="research-collaborator-hash",
            path=private,
            email=self.other.email,
            verified_subject=self.other.subject,
        )
        with (
            patch("sigma.project_collaboration.cloud_workspaces.current", return_value=member),
            patch(
                "sigma.project_collaboration.cloud_auth.current_principal",
                return_value=self.other,
            ),
        ):
            token = shared.acquire_lease(self.path, "Research session")
            self.assertIsNotNone(token)

        # Ordinary document writes still cannot override a running worker.
        with self.assertRaises(ProjectError), shared.write_guard(self.path):
            pass

        # Synthetic .json fixture; skip document digest reconciliation just as
        # the Paper lease revocation test does, without weakening ACL checks.
        Path(self.path).unlink()
        previous_revision = self.revision()
        result = shared.save_settings(
            self.path,
            previous_revision,
            [],
            "gpt-6.1-sol",
            "high",
            "Research lease revocation",
            allow_active_lease=True,
        )
        self.assertEqual(result["revision"], previous_revision + 1)
        self.assertEqual(shared.summary(self.path)["collaborators"], [])

        with (
            patch("sigma.project_collaboration.cloud_workspaces.current", return_value=member),
            patch(
                "sigma.project_collaboration.cloud_auth.current_principal",
                return_value=self.other,
            ),
        ):
            assert token is not None
            self.assertFalse(shared.renew_lease(self.path, token))
            with (
                self.assertRaises(ValueError),
                shared.bind_lease(self.path, token),
                shared.write_guard(self.path),
            ):
                pass

    def test_concurrent_expected_revision_has_one_winner(self) -> None:
        def save() -> bool:
            try:
                with shared.write_guard(self.path, expected_revision=0):
                    pass
                return True
            except ProjectError:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: save(), range(2)))
        self.assertEqual(sorted(results), [False, True])
        self.assertEqual(self.revision(), 1)


if __name__ == "__main__":
    main()
