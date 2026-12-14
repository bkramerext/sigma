"""Offline regression for the two late authored-resource replay fences."""

import asyncio
import threading
import unittest
from contextlib import contextmanager
from decimal import Decimal
from types import SimpleNamespace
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
            1, 1000, Decimal("1"), "all_provider", Limits(30, 500000, 1000000, 4000)
        )
        self.policy = AsyncMock(return_value=self.budget)
        self.request = SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(registered_workspace_budget_policy=self.policy))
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

    async def execute(self):
        with patch.object(ingress, "operation_intent", return_value=self.operation):
            return await ingress.execute(
                self.request,
                self.registration,
                self.browser,
                self.selected,
                kind="lean_analysis",
                operation_id=self.operation.operation_id,
                resource_id="resource",
                semantic_input={},
                speaker="investigator",
                messages=[],
                resource_fence=self.ordinary,
                replay_resource_fence=self.fresh,
                publish=lambda _: self.fail("unexpected publication"),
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
                execute=lambda *_: SimpleNamespace(fetchone=lambda: {"saved": True})
            )
            yield db

        def first_miss(browser, operation, *, resource_fence):
            with resource_fence():
                return None

        with (
            patch.object(ingress, "replay_workspace", side_effect=first_miss),
            patch.object(ops, "verified_workspace", return_value=SimpleNamespace(
                workspace_id="workspace"
            )),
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
                return None

        self.fresh = changed
        with (
            patch.object(ingress, "replay_workspace", side_effect=miss),
            patch.object(ops, "verified_workspace", return_value=SimpleNamespace(
                workspace_id="workspace"
            )),
            patch.object(ops, "_marker", return_value="marker"),
            patch.object(ops, "role_fence") as role,
            patch.object(ops.cloud_research, "_transaction") as ledger,
        ):
            with self.assertRaisesRegex(ProjectError, "packet changed"):
                await self.execute()
        role.assert_not_called()
        ledger.assert_not_called()
        self.registration.workspace_route.assert_not_awaited()

    async def test_cancelled_reservation_retires_job_without_provider_dispatch(self):
        entered = threading.Event()
        release = threading.Event()
        abandoned = object()

        def reserve(*args, **kwargs):
            with kwargs["replay_resource_fence"]():
                entered.set()
                if not release.wait(timeout=5):
                    raise AssertionError("reservation test timed out")
                return abandoned

        with (
            patch.object(ingress, "replay_workspace", return_value=None),
            patch.object(ingress, "start_workspace", side_effect=reserve),
            patch.object(ingress, "finish_workspace") as finish,
        ):
            task = asyncio.create_task(self.execute())
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 5))
                task.cancel()
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            finish.assert_called_once_with(abandoned)
        self.registration.workspace_route.assert_not_awaited()
