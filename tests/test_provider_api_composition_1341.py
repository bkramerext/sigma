"""C1 composition is inactive until a separately approved release.

No provider requests, deployment, or funded jobs in these tests.
"""

import asyncio
import os
import tempfile
import unittest
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import httpx
from fastapi import FastAPI, HTTPException, Request

from sigma import (
    api,
    cloud_auth,
    cloud_workspaces,
    login_sessions,
    project_collaboration,
    projects,
    proposals,
    research_role_ingress,
    research_role_scheduler,
)
from sigma.inference_adapter import Limits
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_registration import ExecutionBudget, ProviderRegistration


class ProviderCompositionTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_inactive_preserves_legacy_and_does_not_prepare_storage(self):
        application = FastAPI()

        @application.get("/legacy")
        async def legacy():
            return {"legacy": True}

        before = tuple(application.routes)
        self.assertNotIn(
            "/api/ai/providers", [getattr(route, "path", None) for route in api.app.routes]
        )
        with (
            patch.dict(os.environ, {"SIGMA_PROVIDER_REGISTRATION_ENABLED": "0"}),
            patch.object(api, "_prepare_provider_registration") as prepare,
        ):
            api._compose_provider_registration(application)
            self.assertEqual(tuple(application.routes), before)
            prepare.assert_not_called()
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=application), base_url="http://test"
            ) as client:
                self.assertEqual((await client.get("/legacy")).json(), {"legacy": True})
                self.assertEqual((await client.get("/api/ai/providers")).status_code, 404)
        request = Request({"type": "http", "app": application})
        self.assertIsNone(api._provider_execution_context(request))

    def test_environment_cannot_bypass_source_release_gate(self):
        application = FastAPI()
        before = tuple(application.routes)
        for requested in ("1", "true", "unexpected"):
            with (
                patch.dict(os.environ, {"SIGMA_PROVIDER_REGISTRATION_ENABLED": requested}),
                patch.object(api, "_prepare_provider_registration") as prepare,
                self.assertRaisesRegex(RuntimeError, "release has not been approved"),
            ):
                api._compose_provider_registration(application)
            prepare.assert_not_called()
            self.assertEqual(tuple(application.routes), before)
            self.assertIsNone(getattr(application.state, "provider_registration", None))

    def test_registration_storage_denies_symlink_and_insecure_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            cfg = cloud_auth.Config(True, None, None, None, None, root / "access.sqlite3", None)
            directory = root / "provider-registration"
            directory.mkdir(mode=0o700)
            database = directory / "provider-settings.sqlite3"
            target = root / "untouched"
            target.write_text("not a database")
            database.symlink_to(target)
            with (
                patch.object(cloud_auth, "config", return_value=cfg),
                patch.object(cloud_workspaces, "account_scoping_enabled", return_value=True),
            ):
                with self.assertRaises(OSError):
                    api._prepare_provider_registration()
                self.assertEqual(target.read_text(), "not a database")
                database.unlink()
                database.touch(mode=0o644)
                database.chmod(0o644)
                with self.assertRaisesRegex(RuntimeError, "database is not private"):
                    api._prepare_provider_registration()
                database.unlink()
                registration = api._prepare_provider_registration()
            self.assertIsInstance(registration, ProviderRegistration)
            self.assertEqual(database.stat().st_mode & 0o777, 0o600)

    async def test_isolated_composition_mount_requires_verified_execution_context(self):
        # Test-only source gate override on a fresh app, never the deployed app.
        with tempfile.TemporaryDirectory() as temporary:
            application = FastAPI()
            registration = ProviderRegistration(Path(temporary))
            cfg = cloud_auth.Config(True, None, None, None, None, None, None, True)
            execution_budget = AsyncMock()
            workspace_budget = AsyncMock()
            with (
                patch.dict(os.environ, {"SIGMA_PROVIDER_REGISTRATION_ENABLED": "1"}),
                patch.object(api, "_PROVIDER_RELEASE_READY", True),
                patch.object(api, "_prepare_provider_registration", return_value=registration),
                patch.object(cloud_auth, "config", return_value=cfg),
                patch.object(cloud_auth, "current_principal", return_value=None),
                patch.object(cloud_workspaces, "current", return_value=None),
                patch.object(cloud_auth, "verified_provider_session_generation", return_value=None),
                patch.object(cloud_auth, "resolve_session", return_value=None),
                patch.object(registration.store, "initialize") as initialize,
            ):
                api._compose_provider_registration(
                    application,
                    local_ready=True,
                    factory=ProviderRegistration,
                    execution_budget_policy=execution_budget,
                    workspace_budget_policy=workspace_budget,
                )
                self.assertIs(application.state.provider_registration, registration)
                self.assertIs(
                    application.state.registered_execution_budget_policy, execution_budget
                )
                self.assertIs(
                    application.state.registered_workspace_budget_policy, workspace_budget
                )
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=application), base_url="http://test"
                ) as client:
                    response = await client.get("/api/ai/providers")
                    self.assertEqual(response.status_code, 401)
                initialize.assert_not_called()
                execution_budget.assert_not_awaited()
                workspace_budget.assert_not_awaited()
            request = Request({"type": "http", "app": application})
            with self.assertRaises(HTTPException) as denied:
                api._provider_execution_context(request)
            self.assertEqual(denied.exception.status_code, 503)

            principal = cloud_auth.Principal("owner", "member@example.invalid", "member")
            browser = BrowserAuthority("owner", "generation", "synthetic-proof")
            workspace = cloud_workspaces.Workspace(
                "workspace", "hash", Path(temporary), verified_subject="other-owner"
            )
            with (
                patch.object(api, "_PROVIDER_RELEASE_READY", True),
                patch.object(cloud_auth, "config", return_value=cfg),
                patch.object(cloud_auth, "_raw_session", return_value="synthetic-proof"),
                patch.object(cloud_auth, "current_principal", return_value=principal),
                patch.object(BrowserAuthority, "verify", return_value=browser),
                patch.object(cloud_workspaces, "current", return_value=workspace),
                self.assertRaises(HTTPException) as mismatch,
            ):
                api._provider_execution_context(request)
            self.assertEqual(mismatch.exception.status_code, 401)

            del application.state.provider_registration
            with (
                patch.object(api, "_PROVIDER_RELEASE_READY", True),
                self.assertRaises(HTTPException) as missing,
            ):
                api._provider_execution_context(request)
            self.assertEqual(missing.exception.status_code, 503)

    async def test_registered_proposal_control_does_not_require_provider_selection(self):
        application = FastAPI()
        application.router.routes.extend(api.app.router.routes)
        payload = {
            "path": "project.sigma",
            "expected_project_id": "project",
            "expected_binding": "previous-connection",
            "request_id": "00000000-0000-0000-0000-000000000001",
        }
        with (
            patch.object(api, "_provider_execution_context", return_value=(object(), object())),
            patch.object(api, "require_cloud_inference_binding") as legacy,
            patch.object(proposals, "cancel_inference") as legacy_cancel,
            patch.object(
                proposals, "cancel_admitted_inference", return_value={"status": "cancelled"}
            ) as cancel,
            patch.object(
                proposals, "inference_status", return_value={"status": "uncertain"}
            ) as status,
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=application), base_url="http://test"
            ) as client:
                response = await client.post("/api/projects/proposals/cancel", json=payload)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {"status": "cancelled"})
                response = await client.get(
                    "/api/projects/strategy-inference/status", params=payload
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {"status": "uncertain"})
            args = (payload["path"], payload["expected_project_id"], payload["request_id"])
            cancel.assert_awaited_once_with(*args)
            status.assert_called_once_with(*args)
            legacy.assert_not_called()
            legacy_cancel.assert_not_called()

    async def test_proposal_control_rejects_invalid_registration_and_preserves_legacy(self):
        application = FastAPI()
        application.router.routes.extend(api.app.router.routes)
        payload = {
            "path": "project.sigma",
            "expected_project_id": "project",
            "expected_binding": "connection",
            "request_id": "00000000-0000-0000-0000-000000000001",
        }
        with (
            patch.object(api, "require_cloud_inference_binding") as legacy,
            patch.object(
                proposals, "cancel_inference", return_value={"status": "cancelled"}
            ) as legacy_cancel,
            patch.object(
                proposals, "cancel_admitted_inference", return_value={"status": "cancelled"}
            ) as cancel,
            patch.object(
                proposals, "inference_status", return_value={"status": "completed"}
            ) as status,
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=application), base_url="http://test"
            ) as client:
                with patch.object(
                    api, "_provider_execution_context", side_effect=HTTPException(401, "Denied")
                ):
                    response = await client.post("/api/projects/proposals/cancel", json=payload)
                    self.assertEqual(response.status_code, 401)
                    response = await client.get(
                        "/api/projects/strategy-inference/status", params=payload
                    )
                    self.assertEqual(response.status_code, 401)
                cancel.assert_not_called()
                status.assert_not_called()
                legacy.assert_not_called()
                with patch.object(api, "_provider_execution_context", return_value=None):
                    response = await client.post("/api/projects/proposals/cancel", json=payload)
                    self.assertEqual(response.status_code, 200)
                    response = await client.get(
                        "/api/projects/strategy-inference/status", params=payload
                    )
                    self.assertEqual(response.status_code, 200)
            cancel.assert_not_called()
            legacy_cancel.assert_awaited_once_with(
                payload["path"], payload["expected_project_id"], payload["request_id"]
            )
            self.assertEqual(legacy.await_count, 2)
            legacy.assert_awaited_with("connection", "project", "project.sigma")

    async def test_registered_cancel_cannot_reach_another_project_in_same_workspace(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.dict(
                os.environ,
                {
                    "SIGMA_CLOUD_AUTH_ENABLED": "1",
                    "SIGMA_CLOUD_AUTH_LOCAL": "1",
                    "SIGMA_CLOUD_AUTH_HOME": str(root / "auth"),
                    "SIGMA_CLOUD_PUBLIC_ORIGIN": "http://localhost:9999",
                    "SIGMA_CLOUD_ADMIN_CONTACT_EMAIL": "admin@example.invalid",
                    "SIGMA_MOCK_AUTH": "0",
                },
                clear=True,
            ):
                raw = uuid4().hex
                owner = "signed-in-owner"
                email = "member@example.invalid"
                cfg = cloud_auth.config()
                assert cfg.database is not None and not cfg.error
                with cloud_auth._db(cfg) as db:
                    db.execute(
                        "INSERT INTO grants(kind,value,role,active,updated_at) "
                        "VALUES ('email',?,'member',1,?)",
                        (email, cloud_auth._now()),
                    )
                    login_sessions.issue(db, raw, owner, email, cloud_auth._now(), persistent=True)
                principal = cloud_auth.resolve_session(raw)
                assert principal is not None
                with patch.object(cloud_workspaces, "storage_root", return_value=root):
                    workspace_token = cloud_workspaces.bind(principal)
                try:
                    with (
                        patch.object(cloud_auth, "current_principal", return_value=principal),
                        patch.object(cloud_workspaces, "storage_root", return_value=root),
                        patch.object(cloud_auth, "_raw_session", return_value=raw),
                        patch.object(api, "_PROVIDER_RELEASE_READY", True),
                    ):
                        workspace = cloud_workspaces.current()
                        assert workspace is not None
                        first = projects.initialize_project(
                            workspace.path / "first.sigma", "First", "Question"
                        )
                        second = projects.initialize_project(
                            workspace.path / "second.sigma", "Second", "Question"
                        )
                        project_collaboration.register_owner(first)
                        project_collaboration.register_owner(second)
                        application = FastAPI()
                        application.router.routes.extend(api.app.router.routes)
                        application.state.provider_registration = ProviderRegistration(root)
                        application.state.provider_registration_enabled = True

                        @application.middleware("http")
                        async def verified_request(request, call_next):
                            # Match the production auth middleware's verified
                            # request state; keep the real workspace dependency.
                            verified = cloud_auth.resolve_session(raw)
                            request.state.cloud_principal = verified
                            return await call_next(request)

                        request_id = str(uuid4())
                        entered = asyncio.Event()

                        @asynccontextmanager
                        async def blocked(*_args):
                            entered.set()
                            await asyncio.Event().wait()
                            yield AsyncMock()

                        task = asyncio.create_task(
                            proposals.run_admitted_strategy_inference(
                                first.path, first.project.id, request_id, blocked
                            )
                        )
                        try:
                            await asyncio.wait_for(entered.wait(), timeout=5)
                            async with httpx.AsyncClient(
                                transport=httpx.ASGITransport(app=application),
                                base_url="http://test",
                            ) as client:
                                payload = {
                                    "path": second.path,
                                    "expected_project_id": second.project.id,
                                    "expected_binding": "previous-connection",
                                    "request_id": request_id,
                                }
                                wrong = await client.post(
                                    "/api/projects/proposals/cancel", json=payload
                                )
                                self.assertEqual(wrong.status_code, 200, wrong.text)
                                self.assertEqual(wrong.json(), {"status": "not_found"})
                                self.assertFalse(task.done())
                                self.assertEqual(
                                    proposals.inference_status(
                                        first.path, first.project.id, request_id
                                    )["status"],
                                    "reserved",
                                )
                                # Even a real reservation in the other project
                                # must not adopt the active task's UUID.
                                action, _ = proposals.begin_admitted_inference(
                                    second.path, second.project.id, request_id
                                )
                                self.assertEqual(action, "run")
                                other = await client.post(
                                    "/api/projects/proposals/cancel", json=payload
                                )
                                self.assertEqual(other.status_code, 200, other.text)
                                self.assertEqual(other.json()["status"], "cancelled")
                                self.assertFalse(task.done())
                                self.assertEqual(
                                    proposals.inference_status(
                                        first.path, first.project.id, request_id
                                    )["status"],
                                    "reserved",
                                )
                                payload.update(
                                    path=first.path, expected_project_id=first.project.id
                                )
                                right = await client.post(
                                    "/api/projects/proposals/cancel", json=payload
                                )
                                self.assertEqual(right.status_code, 200, right.text)
                                self.assertEqual(right.json()["status"], "cancelled")
                                with self.assertRaises(asyncio.CancelledError):
                                    await task
                        finally:
                            if not task.done():
                                task.cancel()
                            await asyncio.gather(task, return_exceptions=True)
                finally:
                    cloud_workspaces.reset(workspace_token)

    async def test_registered_research_http_delegates_start_resume_and_free_control(self):
        application = FastAPI()
        application.router.routes.extend(api.app.router.routes)
        browser = BrowserAuthority("owner", "generation", "synthetic-proof")
        registration = Mock(spec=ProviderRegistration)
        budget = ExecutionBudget(3, 1000, Decimal(1), "metered", Limits(5, 1000, 1000, 100))
        selection = Mock(
            connection_id="connection",
            kind="chatgpt_sponsored",
            family="openai",
            model="model",
            effort="low",
        )
        registration.funding_for.return_value = "sponsored"
        policy = AsyncMock(return_value=budget)
        application.state.registered_execution_budget_policy = policy
        key = str(uuid4())
        payload = {
            "path": "project.sigma",
            "strategy_id": "strategy",
            "expected_project_id": "project",
            "expected_binding": "connection",
            "idempotency_key": key,
        }
        with (
            patch.object(api, "_provider_execution_context", return_value=(registration, browser)),
            patch.object(
                research_role_scheduler, "replay_admitted_terminal_start", return_value=None
            ),
            patch.object(api, "_registered_research_selection", return_value=selection),
            patch.object(project_collaboration, "note_artifact_author"),
            patch.object(project_collaboration, "require_execution_operator"),
            patch.object(
                api.research_sessions,
                "get_session",
                return_value={
                    "project_id": "project",
                    "inference_admission_version": research_role_ingress.VERSION,
                },
            ),
            patch.object(api.research_sessions, "start_session") as legacy_start,
            patch.object(api.research_sessions, "control_session") as legacy_control,
            patch.object(
                research_role_scheduler, "start_admitted_session", return_value={"id": "session"}
            ) as start,
            patch.object(
                research_role_scheduler, "control_admitted_session", return_value={"id": "session"}
            ) as control,
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=application), base_url="http://test"
            ) as client:
                start_url = "/api/projects/research-sessions/start"
                control_url = "/api/projects/research-sessions/session/control"
                response = await client.post(start_url, json=payload)
                self.assertEqual(response.status_code, 200, response.text)
                policy.assert_awaited_once_with(browser, "project", "project.sigma", "start", key)
                start.assert_awaited_once_with(
                    "project.sigma",
                    "strategy",
                    key,
                    "project",
                    "connection",
                    selection=research_role_scheduler.AdmittedSelection(
                        selection.connection_id, selection.model, selection.effort
                    ),
                    resolver=registration.research_resolver.return_value,
                    lifecycle=registration.research_jobs.return_value,
                    expected_limits=None,
                    strategy_ids=None,
                    continue_using_saved_type_settings=False,
                    browser_presence_required=False,
                    session_settings=None,
                    continuation_source_session_id=None,
                )
                for action in ("stop", "pause"):
                    response = await client.post(
                        control_url, json={"path": "project.sigma", "action": action}
                    )
                    self.assertEqual(response.status_code, 200, response.text)
                    control.assert_awaited_with(
                        "project.sigma",
                        "session",
                        action,
                        resolver=None,
                        lifecycle=None,
                        additional_calls=0,
                        browser_presence_required=False,
                        acknowledge_only=False,
                    )
                self.assertEqual(policy.await_count, 1)
                response = await client.post(
                    control_url, json={"path": "project.sigma", "action": "resume"}
                )
                self.assertEqual(response.status_code, 200, response.text)
                policy.assert_awaited_with(browser, "project", "project.sigma", "resume", "session")
                control.assert_awaited_with(
                    "project.sigma",
                    "session",
                    "resume",
                    resolver=registration.research_resolver.return_value,
                    lifecycle=registration.research_jobs.return_value,
                    additional_calls=0,
                    browser_presence_required=False,
                    acknowledge_only=False,
                )
                del application.state.registered_execution_budget_policy
                response = await client.post(start_url, json=payload)
                self.assertEqual(response.status_code, 503)
                response = await client.post(
                    control_url, json={"path": "project.sigma", "action": "resume"}
                )
                self.assertEqual(response.status_code, 503)
            self.assertEqual(start.await_count, 1)
            self.assertEqual(control.await_count, 3)
            self.assertEqual(policy.await_count, 2)
            legacy_start.assert_not_called()
            legacy_control.assert_not_called()

    async def test_selection_changed_during_funding_denies_before_research_mutation(self):
        application = FastAPI()
        application.exception_handlers.update(api.app.exception_handlers)
        application.router.routes.extend(api.app.router.routes)
        browser = BrowserAuthority("owner", "generation", "synthetic-proof")
        registration = Mock(spec=ProviderRegistration)
        sponsored = Mock(
            connection_id="connection",
            kind="chatgpt_sponsored",
            family="openai",
            model="model",
            effort="low",
        )
        changed = Mock(
            connection_id="vertex",
            kind="gemini",
            family="vertex",
            model="gemini-model",
            effort="high",
        )
        budget = ExecutionBudget(3, 1000, Decimal(1), "metered", Limits(5, 1000, 1000, 100))
        key = str(uuid4())
        application.state.registered_execution_budget_policy = AsyncMock(return_value=budget)
        payload = {
            "path": "project.sigma",
            "strategy_id": "strategy",
            "expected_project_id": "project",
            "expected_binding": "connection",
            "idempotency_key": key,
        }
        with (
            patch.object(api, "_provider_execution_context", return_value=(registration, browser)),
            patch.object(
                research_role_scheduler, "replay_admitted_terminal_start", return_value=None
            ),
            patch.object(
                api,
                "_registered_research_selection",
                side_effect=[sponsored, changed, sponsored, changed],
            ),
            patch.object(project_collaboration, "require_execution_operator"),
            patch.object(
                api.research_sessions,
                "get_session",
                return_value={
                    "project_id": "project",
                    "inference_admission_version": research_role_ingress.VERSION,
                },
            ),
            patch.object(research_role_scheduler, "start_admitted_session") as start,
            patch.object(research_role_scheduler, "control_admitted_session") as control,
            patch.object(api.project_diagnostics, "append") as diagnostic,
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=application), base_url="http://test"
            ) as client:
                denied = await client.post("/api/projects/research-sessions/start", json=payload)
                self.assertEqual(denied.status_code, 409, denied.text)
                denied = await client.post(
                    "/api/projects/research-sessions/session/control",
                    json={"path": "project.sigma", "action": "resume"},
                )
                self.assertEqual(denied.status_code, 400, denied.text)
            start.assert_not_called()
            control.assert_not_called()
            diagnostic.assert_not_called()
            registration.research_jobs.assert_not_called()
            registration.research_resolver.assert_not_called()

    async def test_registered_strategy_http_replay_and_lazy_funding(self):
        application = FastAPI()
        application.router.routes.extend(api.app.router.routes)
        browser = BrowserAuthority("owner", "generation", "synthetic-proof")
        registration = Mock(spec=ProviderRegistration)
        budget = ExecutionBudget(3, 1000, Decimal(1), "metered", Limits(5, 1000, 1000, 100))
        selection = Mock(
            connection_id="connection",
            kind="chatgpt_sponsored",
            family="openai",
            model="model",
            effort="low",
            transport_mode="api_key",
        )
        registration.funding_for.return_value = "sponsored"
        policy = AsyncMock(return_value=budget)
        key = str(uuid4())
        payload = {
            "path": "project.sigma",
            "expected_project_id": "project",
            "expected_binding": "connection",
            "expected_mode": "api_key",
            "request_id": key,
        }
        route = object()

        @asynccontextmanager
        async def funded(path, project_id, operation, owner):
            self.assertEqual(
                (path, project_id, operation, owner), ("project.sigma", "project", key, "owner")
            )
            yield route

        registration.proposal_lifecycle.return_value = funded

        async def run(path, project_id, request_id, lifecycle):
            async with lifecycle(path, project_id, request_id, "owner") as admitted:
                self.assertIs(admitted, route)

        with (
            patch.object(api, "_provider_execution_context", return_value=(registration, browser)),
            patch.object(api, "_registered_research_selection", return_value=selection) as select,
            patch.object(api, "require_cloud_inference_binding") as legacy_binding,
            patch.object(api, "auth_context") as legacy_auth,
            patch.object(api, "generate_proposal") as legacy_generate,
            patch.object(proposals, "run_admitted_strategy_inference", return_value={}) as admitted,
            patch.object(proposals, "inference_status", return_value={"status": "completed"}),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=application), base_url="http://test"
            ) as client:
                url = "/api/projects/strategy-inference"
                response = await client.post(url, json=payload)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["inference_status"], "completed")
                select.assert_not_called()
                registration.proposal_lifecycle.assert_not_called()
                admitted.side_effect = run
                application.state.registered_execution_budget_policy = policy
                response = await client.post(url, json=payload)
                self.assertEqual(response.status_code, 200, response.text)
                policy.assert_awaited_once_with(
                    browser, "project", "project.sigma", "proposal", key
                )
                registration.proposal_lifecycle.assert_called_once_with(browser, budget)
                del application.state.registered_execution_budget_policy
                response = await client.post(url, json=payload)
                self.assertEqual(response.status_code, 503)
            legacy_binding.assert_not_called()
            legacy_auth.assert_not_called()
            legacy_generate.assert_not_called()


if __name__ == "__main__":
    import test_provider_proposal_http_1341
    import test_registered_modern_paired_http_1341

    suite = unittest.defaultTestLoader.loadTestsFromModule(test_provider_proposal_http_1341)
    suite.addTests(
        unittest.defaultTestLoader.loadTestsFromModule(test_registered_modern_paired_http_1341)
    )
    suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(ProviderCompositionTests))
    unittest.main(defaultTest="suite")
