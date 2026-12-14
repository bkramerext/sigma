"""Offline regression for the two late authored-resource replay fences."""

import asyncio
import sqlite3
import threading
import unittest
from contextlib import closing, contextmanager
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from sigma import provider_workspace_operations as ops
from sigma import workspace_inference_ingress as ingress
from sigma.inference_adapter import Limits
from sigma.projects import ProjectError
from sigma.provider_registration import ExecutionBudget


class WorkspaceLateReplayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.browser = SimpleNamespace(owner="owner")
        self.selected = SimpleNamespace(
            kind="chatgpt_sponsored", scope=SimpleNamespace(owner="owner")
        )
        self.operation = ops.WorkspaceOperation(
            "workspace", "lean_analysis", str(uuid4()), "resource", "a" * 64
        )
        self.budget = ExecutionBudget(
            1, 1000, Decimal(1), "all_provider", Limits(30, 500000, 1000000, 4000)
        )
        self.policy = AsyncMock(return_value=self.budget)
        self.request = SimpleNamespace(
            app=SimpleNamespace(
                state=SimpleNamespace(registered_workspace_budget_policy=self.policy)
            )
        )
        self.registration = SimpleNamespace(
            workspace_selection=AsyncMock(return_value=self.selected),
            workspace_route=AsyncMock(),
        )
        self.thread = threading.get_ident()
        self.events = []

    @contextmanager
    def ordinary(self):
        self.fail("ordinary fence used for a late replay")
        yield

    @contextmanager
    def fresh(self):
        self.assertNotEqual(threading.get_ident(), self.thread)
        self.events.append("fresh")
        yield

    async def execute(self, publish=None):
        with patch.object(ingress, "operation_intent", return_value=self.operation):
            return await ingress.execute(
                cast(Any, self.request),
                cast(Any, self.registration),
                cast(Any, self.browser),
                cast(Any, self.selected),
                kind="lean_analysis",
                operation_id=self.operation.operation_id,
                resource_id="resource",
                semantic_input={},
                speaker="ai_1",
                messages=[],
                resource_fence=self.ordinary,
                replay_resource_fence=self.fresh,
                publish=publish or (lambda _: self.fail("unexpected publication")),
            )

    def test_native_operation_collision_is_workspace_scoped_and_state_independent(self):
        with closing(sqlite3.connect(":memory:")) as db:
            ops._require_no_native_claim(db, self.operation)
            db.execute(
                "CREATE TABLE native_workspace_claims_v1 "
                "(workspace_id TEXT, operation_id TEXT, owner TEXT, state TEXT)"
            )
            db.execute(
                "INSERT INTO native_workspace_claims_v1 VALUES (?, ?, ?, ?)",
                ("foreign-workspace", self.operation.operation_id, "foreign-owner", "unknown"),
            )
            ops._require_no_native_claim(db, self.operation)
            for state in ("pending", "unknown", "settled"):
                with self.subTest(state=state):
                    db.execute(
                        "INSERT INTO native_workspace_claims_v1 VALUES (?, ?, ?, ?)",
                        ("workspace", self.operation.operation_id, "other-owner", state),
                    )
                    with self.assertRaisesRegex(ProjectError, "already belongs to native"):
                        ops._require_no_native_claim(db, self.operation)
                    db.execute(
                        "DELETE FROM native_workspace_claims_v1 WHERE workspace_id=?",
                        ("workspace",),
                    )

    async def test_execute_replay_hit_uses_freshness_before_budget(self):
        def replay(browser, operation, *, resource_fence):
            with resource_fence():
                return {"saved": True}

        with patch.object(ingress, "replay_workspace", side_effect=replay):
            self.assertEqual(await self.execute(), {"saved": True})
        self.assertEqual(self.events, ["fresh"])
        self.policy.assert_not_awaited()
        self.registration.workspace_route.assert_not_awaited()

    async def test_reservation_race_hit_uses_freshness_before_role_and_ledger(self):
        @contextmanager
        def role(_browser):
            self.events.append("role")
            yield object()

        @contextmanager
        def transaction():
            self.events.append("ledger")
            db = SimpleNamespace(
                execute=lambda sql, *_: SimpleNamespace(
                    fetchone=lambda: None if "sqlite_master" in sql else {"saved": True}
                )
            )
            yield db

        def first_miss(browser, operation, *, resource_fence):
            with resource_fence():
                pass

        with (
            patch.object(ingress, "replay_workspace", side_effect=first_miss),
            patch.object(
                ops, "verified_workspace", return_value=SimpleNamespace(workspace_id="workspace")
            ),
            patch.object(ops, "_marker", return_value="marker"),
            patch.object(ops, "role_fence", side_effect=role),
            patch.object(ops, "locked_job_quota"),
            patch.object(ops.cloud_research, "_transaction", side_effect=transaction),
            patch.object(ops, "_schema"),
            patch.object(ops, "_replay", return_value={"saved": True}),
        ):
            self.assertEqual(await self.execute(), {"saved": True})
        self.assertEqual(self.events, ["fresh", "fresh", "role", "ledger"])
        self.registration.workspace_route.assert_not_awaited()

    async def test_source_change_at_reservation_blocks_late_hit(self):
        @contextmanager
        def changed():
            self.events.append("fresh")
            if len(self.events) > 1:
                raise ProjectError("packet changed")
            yield

        def miss(browser, operation, *, resource_fence):
            with resource_fence():
                pass

        self.fresh = changed
        with (
            patch.object(ingress, "replay_workspace", side_effect=miss),
            patch.object(
                ops, "verified_workspace", return_value=SimpleNamespace(workspace_id="workspace")
            ),
            patch.object(ops, "_marker", return_value="marker"),
            patch.object(ops, "role_fence") as role,
            patch.object(ops.cloud_research, "_transaction") as ledger,
            self.assertRaisesRegex(ProjectError, "packet changed"),
        ):
            await self.execute()
        role.assert_not_called()
        ledger.assert_not_called()
        self.registration.workspace_route.assert_not_awaited()

    async def _cancel_reservation(self, result, *, retire_error=None):
        entered = threading.Event()
        release = threading.Event()

        def reserve(*args, **kwargs):
            with kwargs["replay_resource_fence"]():
                entered.set()
                if not release.wait(timeout=5):
                    raise AssertionError("reservation test timed out")
                return result

        with (
            patch.object(ingress, "replay_workspace", return_value=None),
            patch.object(ingress, "start_workspace", side_effect=reserve),
            patch.object(ingress, "finish_workspace", side_effect=retire_error) as finish,
        ):
            task = asyncio.create_task(self.execute())
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 5))
                task.cancel("first")
                await asyncio.sleep(0)
                self.assertFalse(task.done())
                task.cancel("second")
                await asyncio.sleep(0)
                self.assertFalse(task.done())
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError) as caught:
                await task
            self.assertEqual(caught.exception.args, ("first",))
            if isinstance(result, dict):
                finish.assert_not_called()
            else:
                finish.assert_called_once_with(result)
            if retire_error is not None:
                self.assertIs(caught.exception.__cause__, retire_error)
        self.registration.workspace_route.assert_not_awaited()

    async def test_repeated_cancellation_retires_job_without_dispatch(self):
        await self._cancel_reservation(object())

    async def test_cancelled_completed_replay_does_not_retire_saved_job(self):
        await self._cancel_reservation({"saved": True})

    async def test_retirement_failure_preserves_cancellation_and_cause(self):
        with self.assertLogs("sigma.lifecycle", level="ERROR"):
            await self._cancel_reservation(object(), retire_error=ProjectError("retire failed"))

    async def test_cancellation_before_reservation_never_starts_job(self):
        entered = asyncio.Event()

        async def budget(*args):
            entered.set()
            await asyncio.Event().wait()

        self.policy.side_effect = budget
        with (
            patch.object(ingress, "replay_workspace", return_value=None),
            patch.object(ingress, "start_workspace") as reserve,
            patch.object(ingress, "finish_workspace") as finish,
        ):
            task = asyncio.create_task(self.execute())
            await asyncio.wait_for(entered.wait(), 5)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            reserve.assert_not_called()
            finish.assert_not_called()
        self.registration.workspace_route.assert_not_awaited()

    async def test_changed_source_blocks_actual_publication_before_role_and_ledger(self):
        @contextmanager
        def changed():
            self.assertNotEqual(threading.get_ident(), self.thread)
            self.events.append("publication-source")
            raise ProjectError("packet changed during generation")
            yield

        job = SimpleNamespace(
            owner="owner", operation=self.operation, resource_fence=self.ordinary
        )
        self.fresh = changed
        with (
            patch.object(ingress, "replay_workspace", return_value=None),
            patch.object(ingress, "start_workspace", return_value=job),
            patch.object(
                ingress.chat,
                "respond_workspace",
                new_callable=AsyncMock,
                return_value=SimpleNamespace(text="result", observation=object()),
            ),
            patch.object(
                ops, "verified_workspace", return_value=SimpleNamespace(workspace_id="workspace")
            ),
            patch.object(ops, "role_fence") as role,
            patch.object(ops.cloud_research, "_transaction") as ledger,
            patch.object(ingress, "finish_workspace") as finish,
            self.assertRaisesRegex(ProjectError, "packet changed during generation"),
        ):
            await self.execute()
        self.assertEqual(self.events, ["publication-source"])
        role.assert_not_called()
        ledger.assert_not_called()
        finish.assert_called_once_with(job)

    async def test_cancelled_publication_retains_fence_until_commit_and_retirement(self):
        entered = threading.Event()
        release = threading.Event()
        job = SimpleNamespace(
            owner="owner", operation=self.operation, resource_fence=self.ordinary
        )

        @contextmanager
        def role(_browser):
            self.events.append("role")
            yield object()

        @contextmanager
        def transaction():
            self.events.append("ledger")
            yield SimpleNamespace(execute=lambda *_: SimpleNamespace(rowcount=1))
            self.events.append("commit")

        def publish(text):
            self.assertNotEqual(threading.get_ident(), self.thread)
            self.assertEqual(text, "result")
            self.events.append("publish")
            entered.set()
            if not release.wait(timeout=5):
                raise AssertionError("publication test timed out")
            return {"saved": True}

        def retire(candidate):
            self.assertIs(candidate, job)
            self.events.append("retire")

        with (
            patch.object(ingress, "replay_workspace", return_value=None),
            patch.object(ingress, "start_workspace", return_value=job),
            patch.object(
                ingress.chat,
                "respond_workspace",
                new_callable=AsyncMock,
                return_value=SimpleNamespace(text="result", observation=object()),
            ),
            patch.object(
                ops, "verified_workspace", return_value=SimpleNamespace(workspace_id="workspace")
            ),
            patch.object(ops, "role_fence", side_effect=role),
            patch.object(ops.cloud_research, "_transaction", side_effect=transaction),
            patch.object(ops, "_pending"),
            patch.object(ops, "_settlement"),
            patch.object(ingress, "finish_workspace", side_effect=retire) as finish,
        ):
            task = asyncio.create_task(self.execute(publish))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 5))
                task.cancel("first")
                await asyncio.sleep(0)
                task.cancel("second")
                await asyncio.sleep(0)
                self.assertFalse(task.done())
                finish.assert_not_called()
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError) as caught:
                await task
            self.assertEqual(caught.exception.args, ("first",))
            finish.assert_called_once_with(job)
        self.assertEqual(self.events, ["fresh", "role", "ledger", "publish", "commit", "retire"])
