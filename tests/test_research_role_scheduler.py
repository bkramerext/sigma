"""Actual portfolio scheduler with fresh routes and network-isolated mock transports."""

import asyncio
import json
import sqlite3
import unittest
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import httpx
import httpx2
from research_sessions_part1 import investigation, provider_response, setup, skeptic

from sigma import brainstorm_messages as bm
from sigma import chat
from sigma import research_role_ingress as ingress
from sigma import research_role_scheduler as scheduler
from sigma import research_sessions as rs
from sigma.context_optimization import OptimizationConfig
from sigma.inference_adapter import (
    UNKNOWN_USAGE,
    AttemptReceipt,
    CredentialLease,
    InferenceBinding,
    Limits,
    dispatch_openai,
)
from sigma.inference_vertex import VertexCapability, dispatch_vertex_raw
from sigma.projects import ProjectError
from sigma.provider_admission import _binding_json, _digest, _receipt_digest, _schema
from sigma.provider_job_lifecycle import _has_unaccounted_research_calls, _retired_research_attempts


class AdmittedScheduler(unittest.IsolatedAsyncioTestCase):
    async def _start_fixture(self, session_settings=None, *, modern=False):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        view, strategy, credential, config = await setup(Path(directory.name) / "fixture.sigma")
        path = view.path
        rs.save_limits(
            path,
            {
                **(rs.NEW_DEFAULT_LIMITS if modern else rs.DEFAULT_LIMITS),
                "research_rounds": 2,
                "turns_per_round": 1,
                "model_calls": 4,
            }
            if modern
            else {**rs.DEFAULT_LIMITS, "research_rounds": 2, "model_calls": 4},
        )
        selection = scheduler.AdmittedSelection(
            credential["identity"], config["model"], config["reasoning_effort"]
        )
        with (
            patch.object(rs, "auth_context", side_effect=AssertionError("Legacy auth")),
            patch.object(rs, "configuration", side_effect=AssertionError("Legacy model")),
            patch.object(rs, "_worker", new_callable=AsyncMock) as legacy_worker,
            patch.object(
                OptimizationConfig,
                "for_new_session",
                return_value=OptimizationConfig(),
            ),
        ):
            key = str(uuid4())
            started = await rs.start_session(
                path,
                strategy.id,
                key,
                view.project.id,
                credential["identity"],
                session_settings=session_settings,
                _admitted_selection=selection,
            )
            repeated = await rs.start_session(
                path,
                strategy.id,
                key,
                view.project.id,
                credential["identity"],
                session_settings=session_settings,
                _admitted_selection=selection,
            )
            self.assertEqual(repeated["id"], started["id"])
            with self.assertRaisesRegex(ProjectError, "Idempotency key"):
                await rs.start_session(
                    path, strategy.id, key, view.project.id, credential["identity"]
                )
            legacy_worker.assert_not_awaited()
        self.assertEqual(started["inference_admission_version"], ingress.VERSION)
        self.assertEqual(started["status"], "queued")
        self.assertNotIn(started["id"], rs._tasks)
        return path, started["id"]

    async def test_brainstorm_session_is_compatible_but_unrelated_caps_are_named(self):
        # Brainstorm changes the role schema, not the admitted provider route.
        path, session_id = await self._start_fixture(
            session_settings={
                "brainstorm_mode": True,
                "supervisor_mode": "none",
                "turn_limit": 2,
                "unlimited_turns": False,
            },
            modern=True,
        )
        record = rs._read(path, session_id)
        self.assertEqual(record["research_context_version"], 3)
        self.assertEqual(record[bm.KEY], bm.VERSION)
        self.assertNotIn("iteration_contract_version", record)
        scheduler.validate_admitted_configuration(record, path)
        for malformed in (
            {**record, "iteration_contract_version": rs.CONTRACT_VERSION},
            {**record, bm.KEY: None},
            {
                **record,
                "session_settings": {**record["session_settings"], "brainstorm_mode": False},
            },
        ):
            with self.assertRaisesRegex(
                ProjectError, "research context/iteration contract mismatch"
            ):
                scheduler.validate_admitted_configuration(malformed, path)

        changed = {
            **record,
            "session_settings": {**record["session_settings"], "unlimited_turns": True},
            "maximum_input_tokens_per_session": 4096,
        }
        with self.assertRaises(ProjectError) as caught:
            scheduler.validate_admitted_configuration(changed, path)
        message = str(caught.exception)
        self.assertIn("Unsupported by the selected execution route", message)
        self.assertIn("Unlimited turns", message)
        self.assertIn("maximum input-token cap", message)
        self.assertNotIn("brainstorm", message.lower())
        self.assertNotIn("4096", message)

        # Restoring compatible settings changes only admission diagnostics;
        # no provider call is needed and no restriction is bypassed.
        scheduler.validate_admitted_configuration(record, path)

    async def test_public_admitted_start_and_control_own_one_worker(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        view, strategy, credential, config = await setup(Path(directory.name) / "fixture.sigma")
        path = view.path
        rs.save_limits(path, {**rs.DEFAULT_LIMITS, "research_rounds": 2, "model_calls": 4})
        selection = scheduler.AdmittedSelection(
            credential["identity"], config["model"], config["reasoning_effort"]
        )
        resolver = AsyncMock()
        lifecycle = Mock(spec=scheduler.FundedLifecycle)
        entered = asyncio.Event()
        owners = []

        async def worker(session_id, project_path):
            self.assertEqual(project_path, path)
            self.assertIs(rs._tasks[session_id], asyncio.current_task())
            self.assertIn(session_id, rs._control)
            owners.append(asyncio.current_task())
            entered.set()
            await asyncio.Event().wait()

        with (
            patch.object(rs, "auth_context", side_effect=AssertionError("Legacy auth")),
            patch.object(rs, "configuration", side_effect=AssertionError("Legacy model")),
            patch.object(rs, "_worker", side_effect=worker),
            patch.object(
                OptimizationConfig,
                "for_new_session",
                return_value=OptimizationConfig(),
            ),
        ):
            key = str(uuid4())
            started = await scheduler.start_admitted_session(
                path,
                strategy.id,
                key,
                view.project.id,
                credential["identity"],
                selection=selection,
                resolver=resolver,
                lifecycle=lifecycle,
            )
            session_id = started["id"]
            try:
                first = rs._tasks[session_id]
                await asyncio.wait_for(entered.wait(), timeout=5)
                repeated = await scheduler.start_admitted_session(
                    path,
                    strategy.id,
                    key,
                    view.project.id,
                    credential["identity"],
                    selection=selection,
                    resolver=resolver,
                    lifecycle=lifecycle,
                )
                self.assertEqual(repeated["id"], session_id)
                self.assertIs(rs._tasks[session_id], first)
                self.assertEqual(owners, [first])
                paused = await scheduler.control_admitted_session(path, session_id, "pause")
                self.assertEqual(paused["status"], "paused")
                self.assertTrue(first.done())
                self.assertNotIn(session_id, rs._tasks)
                with self.assertRaisesRegex(ProjectError, "fresh admitted"):
                    await scheduler.control_admitted_session(path, session_id, "resume")
                entered.clear()
                resumed = await scheduler.control_admitted_session(
                    path, session_id, "resume", resolver=resolver, lifecycle=lifecycle
                )
                self.assertEqual(resumed["status"], "queued")
                second = rs._tasks[session_id]
                self.assertIsNot(first, second)
                await asyncio.wait_for(entered.wait(), timeout=5)
                stopped = await scheduler.control_admitted_session(path, session_id, "stop")
                self.assertEqual(stopped["status"], "stopped")
                self.assertTrue(second.done())
                self.assertEqual(owners, [first, second])
                self.assertNotIn(session_id, rs._tasks)
                self.assertNotIn(session_id, rs._control)
                resolver.assert_not_awaited()
            finally:
                task = rs._tasks.get(session_id)
                if task is not None:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    async def test_public_launch_stop_before_coroutine_starts(self):
        path, session_id = await self._start_fixture()
        resolver = AsyncMock()
        lifecycle = Mock(spec=scheduler.FundedLifecycle)
        with patch.object(rs, "_worker", new_callable=AsyncMock) as worker:
            await scheduler._launch_owned_worker(path, session_id, resolver, lifecycle)
            task = rs._tasks[session_id]
            stopped = await scheduler.control_admitted_session(path, session_id, "stop")
            self.assertEqual(stopped["status"], "stopped")
            self.assertTrue(task.done())
            self.assertNotIn(session_id, rs._tasks)
            self.assertNotIn(session_id, rs._control)
            worker.assert_not_awaited()
            resolver.assert_not_awaited()

    async def test_shared_resume_recovers_queue_after_lease_race(self):
        from sigma import cloud_auth, cloud_workspaces
        from sigma import project_collaboration as shared

        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        view, strategy, credential, config = await setup(root / "fixture.sigma")
        path = view.path
        selection = scheduler.AdmittedSelection(
            credential["identity"], config["model"], config["reasoning_effort"]
        )
        principal = cloud_auth.Principal(
            subject="fixture-shared-owner", email="owner@example.org", role="member"
        )
        workspace = cloud_workspaces.Workspace(
            workspace_id="owner-workspace",
            subject_hash="owner-hash",
            path=root,
            email=principal.email,
            verified_subject=principal.subject,
        )
        lifecycle = Mock(spec=scheduler.FundedLifecycle)
        lifecycle.prepare_and_claim.return_value = True
        entered = asyncio.Event()

        async def resolve(_identity):
            entered.set()
            await asyncio.Event().wait()
            raise AssertionError("Stopped worker must not dispatch")

        launch = scheduler._launch_owned_worker
        competing_lease = None

        async def lose_lease_race(*args, **kwargs):
            nonlocal competing_lease
            collaborator = cloud_auth.Principal(
                subject="fixture-shared-collaborator",
                email="collaborator@example.org",
                role="member",
            )
            collaborator_workspace = cloud_workspaces.Workspace(
                workspace_id="collaborator-workspace",
                subject_hash="collaborator-hash",
                path=root / "collaborator-workspace",
                email=collaborator.email,
                verified_subject=collaborator.subject,
            )
            with (
                patch.object(cloud_workspaces, "current", return_value=collaborator_workspace),
                patch.object(cloud_auth, "current_principal", return_value=collaborator),
            ):
                competing_lease = shared.acquire_lease(path, "Paper generation")
            self.assertIsNotNone(competing_lease)
            return await launch(*args, **kwargs)

        with (
            patch.object(cloud_workspaces, "storage_root", return_value=root),
            patch.object(cloud_workspaces, "current", return_value=workspace),
            patch.object(cloud_auth, "current_principal", return_value=principal),
            patch.object(rs.cloud_research, "billing_enabled", return_value=True),
            patch.object(rs, "auth_context", side_effect=AssertionError("Legacy auth")),
            patch.object(rs, "configuration", side_effect=AssertionError("Legacy model")),
            patch.object(
                OptimizationConfig,
                "for_new_session",
                return_value=OptimizationConfig(),
            ),
        ):
            shared.register_owner(view)
            rs.save_limits(path, {**rs.DEFAULT_LIMITS, "research_rounds": 2, "model_calls": 4})
            started = await rs.start_session(
                path,
                strategy.id,
                str(uuid4()),
                view.project.id,
                credential["identity"],
                _admitted_selection=selection,
            )
            session_id = started["id"]
            self.assertEqual(started["status"], "queued")
            self.assertNotIn(session_id, rs._tasks)
            await scheduler.control_admitted_session(path, session_id, "stop")
            with shared._db() as db:
                reservation = db.execute(
                    "SELECT creator_hash,artifact_id FROM shared_run_reservations "
                    "WHERE path=? AND kind='session' AND run_id=?",
                    (path, session_id),
                ).fetchone()
                assert reservation is not None
                self.assertEqual(reservation["creator_hash"], workspace.subject_hash)
                self.assertEqual(reservation["artifact_id"], session_id)
                db.execute(
                    "INSERT INTO shared_collaborators(path,email) VALUES (?,?)",
                    (path, "collaborator@example.org"),
                )
            try:
                with (
                    patch.object(scheduler, "_launch_owned_worker", side_effect=lose_lease_race),
                    self.assertRaisesRegex(ProjectError, "being used by collaborator@example.org"),
                ):
                    await scheduler.control_admitted_session(
                        path, session_id, "resume", resolver=resolve, lifecycle=lifecycle
                    )
                self.assertNotIn(session_id, rs._tasks)
                before = rs._read(path, session_id)
                self.assertEqual(before["status"], "queued")
                lifecycle.prepare_and_claim.assert_not_called()
            finally:
                shared.release_lease(path, competing_lease)
            recovered = await scheduler.control_admitted_session(
                path, session_id, "resume", resolver=resolve, lifecycle=lifecycle
            )
            self.assertEqual(recovered["status"], "queued")
            after = rs._read(path, session_id)
            for field in (
                "deadline_at",
                "stopped_duration_seconds",
                "call_limit",
                "calls_used",
                "steps",
                "events",
            ):
                self.assertEqual(before.get(field), after.get(field))
            worker = rs._tasks[session_id]
            try:
                await asyncio.wait_for(entered.wait(), timeout=10)
                with self.assertRaises(ProjectError):
                    await scheduler.control_admitted_session(
                        path, session_id, "resume", resolver=resolve, lifecycle=lifecycle
                    )
                self.assertIs(rs._tasks[session_id], worker)
                lifecycle.prepare_and_claim.assert_called_once()
                paused = await scheduler.control_admitted_session(path, session_id, "pause")
                self.assertEqual(paused["status"], "paused")
                self.assertTrue(worker.done())
                lifecycle.finish.assert_called_once()
            finally:
                if not worker.done():
                    worker.cancel()
                    await asyncio.gather(worker, return_exceptions=True)

    async def test_public_pause_before_coroutine_starts(self):
        path, session_id = await self._start_fixture()
        resolver = AsyncMock()
        lifecycle = Mock(spec=scheduler.FundedLifecycle)
        with patch.object(rs, "_worker", new_callable=AsyncMock) as worker:
            await scheduler._launch_owned_worker(path, session_id, resolver, lifecycle)
            task = rs._tasks[session_id]
            paused = await scheduler.control_admitted_session(path, session_id, "pause")
            self.assertEqual(paused["status"], "paused")
            self.assertTrue(task.done())
            self.assertNotIn(session_id, rs._tasks)
            self.assertNotIn(session_id, rs._control)
            worker.assert_not_awaited()
            resolver.assert_not_awaited()
            lifecycle.prepare_and_claim.assert_not_called()

    async def test_clean_resume_preserves_budget_and_requires_fresh_authority(self):
        path, session_id = await self._start_fixture()
        stopped = await rs.control_session(path, session_id, "stop")
        self.assertEqual(stopped["status"], "stopped")
        before = rs._read(path, session_id)
        with (
            patch.object(rs, "auth_context", side_effect=AssertionError("Historical auth")),
            patch.object(rs, "configuration", side_effect=AssertionError("Historical model")),
            patch.object(rs, "_worker", new_callable=AsyncMock) as worker,
        ):
            with self.assertRaisesRegex(ProjectError, "fresh admitted"):
                await rs.control_session(path, session_id, "resume")
            resumed = await scheduler.prepare_admitted_resume(path, session_id)
            worker.assert_not_awaited()
        self.assertEqual(resumed["status"], "queued")
        after = rs._read(path, session_id)
        for key in ("steps", "artifacts", "call_limit", "calls_used", "identity_hash"):
            self.assertEqual(before[key], after[key])
        self.assertNotIn(session_id, rs._tasks)

    async def test_resume_budget_denial_preserves_checkpoint(self):
        path, session_id = await self._start_fixture()
        await rs.control_session(path, session_id, "stop")
        before = rs._read(path, session_id)
        lifecycle = Mock(spec=scheduler.FundedLifecycle)
        lifecycle.validate_resume_budget.side_effect = ProjectError("Research budget changed.")
        resolver = AsyncMock()
        with (
            patch.object(rs, "_worker", new_callable=AsyncMock) as worker,
            self.assertRaisesRegex(ProjectError, "Research budget changed"),
        ):
            await scheduler.control_admitted_session(
                path, session_id, "resume", resolver=resolver, lifecycle=lifecycle
            )
        lifecycle.validate_resume_budget.assert_called_once_with(path, before)
        lifecycle.prepare_and_claim.assert_not_called()
        resolver.assert_not_awaited()
        worker.assert_not_awaited()
        self.assertEqual(rs._read(path, session_id), before)

    async def test_resume_refuses_unreconciled_step(self):
        path, session_id = await self._start_fixture()
        await rs.control_session(path, session_id, "stop")
        record = rs._read(path, session_id)
        # Use a saved checkpoint representing an uncertain physical attempt.
        record["steps"].append({"id": str(uuid4()), "status": "interrupted"})
        rs._save(path, record)
        with self.assertRaisesRegex(ProjectError, "earlier provider request has an unknown"):
            await scheduler.prepare_admitted_resume(path, session_id)
        self.assertEqual(rs._read(path, session_id)["status"], "stopped")

    async def test_legacy_reconnect_never_relaunches_admitted_queue(self):
        path, session_id = await self._start_fixture()
        with (
            patch.object(rs.cloud_research, "billing_enabled", return_value=True),
            patch.object(rs.cloud_research, "reconcile_orphaned_jobs") as reconcile,
            patch.object(rs, "_worker", new_callable=AsyncMock) as legacy_worker,
        ):
            await rs.ensure_queued_workers(path)
        reconcile.assert_not_called()
        legacy_worker.assert_not_awaited()
        self.assertEqual(rs._read(path, session_id)["status"], "queued")

    async def test_stop_wins_before_running_checkpoint_transaction(self):
        path, session_id = await self._start_fixture()
        authority = AsyncMock()
        real_lock = scheduler.project_write_lock
        resolved = False
        stopped = False

        async def resolve(identity):
            nonlocal resolved
            resolved = True
            binding = InferenceBinding(
                owner="fixture-owner",
                project=identity.project_id,
                operation_id=identity.session_id,
                attempt_id=identity.attempt_id,
                connection_id="fixture-connection",
                family="openai",
                kind="api_key",
                funding="api_key",
                inference_principal="fixture-account",
                billing_project=None,
                location=None,
                authorization_generation="fixture-generation",
                model="gpt-6.1-sol",
                effort="high",
            )
            return ingress.ResearchRoleRoute(
                binding, authority, Limits(30, 500_000, 1_000_000, 4000)
            )

        @contextmanager
        def stop_before_lock(project_path, **kwargs):
            nonlocal stopped
            if resolved and not stopped:
                # Model a competing process winning the actual project lock
                # immediately before the scheduler prepares its checkpoint.
                with real_lock(project_path):
                    record = rs._read(project_path, session_id)
                    record["status"] = "stopped"
                    for branch in record["strategy_runs"]:
                        branch["status"] = "stopped"
                    rs._save(project_path, record)
                stopped = True
            with real_lock(project_path, **kwargs):
                yield

        with (
            patch.object(scheduler, "project_write_lock", side_effect=stop_before_lock),
            patch.object(ingress, "dispatch_saved_role", new_callable=AsyncMock) as dispatch,
        ):
            await scheduler.run_admitted_portfolio(path, session_id, resolve)
        self.assertTrue(stopped)
        dispatch.assert_not_awaited()
        authority.before_dispatch.assert_not_awaited()
        record = rs._read(path, session_id)
        self.assertEqual(record["status"], "stopped")
        self.assertEqual(record["calls_used"], 0)
        self.assertEqual(record["steps"], [])

    async def test_actual_scheduler_switches_and_commits_saved_roles(self):
        await self._exercise_scheduler_roles(invalid_vertex=False)

    async def test_vertex_terminal_invalid_domain_response_reports_exact_phase(self):
        await self._exercise_scheduler_roles(invalid_vertex=True)

    async def test_vertex_max_tokens_pause_names_limit_without_accepting_output(self):
        await self._exercise_scheduler_roles(invalid_vertex=False, clipped_vertex=True)

    async def test_vertex_max_tokens_without_usage_remains_unresolved(self):
        await self._exercise_scheduler_roles(
            invalid_vertex=False, clipped_vertex=True, unknown_vertex_usage=True
        )

    async def _exercise_scheduler_roles(
        self,
        *,
        invalid_vertex: bool,
        clipped_vertex: bool = False,
        unknown_vertex_usage: bool = False,
    ):
        path, session_id = await self._start_fixture()
        routes = []
        authorities = []
        physical = []
        limits = Limits(30, 500_000, 1_000_000, 4000)

        async def resolve(identity):
            vertex = len(routes) == 1
            binding = InferenceBinding(
                owner="fixture-owner",
                project=identity.project_id,
                operation_id=identity.session_id,
                attempt_id=identity.attempt_id,
                connection_id=f"connection-{len(routes)}",
                family="vertex" if vertex else "openai",
                kind="gemini" if vertex else "api_key",
                funding="google_project" if vertex else "api_key",
                inference_principal=f"account-{len(routes)}",
                billing_project="fixture-project" if vertex else None,
                location="global" if vertex else None,
                authorization_generation=f"generation-{len(routes)}",
                model="gemini-3.5-flash" if vertex else "gpt-6.1-sol",
                effort="high",
            )
            authority = AsyncMock()
            authority.resolve.return_value = CredentialLease(
                binding,
                {"access_token": "fixture-vertex-opaque-4fa"}
                if vertex
                else {
                    "mode": "api_key",
                    "status": "connected",
                    "token": f"fixture-openai-opaque-{len(routes)}-43aa",
                },
            )
            if authorities:
                authorities[-1].resolve.side_effect = ProjectError("Old provider disconnected")
            authorities.append(authority)
            routes.append(identity)
            capability = (
                VertexCapability(
                    binding.connection_id,
                    binding.model,
                    "global",
                    "high",
                    "HIGH",
                    (binding.model,),
                    False,
                )
                if vertex
                else None
            )
            return ingress.ResearchRoleRoute(
                binding, authority, limits, vertex_capability=capability
            )

        async def openai_fixture(prepared, **kwargs):
            binding = prepared.admission.binding

            async def handler(request):
                payload = json.loads(request.content)
                identity = next(item for item in routes if item.attempt_id == binding.attempt_id)
                self.assertEqual(payload["model"], binding.model)
                physical.append(identity.attempt_id)
                output = (
                    investigation(identity.cycle)
                    if identity.role == "investigator"
                    else skeptic(identity.cycle)
                )
                return httpx.Response(
                    200, json={**provider_response(output), "model": binding.model}
                )

            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handler))

        async def vertex_fixture(binding, **kwargs):
            async def handler(request):
                identity = next(item for item in routes if item.attempt_id == binding.attempt_id)
                self.assertEqual(identity.role, "skeptic")
                self.assertIn(investigation(1)["claim"], request.content.decode())
                physical.append(identity.attempt_id)
                return httpx2.Response(
                    200,
                    json={
                        "modelVersion": binding.model,
                        "responseId": "fixture-review",
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [
                                        {
                                            "text": json.dumps(
                                                {
                                                    "response": "fixture-private-response-not-for-logs"
                                                }
                                                if invalid_vertex
                                                else skeptic(1)
                                            )
                                        }
                                    ],
                                },
                                "finishReason": "MAX_TOKENS" if clipped_vertex else "STOP",
                            }
                        ],
                        "usageMetadata": {}
                        if unknown_vertex_usage
                        else {
                            "promptTokenCount": 120,
                            "candidatesTokenCount": 80,
                            "thoughtsTokenCount": 0,
                            "totalTokenCount": 200,
                        },
                    },
                )

            return await dispatch_vertex_raw(
                binding, **kwargs, transport=httpx2.MockTransport(handler)
            )

        with (
            patch.object(ingress, "dispatch_openai", side_effect=openai_fixture),
            patch.object(ingress, "dispatch_vertex_raw", side_effect=vertex_fixture),
            patch.object(rs, "auth_context", side_effect=ProjectError("Old provider unavailable")),
            patch.object(rs, "configuration", side_effect=ProjectError("Old model unavailable")),
        ):
            if invalid_vertex or clipped_vertex:
                with self.assertLogs("sigma.lifecycle.research", level="WARNING") as captured:
                    await scheduler.run_admitted_portfolio(path, session_id, resolve)
                summary = "\n".join(captured.output)
                self.assertIn("research role not accepted", summary)
                self.assertIn(
                    "phase=provider_response" if clipped_vertex else "phase=domain_validation",
                    summary,
                )
                self.assertIn("http_status=200", summary)
                self.assertIn("receipt_state=terminal", summary)
                if invalid_vertex:
                    self.assertIn("missing", summary)
                self.assertNotIn("fixture-private-response-not-for-logs", summary)
            else:
                await scheduler.run_admitted_portfolio(path, session_id, resolve)
        finished = rs._read(path, session_id)
        if invalid_vertex or clipped_vertex:
            self.assertEqual(finished["status"], "paused")
            self.assertEqual(len(finished["artifacts"]), 0)
            self.assertEqual(len(physical), 2)
            failed = finished["steps"][-1]
            self.assertEqual(failed["role"], "skeptic")
            self.assertEqual(failed["failure_kind"], "admitted_attempt_not_accepted")
            self.assertIn("HTTP 200", failed["reason"])
            self.assertNotIn("fixture-private-response-not-for-logs", failed["reason"])
            self.assertNotIn("output", failed)
            self.assertEqual(failed["inference_observation"]["receipt_state"], "terminal")
            if clipped_vertex:
                self.assertEqual(failed["status"], "incomplete")
                self.assertEqual(failed["failure_stage"], "provider_response")
                self.assertEqual(failed["incomplete_reason"], "max_output_tokens")
                self.assertEqual(failed["output_token_limit"], 4000)
                self.assertIn("output limit reached", failed["reason"])
                if unknown_vertex_usage:
                    self.assertEqual(finished["current_action"], "Paused · provider attempt")
                else:
                    self.assertEqual(finished["current_action"], "Paused · output limit")
                    self.assertIn("Vertex returned MAX_TOKENS.", finished["message"])
                    self.assertIn("4,000-token limit", finished["message"])
            else:
                self.assertEqual(failed["failure_stage"], "domain_validation")
                self.assertIn("Schema validation:", failed["reason"])
            authorities[-1].finish.assert_awaited_once()
            return
        self.assertEqual(len(finished["artifacts"]), 2, finished.get("message"))
        self.assertEqual(
            [step["role"] for step in finished["steps"]],
            ["investigator", "skeptic", "investigator", "skeptic"],
        )
        self.assertEqual(
            [step["provenance"]["provider"] for step in finished["steps"]],
            ["openai", "vertex", "openai", "openai"],
        )
        self.assertEqual(len(set(physical)), 4)
        self.assertEqual(finished["calls_used"], 4)
        for step, authority in zip(finished["steps"], authorities, strict=True):
            authority.resolve.assert_awaited_once()
            authority.before_dispatch.assert_awaited_once()
            authority.finish.assert_awaited_once()
            self.assertEqual(
                step["inference_observation"]["claim_id"], authority.finish.await_args.args[2]
            )
            self.assertEqual(step["status"], "completed")
        self.assertIsNone(finished["estimated_cost_usd"])
        with self.assertRaisesRegex(ProjectError, "earlier provider request has an unknown"):
            await scheduler.run_admitted_portfolio(path, session_id, resolve)
        self.assertEqual(len(physical), 4)

    async def test_actual_supervisor_checkpoint_retains_usage_for_invalid_response(self):
        await self._exercise_supervisor_checkpoint(modern=False)

    async def test_modern_paired_start_and_supervisor(self):
        await self._exercise_supervisor_checkpoint(modern=True)

    def test_admitted_history_requires_exact_terminal_wire_and_dependency_identity(self):
        from sigma.provider_vertex_json import VertexDomainJSON
        from sigma.research_adaptive_iteration_records import (
            _committed_pairs,
            _retrieval_dependencies,
        )
        from sigma.research_admitted_evidence import FIELD, accepted_evidence, observe_wire
        from sigma.research_iteration import AcceptedRole, PairObservation, Scope

        scope = Scope("session", "strategy", 2)
        earlier_scope = Scope("session", "strategy", 1)
        steps = []
        rows = [
            {
                "request_id": "request",
                "dependency_key": "source",
                "condition_fingerprint": "condition",
                "dependency_outcome": "unavailable",
                "kind": "source_passage",
                "status": "unavailable",
                "target": "must not persist in minimized projection",
            }
        ]
        for index, role in enumerate(("investigator", "skeptic")):
            identifier = f"step-{index}"
            semantic = {
                "instructions": "Fixture role",
                "input": json.dumps({"context_retrieval_results": rows}),
                "text": {"format": {"name": f"research_{role}", "schema": {"type": "object"}}},
            }
            family = "openai" if index == 0 else "vertex"
            payload = (
                {"input": semantic["input"], "instructions": semantic["instructions"]}
                if index == 0
                else {
                    "contents": [{"role": "user", "parts": [{"text": semantic["input"]}]}],
                    "systemInstruction": {
                        "parts": [
                            {
                                "text": VertexDomainJSON(
                                    semantic["text"]["format"]["schema"]
                                ).instructions(semantic["instructions"])
                            }
                        ]
                    },
                    "generationConfig": {"responseMimeType": "application/json"},
                }
            )
            evidence = observe_wire(json.dumps(payload).encode(), family, semantic, identifier)
            step = {
                "id": identifier,
                "role": role,
                "strategy_id": earlier_scope.strategy_id,
                "cycle": earlier_scope.cycle,
                "status": "completed",
                "inference_admission_version": 1,
                "semantic_checkpoint": ingress._checkpoint(role, semantic),
                "provenance": {"provider": family, "attempt_id": identifier, "model": "model"},
                "inference_observation": {
                    "attempt_id": identifier,
                    "claim_id": f"claim-{index}",
                    "provider": family,
                    "model": "model",
                    "receipt_state": "terminal",
                    "request_sha256": evidence["wire_sha256"],
                },
                FIELD: evidence,
            }
            self.assertIsNotNone(accepted_evidence(step))
            self.assertNotIn("target", evidence["context_retrieval_outcomes"][0])
            steps.append(step)
        record = {
            "id": scope.session_id,
            "project_id": "project",
            "inference_admission_version": 1,
            "steps": steps,
            "artifacts": [
                {
                    "strategy_cycle": 1,
                    "session_id": scope.session_id,
                    "project_id": "project",
                    "strategy_id": scope.strategy_id,
                    "iteration_checkpoint": {
                        "investigator_step_id": "step-0",
                        "skeptic_step_id": "step-1",
                    },
                }
            ],
        }
        pair = PairObservation(
            scope,
            AcceptedRole(scope, "investigator", "next-investigator"),
            AcceptedRole(scope, "skeptic", "next-skeptic"),
        )
        self.assertEqual(_committed_pairs(record, pair), [])
        # Unit-test the projection reader seam; registered acceptance separately
        # proves the real durable ledger, not this synthetic fixture.
        history = _committed_pairs(record, pair, settled_reader=accepted_evidence)
        self.assertEqual(len(history), 1)
        _, blocked, _ = _retrieval_dependencies(
            record, pair, history=history, settled_reader=accepted_evidence
        )
        self.assertEqual([item.dependency_id for item in blocked], ["source"])
        marker = steps[1].pop("inference_admission_version")
        steps[1]["provider_input_audit"] = {
            "status": "provider_response_received",
            "context_retrieval_outcomes": rows,
        }
        self.assertEqual(_committed_pairs(record, pair, settled_reader=accepted_evidence), [])
        self.assertEqual(
            _committed_pairs(record, pair, settled_reader=lambda step: step[FIELD]), []
        )
        steps[1].pop("provider_input_audit")
        steps[1]["inference_admission_version"] = marker
        steps[1]["inference_observation"]["receipt_state"] = "unknown"
        self.assertIsNone(accepted_evidence(steps[1]))
        self.assertEqual(_committed_pairs(record, pair, settled_reader=accepted_evidence), [])
        steps[1]["inference_observation"]["receipt_state"] = "terminal"
        steps[1]["semantic_checkpoint"]["sha256"] = "0" * 64
        self.assertIsNone(accepted_evidence(steps[1]))
        self.assertEqual(_committed_pairs(record, pair, settled_reader=accepted_evidence), [])
        steps[1]["semantic_checkpoint"]["sha256"] = steps[1][FIELD]["semantic_sha256"]
        from sigma.research_admitted_evidence import _digest

        evidence = steps[1][FIELD]
        evidence["guidance_receipt"] = "accepted_response_not_acknowledgment"
        evidence["projection_sha256"] = _digest(
            {key: value for key, value in evidence.items() if key != "projection_sha256"}
        )
        self.assertIsNone(accepted_evidence(steps[1]))
        evidence["guidance_receipt"] = "unknown"
        evidence["context_retrieval_outcomes"] = [{"passage_ids": [123]}]
        evidence["projection_sha256"] = _digest(
            {key: value for key, value in evidence.items() if key != "projection_sha256"}
        )
        self.assertIsNone(accepted_evidence(steps[1]))

    def test_adaptive_reader_requires_worker_scope_and_verified_budget(self):
        from decimal import Decimal

        from sigma.research_iteration_checkpoints import dispatch_checkpoint

        path = "/fixture"
        record = {
            "id": "session",
            "project_id": "project",
            "inference_admission_version": ingress.VERSION,
            "steps": [],
        }
        with self.assertRaisesRegex(ProjectError, "trusted funded research authority"):
            scheduler.adaptive_settlement_reader(path, record)
        lifecycle = Mock(spec=scheduler.FundedLifecycle)
        budget = (4, 10000, "metered", Decimal(1))
        lifecycle.verified_budget.return_value = budget
        step = {
            "id": "attempt",
            "role": "investigator",
            "strategy_id": "strategy",
            "cycle": 1,
            "inference_admission_version": ingress.VERSION,
            "context_artifact_ids": [],
            "iteration_question_sha256": scheduler._iteration_question_digest("question"),
            "iteration_dispatch": dispatch_checkpoint(
                scheduler.Scope("session", "strategy", 1),
                "investigator",
                "question",
                [],
                policy_version=scheduler.LEGACY_VERSION,
            ),
        }
        record["steps"].append(step)
        token = scheduler._execution.set(
            scheduler._Execution(path, "session", AsyncMock(), lifecycle)
        )
        try:
            reader = scheduler.adaptive_settlement_reader(path, record)
            lifecycle.verified_budget.assert_called_once_with(path, record)
            with patch.object(scheduler.admitted_evidence, "settled_evidence") as settled:
                settled.return_value = {"projection": "fixture"}
                self.assertEqual(reader(step), {"projection": "fixture"})
                settled.assert_called_once_with(
                    step, path=path, project_id="project", session_id="session", budget=budget
                )
                self.assertIsNone(reader({**step, "cycle": 2}))
                record["steps"].append(step.copy())
                self.assertIsNone(reader(step))
                settled.assert_called_once()
        finally:
            scheduler._execution.reset(token)

    async def test_modern_dispatch_checkpoint_rejects_tampered_action(self):
        path, session_id = await self._start_fixture({"supervisor_mode": "none", "turn_limit": 2})
        record = rs._read(path, session_id)
        strategy_id = record["strategy_runs"][0]["strategy_id"]
        step = {
            "role": "investigator",
            "strategy_id": strategy_id,
            "cycle": 1,
            "context_artifact_ids": [],
            "iteration_question_sha256": scheduler._iteration_question_digest(
                record["strategy_runs"][0]["current_question"]
            ),
            "iteration_dispatch": {
                "contract_version": rs.CONTRACT_VERSION,
                "policy_version": rs.LEGACY_VERSION,
                "action_id": "foreign:1:investigator",
                "action_cycle": 1,
                "question": record["strategy_runs"][0]["current_question"],
                "basis_artifact_ids": [],
            },
        }
        record["steps"].append(step)
        with self.assertRaisesRegex(ProjectError, "dispatch checkpoint changed"):
            scheduler.validate_admitted_configuration(record, path)

    async def _exercise_supervisor_checkpoint(self, *, modern):
        settings = {"supervisor_mode": "none", "turn_limit": 2}
        if modern:
            path, session_id = await self._start_fixture(settings)
            record = rs._read(path, session_id)
            self.assertEqual(record["research_context_version"], 3)
            self.assertEqual(record["iteration_contract_version"], rs.CONTRACT_VERSION)
            self.assertEqual(record["call_limit"], 6)
        else:
            path, session_id = await self._start_fixture()
            record = rs._read(path, session_id)
            record["session_settings"] = rs._requested_session_configuration(settings)
            record["supervisor_ceiling_calls"] = 2
            record["call_limit"] = 6
            rs._save(path, record)
        routes = []
        authorities = []
        physical = []
        assessment = {
            "assessment": "Independent review",
            "dimensions": {
                "objective_alignment": 6,
                "originality": 5,
                "substantive_advancement": 5,
                "evidence_validation": 4,
                "research_health": 7,
            },
            "action": "continue",
            "recipient": None,
            "guidance": "",
            "breakthrough_candidate": False,
            "breakthrough_detail": "",
        }

        async def resolve(identity):
            vertex = modern and identity.role == "skeptic" and identity.cycle == 1
            binding = InferenceBinding(
                "fixture-owner",
                identity.project_id,
                identity.session_id,
                identity.attempt_id,
                f"connection-{len(routes)}",
                "vertex" if vertex else "openai",
                "gemini" if vertex else "api_key",
                "google_project" if vertex else "api_key",
                f"principal-{len(routes)}",
                "fixture-project" if vertex else None,
                "global" if vertex else None,
                f"generation-{len(routes)}",
                "gemini-3.5-flash" if vertex else "gpt-6.1-sol",
                "high" if vertex else "low",
            )
            authority = AsyncMock()
            authority.resolve.return_value = CredentialLease(
                binding,
                {"access_token": "fixture-vertex-opaque-4fa"}
                if vertex
                else {"mode": "api_key", "status": "connected", "token": "fixture-secret"},
            )
            if modern and authorities:
                authorities[-1].resolve.side_effect = ProjectError("Prior provider disconnected")

            async def before_dispatch(wire, lease, claim_id):
                scheduler.require_saved_role_intent(identity, binding)

            authority.before_dispatch.side_effect = before_dispatch
            routes.append(identity)
            authorities.append(authority)
            capability = (
                VertexCapability(
                    binding.connection_id,
                    binding.model,
                    "global",
                    "high",
                    "HIGH",
                    (binding.model,),
                    False,
                )
                if vertex
                else None
            )
            return ingress.ResearchRoleRoute(
                binding,
                authority,
                Limits(30, 500_000, 1_000_000, 4000),
                vertex_capability=capability,
            )

        async def adapter(prepared, **kwargs):
            binding = prepared.admission.binding
            identity = next(item for item in routes if item.attempt_id == binding.attempt_id)

            async def handler(request):
                physical.append(identity.attempt_id)
                if identity.role == "supervisor":
                    self.assertIn(investigation(identity.cycle)["claim"], request.content.decode())
                    output = assessment if identity.cycle == 1 else {"invalid": True}
                    response = {
                        "status": "completed",
                        "usage": {"input_tokens": 120, "output_tokens": 80},
                        "output": [
                            {
                                "type": "message",
                                "content": [{"type": "output_text", "text": json.dumps(output)}],
                            }
                        ],
                    }
                else:
                    output = (
                        investigation(identity.cycle)
                        if identity.role == "investigator"
                        else skeptic(identity.cycle)
                    )
                    response = provider_response(output)
                return httpx.Response(200, json={**response, "model": binding.model})

            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handler))

        async def vertex_fixture(binding, **kwargs):
            async def handler(request):
                identity = next(item for item in routes if item.attempt_id == binding.attempt_id)
                self.assertEqual((identity.role, identity.cycle), ("skeptic", 1))
                self.assertIn(investigation(1)["claim"], request.content.decode())
                physical.append(identity.attempt_id)
                return httpx2.Response(
                    200,
                    json={
                        "modelVersion": binding.model,
                        "responseId": "fixture-modern-review",
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [{"text": json.dumps(skeptic(1))}],
                                },
                                "finishReason": "STOP",
                            }
                        ],
                        "usageMetadata": {
                            "promptTokenCount": 120,
                            "candidatesTokenCount": 80,
                            "thoughtsTokenCount": 0,
                            "totalTokenCount": 200,
                        },
                    },
                )

            return await dispatch_vertex_raw(
                binding, **kwargs, transport=httpx2.MockTransport(handler)
            )

        with (
            patch.object(ingress, "dispatch_openai", side_effect=adapter),
            patch.object(ingress, "dispatch_vertex_raw", side_effect=vertex_fixture),
            patch.object(chat, "dispatch_openai", side_effect=adapter),
            patch.object(chat, "respond", side_effect=AssertionError("Legacy Supervisor")),
            patch.object(rs, "auth_context", side_effect=AssertionError("Legacy auth")),
            patch.object(rs, "configuration", side_effect=AssertionError("Legacy model")),
        ):
            await scheduler.run_admitted_portfolio(path, session_id, resolve)
        record = rs._read(path, session_id)
        self.assertEqual(len(record["artifacts"]), 2, record.get("message"))
        self.assertEqual(
            [identity.role for identity in routes],
            ["investigator", "skeptic", "supervisor"] * 2,
        )
        self.assertEqual(len(set(physical)), 6)
        self.assertEqual(record["calls_used"], 6)
        self.assertEqual(record["tokens_used"], 1200)
        if modern:
            self.assertEqual(
                [step["provenance"]["provider"] for step in record["steps"]],
                ["openai", "vertex", "openai", "openai"],
            )
            for artifact in record["artifacts"]:
                checkpoint = artifact["iteration_checkpoint"]
                for role in ("investigator", "skeptic"):
                    step = next(
                        row for row in record["steps"] if row["id"] == checkpoint[f"{role}_step_id"]
                    )
                    self.assertEqual(step["iteration_dispatch"]["action_cycle"], step["cycle"])
            from sigma.research_admitted_evidence import FIELD, accepted_evidence

            for step in record["steps"]:
                evidence = accepted_evidence(step)
                assert evidence is not None
                self.assertNotIn("provider_input_audit", step)
                self.assertEqual(
                    evidence["wire_sha256"], step["inference_observation"]["request_sha256"]
                )
                self.assertEqual(evidence["semantic_sha256"], step["semantic_checkpoint"]["sha256"])
                observation = rs._supervisor_role_observation(step)
                self.assertEqual(observation["access_status"], "accepted_response_to_saved_request")
                self.assertEqual(observation["access"], evidence["access"])
            scheduler.validate_admitted_configuration(record, path)
            first = record["steps"][0]
            first.pop("inference_admission_version")
            first["provider_input_audit"] = {"status": "provider_response_received"}
            with self.assertRaisesRegex(ProjectError, "dispatch checkpoint cannot change"):
                rs._save(path, record)
            with self.assertRaisesRegex(ProjectError, "role marker or evidence changed"):
                scheduler.validate_admitted_configuration(record, path)
            record = rs._read(path, session_id)
            first = record["steps"][0]
            first[FIELD]["wire_sha256"] = "0" * 64
            self.assertIsNone(accepted_evidence(first))
            with self.assertRaisesRegex(ProjectError, "context evidence cannot change"):
                rs._save(path, record)
            record = rs._read(path, session_id)
            first = record["steps"][0]
            first["iteration_dispatch"]["question"] += " changed"
            with self.assertRaisesRegex(ProjectError, "dispatch checkpoint changed"):
                scheduler.validate_admitted_configuration(record, path)
            with self.assertRaisesRegex(ProjectError, "dispatch checkpoint cannot change"):
                rs._save(path, record)
            # Neither a stale caller nor a rewritten digest can mutate the
            # original durable intent through the domain persistence path.
            first["iteration_question_sha256"] = scheduler._iteration_question_digest(
                first["iteration_dispatch"]["question"]
            )
            with self.assertRaisesRegex(ProjectError, "dispatch checkpoint cannot change"):
                rs._save(path, record)
            record = rs._read(path, session_id)
        reviews = record["supervisor_reviews"]
        self.assertEqual([review["status"] for review in reviews], ["completed", "failed"])
        for review in reviews:
            self.assertEqual(review["attempt_status"], "settled")
            self.assertEqual(review["inference_observation"]["attempt_id"], review["id"])
            self.assertEqual(
                set(review["semantic_checkpoint"]["accepted_steps"]), {"investigator", "skeptic"}
            )
        self.assertNotIn("assessment", reviews[1])
        for authority in authorities:
            authority.before_dispatch.assert_awaited_once()
            authority.finish.assert_awaited_once()

    async def test_funded_queue_does_not_resolve_until_claim_and_finishes_on_stop(self):
        path, session_id = await self._start_fixture()
        lifecycle = Mock(spec=scheduler.FundedLifecycle)
        waiting = asyncio.Event()
        resolver = AsyncMock(side_effect=AssertionError("Provider resolved before funded claim"))

        def defer(candidate_path, record, project_limit):
            self.assertEqual(candidate_path, path)
            self.assertEqual(record["id"], session_id)
            self.assertEqual(record["status"], "queued")
            self.assertGreaterEqual(project_limit, 1)
            waiting.set()
            return False

        lifecycle.prepare_and_claim.side_effect = defer
        with patch.object(rs.cloud_research, "billing_enabled", return_value=True):
            with self.assertRaisesRegex(ProjectError, "trusted job lifecycle"):
                await scheduler.run_admitted_portfolio(path, session_id, resolver)
            worker = asyncio.create_task(
                scheduler.run_admitted_portfolio(path, session_id, resolver, lifecycle=lifecycle)
            )
            try:
                await asyncio.wait_for(waiting.wait(), timeout=10)
                self.assertEqual(rs._read(path, session_id)["steps"], [])
                resolver.assert_not_awaited()
                await rs.control_session(path, session_id, "stop")
                with self.assertRaises(asyncio.CancelledError):
                    await worker
            finally:
                if not worker.done():
                    worker.cancel()
                    await asyncio.gather(worker, return_exceptions=True)

        lifecycle.prepare_and_claim.assert_called_once()
        lifecycle.finish.assert_called_once()
        self.assertEqual(lifecycle.finish.call_args.args[1]["status"], "stopped")
        resolver.assert_not_awaited()

    async def test_shared_funded_deferrals_do_not_advance_project_revision(self):
        from sigma import cloud_auth, cloud_workspaces
        from sigma import project_collaboration as shared
        from sigma.projects import inspect_project

        path, session_id = await self._start_fixture()
        root = Path(path).parent
        principal = cloud_auth.Principal(
            subject="fixture-shared-owner", email="owner@example.org", role="member"
        )
        workspace = cloud_workspaces.Workspace(
            workspace_id="owner-workspace",
            subject_hash="owner-hash",
            path=root,
            email=principal.email,
            verified_subject=principal.subject,
        )
        lifecycle = Mock(spec=scheduler.FundedLifecycle)
        two_deferrals = asyncio.Event()
        resolved = asyncio.Event()
        hold = asyncio.Event()
        observed = []

        def revision():
            with shared._db() as db:
                return db.execute(
                    "SELECT revision FROM shared_projects WHERE path=?", (path,)
                ).fetchone()[0]

        def claim(candidate_path, record, project_limit):
            self.assertEqual(candidate_path, path)
            self.assertEqual(record["status"], "queued")
            self.assertGreaterEqual(project_limit, 1)
            transaction = shared._current_write_transaction()
            assert transaction is not None
            observed.append(
                transaction[1]
                .execute("SELECT revision FROM shared_projects WHERE path=?", (path,))
                .fetchone()[0]
            )
            if len(observed) == 2:
                two_deferrals.set()
            return len(observed) == 3

        async def resolve(_identity):
            resolved.set()
            await hold.wait()
            raise AssertionError("Stopped worker must not dispatch")

        lifecycle.prepare_and_claim.side_effect = claim
        with (
            patch.object(cloud_workspaces, "storage_root", return_value=root),
            patch.object(cloud_workspaces, "current", return_value=workspace),
            patch.object(cloud_auth, "current_principal", return_value=principal),
            patch.object(rs.cloud_research, "billing_enabled", return_value=True),
        ):
            shared.register_owner(inspect_project(path))
            with shared._db() as db:
                db.execute(
                    "INSERT INTO shared_collaborators(path,email) VALUES (?,?)",
                    (path, "collaborator@example.org"),
                )
            lease = shared.acquire_lease(path, "Research session")
            self.assertIsNotNone(lease)
            with shared.bind_lease(path, lease):
                initial = revision()
                worker = asyncio.create_task(
                    scheduler.run_admitted_portfolio(path, session_id, resolve, lifecycle=lifecycle)
                )
                try:
                    await asyncio.wait_for(two_deferrals.wait(), timeout=10)
                    self.assertEqual(revision(), initial)
                    self.assertEqual(observed, [initial, initial])
                    await asyncio.wait_for(resolved.wait(), timeout=10)
                    self.assertEqual(observed, [initial, initial, initial])
                    running_revision = revision()
                    self.assertGreater(running_revision, initial)
                    await rs.control_session(path, session_id, "stop")
                    with self.assertRaises(asyncio.CancelledError):
                        await worker
                    self.assertEqual(rs._read(path, session_id)["status"], "stopped")
                    self.assertGreater(revision(), running_revision)
                    lifecycle.finish.assert_called_once()
                finally:
                    if not worker.done():
                        worker.cancel()
                        await asyncio.gather(worker, return_exceptions=True)
            shared.release_lease(path, lease)

    async def test_saved_intent_denies_stop_at_durable_claim_boundary(self):
        path, session_id = await self._start_fixture()
        authority = AsyncMock()
        identities = []

        async def resolve(identity):
            identities.append(identity)
            binding = InferenceBinding(
                owner="fixture-owner",
                project=identity.project_id,
                operation_id=identity.session_id,
                attempt_id=identity.attempt_id,
                connection_id="fixture-connection",
                family="openai",
                kind="api_key",
                funding="api_key",
                inference_principal="fixture-account",
                billing_project=None,
                location=None,
                authorization_generation="fixture-generation",
                model="gpt-6.1-sol",
                effort="high",
            )
            authority.resolve.return_value = CredentialLease(
                binding, {"mode": "api_key", "status": "connected", "token": "fixture-secret"}
            )

            async def claim(wire, _lease, _claim_id):
                # Simulate B4's project fence after the scheduler precheck.
                from sigma.projects import project_write_lock

                with project_write_lock(path):
                    scheduler.require_saved_role_intent(identity, wire.binding)
                    saved = rs._read(path, session_id)
                    checkpoint = saved["steps"][-1]["semantic_checkpoint"]
                    original = checkpoint["sha256"]
                    checkpoint["sha256"] = "0" * 64
                    with self.assertRaisesRegex(ProjectError, "dispatch checkpoint cannot change"):
                        rs._save(path, saved)
                    # Simulate storage corruption outside the now-immutable save
                    # API; the claim fence must still reject the altered checkpoint.
                    if rs.project_path(path).suffix == ".json":
                        from sigma.project_bundle import transform_members

                        member = f"research-sessions/{session_id}.json"

                        def write_corrupt():
                            transform_members(
                                path, lambda _members: {member: json.dumps(saved).encode()}
                            )

                    else:
                        target = rs._directory(path) / f"{session_id}.json"

                        def write_corrupt():
                            target.write_text(json.dumps(saved), encoding="utf-8")

                    try:
                        write_corrupt()
                        with self.assertRaisesRegex(ProjectError, "before durable intent"):
                            scheduler.require_saved_role_intent(identity, wire.binding)
                    finally:
                        checkpoint["sha256"] = original
                        write_corrupt()
                    scheduler.require_saved_role_intent(identity, wire.binding)
                    saved["status"] = "stopped"
                    saved["stopped_at"] = rs._now()
                    rs._save(path, saved)
                from sigma.projects import project_read_lock

                with (
                    project_read_lock(path),
                    self.assertRaisesRegex(ProjectError, "before durable intent"),
                ):
                    scheduler.require_saved_role_intent(identity, wire.binding)
                raise ProjectError("Research attempt changed before durable intent.")

            authority.before_dispatch.side_effect = claim
            return ingress.ResearchRoleRoute(
                binding, authority, Limits(30, 500_000, 1_000_000, 4000)
            )

        async def fixture(prepared, **kwargs):
            async def handler(_request):
                raise AssertionError("Stopped attempt must never reach transport")

            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handler))

        with patch.object(ingress, "dispatch_openai", side_effect=fixture):
            await scheduler.run_admitted_portfolio(path, session_id, resolve)
        record = rs._read(path, session_id)
        self.assertEqual(record["status"], "stopped")
        self.assertEqual(len(identities), 1)
        self.assertEqual(record["artifacts"], [])
        authority.before_dispatch.assert_awaited_once()

    async def test_stop_cancels_claim_without_accepting_or_replaying(self):
        path, session_id = await self._start_fixture()
        authority = AsyncMock()
        sent = asyncio.Event()
        never = asyncio.Event()
        resolutions = []

        async def resolve(identity):
            resolutions.append(identity)
            binding = InferenceBinding(
                owner="fixture-owner",
                project=identity.project_id,
                operation_id=identity.session_id,
                attempt_id=identity.attempt_id,
                connection_id="fixture-connection",
                family="openai",
                kind="api_key",
                funding="api_key",
                inference_principal="fixture-account",
                billing_project=None,
                location=None,
                authorization_generation="fixture-generation",
                model="gpt-6.1-sol",
                effort="high",
            )
            authority.resolve.return_value = CredentialLease(
                binding,
                {"mode": "api_key", "status": "connected", "token": "fixture-stop-opaque-794"},
            )
            return ingress.ResearchRoleRoute(
                binding, authority, Limits(30, 500_000, 1_000_000, 4000)
            )

        async def fixture(prepared, **kwargs):
            async def handler(_request):
                sent.set()
                await never.wait()
                raise AssertionError("Cancelled transport must not complete")

            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handler))

        with (
            patch.object(ingress, "dispatch_openai", side_effect=fixture),
            patch.object(rs, "auth_context", side_effect=ProjectError("Old provider unavailable")),
        ):
            worker = asyncio.create_task(
                scheduler.run_admitted_portfolio(path, session_id, resolve)
            )
            try:
                await asyncio.wait_for(sent.wait(), timeout=10)
                with self.assertRaisesRegex(ProjectError, "already owns"):
                    await scheduler.run_admitted_portfolio(path, session_id, resolve)
                stopped = await rs.control_session(path, session_id, "stop")
                self.assertEqual(stopped["status"], "stopped")
                with self.assertRaises(asyncio.CancelledError):
                    await worker
                with self.assertRaisesRegex(
                    ProjectError, "earlier provider request has an unknown"
                ):
                    await scheduler.run_admitted_portfolio(path, session_id, resolve)
            finally:
                if not worker.done():
                    worker.cancel()
                    await asyncio.gather(worker, return_exceptions=True)

        record = rs._read(path, session_id)
        self.assertEqual(len(resolutions), 1)
        self.assertEqual(record["status"], "stopped")
        self.assertEqual(record["artifacts"], [])
        self.assertEqual(len(record["steps"]), 1)
        step = record["steps"][0]
        self.assertNotIn("output", step)
        self.assertEqual(step["status"], "interrupted")
        authority.before_dispatch.assert_awaited_once()
        authority.finish.assert_awaited_once()
        self.assertEqual(authority.finish.await_args.args[1].state, "unknown")
        self.assertEqual(
            step["inference_observation"]["claim_id"], authority.finish.await_args.args[2]
        )
        self.assertEqual(step["inference_observation"]["receipt_state"], "unknown")

    async def test_global_capacity_cancellation_never_resolves_or_dispatches_waiter(self):
        first_path, first_id = await self._start_fixture()
        second_path, second_id = await self._start_fixture()
        first_sent = asyncio.Event()
        first_release = asyncio.Event()
        second_waiting = asyncio.Event()
        authority = AsyncMock()
        second_resolve = AsyncMock(side_effect=AssertionError("Waiter resolved before capacity"))

        async def resolve(identity):
            binding = InferenceBinding(
                owner="fixture-owner",
                project=identity.project_id,
                operation_id=identity.session_id,
                attempt_id=identity.attempt_id,
                connection_id="fixture-connection",
                family="openai",
                kind="api_key",
                funding="api_key",
                inference_principal="fixture-account",
                billing_project=None,
                location=None,
                authorization_generation="fixture-generation",
                model="gpt-6.1-sol",
                effort="high",
            )
            authority.resolve.return_value = CredentialLease(
                binding,
                {"mode": "api_key", "status": "connected", "token": "fixture-gate-opaque-91d"},
            )
            return ingress.ResearchRoleRoute(
                binding, authority, Limits(30, 500_000, 1_000_000, 4000)
            )

        async def fixture(prepared, **kwargs):
            async def handler(_request):
                first_sent.set()
                await first_release.wait()
                return httpx.Response(
                    200,
                    json={
                        **provider_response(investigation(1)),
                        "status": "incomplete",
                        "model": prepared.admission.binding.model,
                        "incomplete_details": {"reason": "max_output_tokens"},
                    },
                )

            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handler))

        real_gate = rs._portfolio_global_gate

        @asynccontextmanager
        async def observed_gate(session_id):
            if session_id == second_id:
                second_waiting.set()
            async with real_gate(session_id):
                yield

        with (
            patch.dict("os.environ", {"SIGMA_RESEARCH_GLOBAL_INFLIGHT": "1"}),
            patch.object(rs, "_portfolio_global_gate", side_effect=observed_gate),
            patch.object(ingress, "dispatch_openai", side_effect=fixture),
            patch.object(rs, "auth_context", side_effect=ProjectError("Old provider unavailable")),
        ):
            first = asyncio.create_task(
                scheduler.run_admitted_portfolio(first_path, first_id, resolve)
            )
            second = None
            try:
                await asyncio.wait_for(first_sent.wait(), timeout=10)
                second = asyncio.create_task(
                    scheduler.run_admitted_portfolio(second_path, second_id, second_resolve)
                )
                await asyncio.wait_for(second_waiting.wait(), timeout=10)
                second_resolve.assert_not_awaited()
                self.assertEqual(rs._read(second_path, second_id)["steps"], [])
                await rs.control_session(second_path, second_id, "stop")
                with self.assertRaises(asyncio.CancelledError):
                    await second
                second_resolve.assert_not_awaited()
                self.assertEqual(rs._read(second_path, second_id)["steps"], [])
                first_release.set()
                await asyncio.wait_for(first, timeout=10)
            finally:
                for task in (first, second):
                    if task is not None and not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)

        authority.before_dispatch.assert_awaited_once()
        authority.finish.assert_awaited_once()
        record = rs._read(first_path, first_id)
        self.assertEqual(record["artifacts"], [])
        self.assertEqual(record["steps"][0]["status"], "incomplete")
        self.assertNotIn("output", record["steps"][0])


class GeminiResearchResumeTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        _schema(self.db)
        self.db.execute(
            "CREATE TABLE calls(call_id TEXT,workspace_id TEXT,session_id TEXT,"
            "status TEXT,token_reservation INTEGER)"
        )
        self.binding = InferenceBinding(
            owner="owner",
            project="project",
            operation_id="session",
            attempt_id="attempt",
            connection_id="connection",
            family="vertex",
            kind="gemini",
            funding="google_project",
            inference_principal="principal",
            billing_project="cloud-project",
            location="global",
            authorization_generation="credential",
            model="gemini-3.6-flash",
            effort="low",
        )
        self.db.execute(
            "INSERT INTO provider_attempts_v1 "
            "(attempt_id,workspace_id,job_id,operation_id,binding_digest,claim_id,"
            "family,kind,funding,model,effort,wire_sha,wire_bytes,input_bound,"
            "output_bound,held_units,token_hold,state) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "attempt",
                "workspace",
                "session",
                "session",
                _digest(self.binding),
                "claim",
                "vertex",
                "gemini",
                "google_project",
                self.binding.model,
                self.binding.effort,
                "wire",
                100,
                1000,
                100,
                100,
                1100,
                "unknown",
            ),
        )
        self.db.execute(
            "INSERT INTO provider_binding_evidence_v1 VALUES (?,?,?)",
            ("attempt", _binding_json(self.binding), "generation"),
        )
        self.db.execute(
            "INSERT INTO calls VALUES (?,?,?,?,?)",
            ("attempt", "workspace", "session", "unknown", 1100),
        )
        self.step = {
            "id": "attempt",
            "attempt_id": "attempt",
            "inference_admission_version": ingress.VERSION,
            "strategy_id": "strategy",
            "role": "investigator",
            "cycle": 1,
            "status": "interrupted",
            "failure_kind": "admitted_attempt_not_accepted",
            "inference_observation": {
                "attempt_id": "attempt",
                "provider": "vertex",
                "funding": "google_project",
                "connection_id": "connection",
                "claim_id": "claim",
                "request_sha256": "wire",
                "request_bytes": 100,
                "model": self.binding.model,
                "reasoning_effort": self.binding.effort,
                "receipt_state": "unknown",
            },
        }
        self.record = {
            "steps": [self.step],
            "strategy_runs": [
                {"strategy_id": "strategy", "cycle": 1, "pending_investigation": None}
            ],
            "calls_used": 1,
        }

    def receipt(self, status):
        receipt = AttemptReceipt("unknown", UNKNOWN_USAGE, status)
        self.db.execute(
            "INSERT INTO provider_receipt_evidence_v1 "
            "(attempt_id,digest,state,http_status,invalid) VALUES (?,?,?,?,?)",
            ("attempt", _receipt_digest(receipt), "unknown", status, 0),
        )

    def proof(self):
        return _retired_research_attempts(
            self.db, "workspace", "owner", "project", "session", self.record
        )[0]

    def test_confirmed_rejection_reopens_role_and_preserves_hold(self):
        self.receipt(404)
        confirmed = self.proof()
        self.assertEqual(confirmed, {"attempt"})
        self.assertFalse(scheduler._unresolved_roles(self.record, confirmed))
        scheduler._restore_retired_role_frontier(self.record, confirmed)
        self.assertEqual(self.record["strategy_runs"][0]["cycle"], 0)
        self.assertEqual(self.record["calls_used"], 1)
        self.assertEqual(self.record["steps"], [self.step])
        self.assertEqual(
            tuple(
                self.db.execute(
                    "SELECT state,token_hold,held_units FROM provider_attempts_v1"
                ).fetchone()
            ),
            ("unknown", 1100, 100),
        )

    def test_unknown_outcome_reopens_role_without_refunding_original(self):
        self.receipt(None)
        retired = self.proof()
        self.assertEqual(retired, {"attempt"})
        self.assertFalse(scheduler._unresolved_roles(self.record, retired))
        scheduler._restore_retired_role_frontier(self.record, retired)
        self.assertEqual(self.record["strategy_runs"][0]["cycle"], 0)
        self.assertEqual(self.record["calls_used"], 1)
        self.assertEqual(
            tuple(
                self.db.execute(
                    "SELECT state,token_hold,held_units,charged_units FROM provider_attempts_v1"
                ).fetchone()
            ),
            ("unknown", 1100, 100, None),
        )

    def test_orphan_without_receipt_can_resume(self):
        self.step.pop("inference_observation")
        self.assertEqual(self.proof(), {"attempt"})
        self.assertFalse(
            _has_unaccounted_research_calls(
                self.db,
                "workspace",
                "owner",
                "project",
                "session",
                "locator",
                self.record,
                self.proof(),
            )
        )
        self.db.execute(
            "INSERT INTO calls VALUES (?,?,?,?,?)",
            ("unmatched", "workspace", "session", "unknown", 1100),
        )
        self.assertTrue(
            _has_unaccounted_research_calls(
                self.db,
                "workspace",
                "owner",
                "project",
                "session",
                "locator",
                self.record,
                self.proof(),
            )
        )

    def test_conflicting_or_live_ledger_never_authorizes_resume(self):
        self.db.execute("UPDATE provider_attempts_v1 SET conflict=1")
        self.assertTrue(scheduler._unresolved_roles(self.record, self.proof()))
        self.db.execute("UPDATE provider_attempts_v1 SET conflict=0,state='intent'")
        self.db.execute("UPDATE calls SET status='reserved'")
        self.assertTrue(scheduler._unresolved_roles(self.record, self.proof()))

    def test_preclaim_checkpoint_can_resume_but_missing_observed_claim_cannot(self):
        self.db.execute("DELETE FROM provider_attempts_v1")
        self.db.execute("DELETE FROM calls")
        self.assertTrue(scheduler._unresolved_roles(self.record, self.proof()))
        self.step.pop("inference_observation")
        self.assertTrue(scheduler._unresolved_roles(self.record, self.proof()))
        self.db.execute("DELETE FROM provider_binding_evidence_v1")
        self.assertFalse(scheduler._unresolved_roles(self.record, self.proof()))

    def test_accepted_pair_is_never_rewound_by_older_abandoned_attempt(self):
        self.step.pop("inference_observation")
        accepted = {**self.step, "id": "fresh", "attempt_id": "fresh", "status": "completed"}
        self.record["steps"].append(accepted)
        self.record["strategy_runs"][0]["cycle"] = 2
        scheduler._restore_retired_role_frontier(self.record, self.proof())
        self.assertEqual(self.record["strategy_runs"][0]["cycle"], 2)
        self.assertEqual(self.record["steps"][1], accepted)

    def test_wrong_claim_never_authorizes_resume(self):
        self.receipt(404)
        self.step["inference_observation"]["claim_id"] = "other"
        self.assertTrue(scheduler._unresolved_roles(self.record, self.proof()))


if __name__ == "__main__":
    unittest.main()
