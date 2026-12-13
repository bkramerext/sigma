"""Local composition prerequisites, exercised without provider I/O."""

import asyncio
import logging
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import nullcontext
from functools import partial
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from fastapi import Depends, FastAPI, Request

from sigma import (
    api,
    cloud_auth,
    cloud_workspaces,
    local_model_selection,
    login_sessions,
    project_collaboration,
    research_sessions,
)
from sigma.provider_registration import ProviderRegistration
from sigma.server import _BuildAccessFormatter
from sigma.setup_configuration import local_gemini_prerequisites


class LocalProviderCompositionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        environment = patch.dict(
            os.environ,
            {
                "SIGMA_CLOUD_AUTH_ENABLED": "1",
                "SIGMA_CLOUD_AUTH_LOCAL": "1",
                "SIGMA_CLOUD_AUTH_HOME": str(self.root / "auth"),
                "SIGMA_CLOUD_PUBLIC_ORIGIN": "http://127.0.0.1:5173",
                "SIGMA_CLOUD_ADMIN_CONTACT_EMAIL": "admin@example.invalid",
                "SIGMA_MOCK_AUTH": "0",
            },
            clear=True,
        )
        environment.start()
        self.addCleanup(environment.stop)

    def test_default_composition_preserves_unconfigured_local_application(self):
        application = FastAPI()
        api._compose_provider_registration(application)
        api._compose_local_provider_registration(application)
        self.assertFalse(getattr(application.state, "provider_registration_enabled", False))
        self.assertIsNone(getattr(application.state, "provider_registration", None))
        self.assertFalse(
            any(getattr(route, "path", None) == "/api/ai/providers" for route in application.routes)
        )
        self.assertFalse((self.root / "auth" / "provider-registration").exists())

    def test_explicit_invalid_activation_does_not_mount(self):
        application = FastAPI()
        with (
            patch.dict(os.environ, {"SIGMA_PROVIDER_REGISTRATION_ENABLED": "invalid"}),
            self.assertRaises(RuntimeError),
        ):
            api._compose_provider_registration(application)
        self.assertFalse(getattr(application.state, "provider_registration_enabled", False))
        self.assertFalse(
            any(getattr(route, "path", None) == "/api/ai/providers" for route in application.routes)
        )

    def test_local_mount_requires_all_trusted_prerequisites(self):
        application = FastAPI()
        budget = AsyncMock()
        with (
            patch.dict(os.environ, {"SIGMA_PROVIDER_REGISTRATION_ENABLED": "1"}),
            patch.object(api, "_PROVIDER_RELEASE_READY", True),
        ):
            with self.assertRaisesRegex(RuntimeError, "setup is not ready"):
                api._compose_provider_registration(application)
            with self.assertRaisesRegex(RuntimeError, "funding composition is unavailable"):
                api._compose_provider_registration(
                    application,
                    local_ready=True,
                    factory=ProviderRegistration,
                    execution_budget_policy=budget,
                )
            with (
                patch.dict(
                    os.environ,
                    {
                        "SIGMA_CLOUD_AUTH_LOCAL": "0",
                        "SIGMA_CLOUD_PUBLIC_ORIGIN": "https://sigma.example.invalid",
                    },
                ),
                self.assertRaisesRegex(RuntimeError, "setup is not ready"),
            ):
                api._compose_provider_registration(
                    application,
                    local_ready=True,
                    factory=ProviderRegistration,
                    execution_budget_policy=budget,
                    workspace_budget_policy=budget,
                )
        self.assertFalse(getattr(application.state, "provider_registration_enabled", False))
        self.assertFalse((self.root / "auth" / "provider-registration").exists())
        budget.assert_not_awaited()

    async def test_local_sponsor_status_uses_designated_transport_before_selection(self):
        application = FastAPI()
        application.add_api_route("/api/cloud-research/connection", api.cloud_sponsored_connection)
        principal = cloud_auth.Principal(
            subject="local-sponsor-test", email="admin@example.invalid", role="admin"
        )

        @application.middleware("http")
        async def verified_request(request, call_next):
            request.state.cloud_principal = principal
            return await call_next(request)

        # Actual endpoint, synthetic transport only; the current payer is Personal.
        context = {"mode": "chatgpt", "status": "connected", "identity": "cloud_sponsor:test"}
        with (
            patch.object(cloud_workspaces, "enabled", return_value=False),
            patch.object(
                cloud_auth, "local_sponsored_principal", return_value=principal
            ) as eligible,
            patch.object(cloud_auth, "account_role", return_value="admin"),
            patch.object(cloud_auth, "model_access_for_subject", return_value="personal"),
            patch.object(
                api, "sponsored_auth_context", new=AsyncMock(return_value=context)
            ) as auth,
            patch.object(
                api, "connection", new=AsyncMock(return_value={"status": "connected"})
            ) as check,
            patch.dict(os.environ, {"SIGMA_CLOUD_INFERENCE_PROVIDER": "chatgpt"}),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=application),
                base_url="http://127.0.0.1:5173",
            ) as client:
                result = await client.get("/api/cloud-research/connection")
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(result.json()["provider"], "chatgpt")
                self.assertEqual(result.json()["status"], "connected")
                eligible.assert_called_once_with(require_selected=False)
                auth.assert_awaited_once_with(
                    cloud_workspaces.workspace_for_subject(principal.subject).subject_hash
                )
                check.assert_awaited_once_with(refresh=True, context=context)
                eligible.return_value = None
                denied = await client.get("/api/cloud-research/connection")
                self.assertEqual(denied.status_code, 403)
                self.assertEqual(auth.await_count, 1)

    async def test_legacy_master_persists_and_blocks_new_admission(self):
        origin = "http://127.0.0.1:5173"
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(local_model_selection, "_path", return_value=self.root / "selection.json"),
            patch.object(
                api, "connection", new=AsyncMock(return_value={"status": "connected"})
            ) as verify,
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=api.app),
                base_url=origin,
                headers={"Origin": origin},
            ) as client:
                endpoint = "/api/ai/local-selection"
                initial = (await client.get(endpoint)).json()
                self.assertTrue(initial["enabled"])
                disabled = await client.post(
                    endpoint, json={"enabled": False, "expected_revision": initial["revision"]}
                )
                self.assertEqual(disabled.status_code, 200, disabled.text)
                saved = disabled.json()
                self.assertFalse(saved["enabled"])
                self.assertEqual((await client.get(endpoint)).json(), saved)
                verify.assert_not_awaited()
                for route in (
                    "/api/chat/turn",
                    "/api/chat/supervisor",
                    "/api/projects/research-sessions/start",
                    "/api/projects/papers",
                    "/api/projects/research-qa",
                    "/api/projects/proposals/agentic",
                    "/api/projects/text/convert",
                    "/api/explorelean/analyze",
                ):
                    blocked = await client.post(route, json={})
                    self.assertEqual(blocked.status_code, 409, blocked.text)
                with patch.object(api.chat, "configuration", new=AsyncMock()) as configuration:
                    blocked = await client.post(
                        "/api/chat/turn",
                        json={
                            "conversation_id": str(uuid4()),
                            "speaker": "ai_1",
                            "messages": [{"speaker": "human", "text": "test"}],
                            "model": "test-model",
                            "reasoning_effort": "high",
                        },
                    )
                    self.assertEqual(blocked.status_code, 409, blocked.text)
                    configuration.assert_not_awaited()
                stale = await client.post(
                    endpoint, json={"enabled": False, "expected_revision": initial["revision"]}
                )
                self.assertEqual(stale.status_code, 409)
                verify.return_value = {"status": "disconnected"}
                failed = await client.post(
                    endpoint, json={"enabled": True, "expected_revision": saved["revision"]}
                )
                self.assertEqual(failed.status_code, 409)
                self.assertFalse((await client.get(endpoint)).json()["enabled"])
                verify.return_value = {"status": "connected"}
                enabled = await client.post(
                    endpoint, json={"enabled": True, "expected_revision": saved["revision"]}
                )
                self.assertEqual(enabled.status_code, 200, enabled.text)
                self.assertTrue(enabled.json()["enabled"])

    async def test_legacy_selection_identity_and_recovery_interleaving(self):
        first = cloud_auth.Principal("first-subject", "first@example.invalid", "admin")
        second = cloud_auth.Principal("second-subject", "second@example.invalid", "member")
        with patch.dict(os.environ, {"SIGMA_PROJECTS_ROOT": str(self.root)}):
            token = cloud_auth._CURRENT_PRINCIPAL.set(first)
            try:
                initial = local_model_selection.current()
                self.assertTrue(initial["enabled"])
                lock = asyncio.Lock()
                await lock.acquire()
                reached = asyncio.Event()
                queued = {"id": "queued-test", "status": "queued"}
                with (
                    patch.object(
                        research_sessions.cloud_research, "billing_enabled", return_value=True
                    ),
                    patch.object(
                        research_sessions.cloud_research,
                        "reconcile_orphaned_jobs",
                        side_effect=reached.set,
                    ),
                    patch.object(research_sessions, "_all", return_value=[queued]),
                    patch.object(research_sessions, "_manager_lock", lock),
                    patch.object(
                        research_sessions, "_project_manager_lock", return_value=nullcontext()
                    ),
                    patch.object(research_sessions, "_read", return_value=queued),
                    patch.object(research_sessions, "_recover", return_value=queued),
                    patch.object(project_collaboration, "require_execution_operator"),
                    patch.object(research_sessions, "_worker", new=AsyncMock()) as worker,
                ):
                    task = asyncio.create_task(research_sessions.ensure_queued_workers("project"))
                    await asyncio.wait_for(reached.wait(), timeout=2)
                    disabled = local_model_selection.update(False, initial["revision"])
                    self.assertIsNotNone(disabled)
                    lock.release()
                    await task
                    worker.assert_not_called()
                other_token = cloud_auth._CURRENT_PRINCIPAL.set(second)
                try:
                    self.assertTrue(local_model_selection.current()["enabled"])
                finally:
                    cloud_auth._CURRENT_PRINCIPAL.reset(other_token)
                self.assertFalse(local_model_selection.current()["enabled"])
            finally:
                cloud_auth._CURRENT_PRINCIPAL.reset(token)

    async def test_registered_history_ignores_legacy_selection(self):
        application = FastAPI()
        application.state.provider_registration_enabled = True
        request = Request({"type": "http", "app": application, "path": "/", "headers": []})
        with (
            patch.object(api, "_provider_execution_context", return_value=None),
            patch.object(local_model_selection, "permits_admission") as legacy,
            patch.object(research_sessions, "ensure_queued_workers", new=AsyncMock()) as recover,
        ):
            await api._recover_registered_research_view(request, "project")
            legacy.assert_not_called()
            recover.assert_not_awaited()

    async def test_default_local_connector_capability_without_credentials(self):
        with patch.dict(os.environ, {}, clear=True):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=api.app),
                base_url="http://127.0.0.1:5173",
            ) as client:
                result = await client.get("/api/cloud-auth/status")
                self.assertEqual(result.status_code, 200, result.text)
                status = result.json()
                self.assertTrue(status["provider_connector_available"])
                self.assertFalse(status["provider_registration_ready"])
                self.assertNotIn("provider_ui_version", status)
                self.assertIn(
                    "GOOGLE_GEMINI_OAUTH_CLIENT_ID", status["provider_connector_setup_missing"]
                )
                self.assertEqual(
                    status["provider_connector_setup_missing"],
                    list(dict.fromkeys(issue.variable for issue in local_gemini_prerequisites())),
                )
                self.assertFalse(status["authenticated"])
                self.assertEqual((await client.get("/api/ai/providers")).status_code, 404)

    async def test_actual_application_signed_out_status_does_not_grant_execution(self):
        origin = "http://127.0.0.1:5173"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api.app),
            base_url=origin,
            headers={"Origin": origin},
        ) as client:
            status = await client.get("/api/cloud-auth/status")
            self.assertEqual(status.status_code, 200, status.text)
            self.assertFalse(status.json()["authenticated"])
            self.assertTrue(status.json()["provider_connector_available"])
            self.assertFalse(status.json()["provider_registration_ready"])
            self.assertNotIn("provider_ui_version", status.json())
            inventory = await client.get("/api/ai/providers")
            self.assertEqual(inventory.status_code, 401)
            turn = await client.post("/api/chat/turn", json={})
            self.assertEqual(turn.status_code, 401)

    async def test_bounded_composition_uses_verified_local_account_and_workspace(self):
        # Test-only release override: exercise the real mounting and verified
        # middleware with issued database sessions, never provider transport.
        application = FastAPI(dependencies=[Depends(api.cloud_workspace_scope)])
        application.middleware("http")(cloud_auth.middleware)
        budget = AsyncMock()
        origin = "http://127.0.0.1:5173"
        cfg = cloud_auth.config()
        subject = "composition-fixture-subject"
        email = "member@example.invalid"
        raw = uuid4().hex
        with cloud_auth._db(cfg) as db:
            db.execute(
                "INSERT INTO grants(kind,value,role,active,updated_at) "
                "VALUES ('email',?,'member',1,?)",
                (email, cloud_auth._now()),
            )
            login_sessions.issue(db, raw, subject, email, cloud_auth._now(), persistent=True)

        @application.get("/api/fixture/authority")
        def authority(request: Request):
            context = api._provider_execution_context(request)
            assert context is not None
            registration, browser = context
            workspace = cloud_workspaces.current()
            assert workspace is not None
            return {
                "owner": browser.owner,
                "workspace": workspace.verified_subject,
                "bounded": registration._bounded_vertex_admission,
            }

        with (
            patch.dict(os.environ, {"SIGMA_PROVIDER_REGISTRATION_ENABLED": "1"}),
            patch.object(api, "_PROVIDER_RELEASE_READY", True),
        ):
            api._compose_provider_registration(
                application,
                local_ready=True,
                factory=partial(ProviderRegistration, bounded_vertex_admission=True),
                execution_budget_policy=budget,
                workspace_budget_policy=budget,
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=application),
                base_url=origin,
                headers={"Origin": origin},
            ) as client:
                denied = await client.get("/api/fixture/authority")
                self.assertEqual(denied.status_code, 401)
                client.cookies.set(cloud_auth._session_cookie_name(cfg, None), raw)
                allowed = await client.get("/api/fixture/authority")
                self.assertEqual(allowed.status_code, 200, allowed.text)
                self.assertEqual(
                    allowed.json(),
                    {"owner": subject, "workspace": subject, "bounded": True},
                )
                client.cookies.clear()
                denied = await client.get("/api/fixture/authority")
                self.assertEqual(denied.status_code, 401)
        budget.assert_not_awaited()

    def test_real_private_store_initializes_and_reopens(self):
        cfg = cloud_auth.config()
        self.assertIsNone(cfg.error)
        self.assertIsNotNone(cfg.database)
        first = api._prepare_provider_registration()
        self.assertIsInstance(first, ProviderRegistration)
        directory = self.root / "auth" / "provider-registration"
        database = directory / "provider-settings.sqlite3"
        for path in (directory, database):
            self.assertEqual(path.stat().st_uid, os.getuid())
            self.assertEqual(stat.S_IMODE(path.stat().st_mode) & 0o077, 0)
        saved = first.store.initialize("composition-fixture-owner")
        second = api._prepare_provider_registration()
        self.assertEqual(second.store.initialize("composition-fixture-owner"), saved)

    def test_prepare_refuses_symlinked_settings_store(self):
        api._prepare_provider_registration()
        database = self.root / "auth" / "provider-registration" / "provider-settings.sqlite3"
        outside = self.root / "outside.sqlite3"
        outside.write_bytes(b"sentinel")
        database.unlink()
        database.symlink_to(outside)
        with self.assertRaises((OSError, RuntimeError)):
            api._prepare_provider_registration()
        self.assertEqual(outside.read_bytes(), b"sentinel")

    def test_prepare_requires_verified_account_scoping(self):
        with (
            patch.dict(os.environ, {"SIGMA_CLOUD_AUTH_ENABLED": "0"}),
            self.assertRaises(RuntimeError),
        ):
            api._prepare_provider_registration()


class CallbackAccessLogTests(unittest.TestCase):
    def test_callback_query_redacted_even_before_handler(self):
        formatter = _BuildAccessFormatter(logging.Formatter("%(message)s"), "abcdef0")
        for path in (
            "/api/ai/auth/callback/gemini",
            "/api/ai/auth/callback/gemini/",
            "/api/cloud-auth/callback",
            "/api/cloud-auth/callback/",
        ):
            for status in (200, 307, 400, 401, 403, 503):
                target = path + "?code=code-sentinel&state=state-sentinel&error=error-sentinel"
                record = logging.LogRecord(
                    "uvicorn.access",
                    logging.INFO,
                    __file__,
                    1,
                    '%s - "%s %s HTTP/%s" %d',
                    ("127.0.0.1:1234", "GET", target, "1.1", status),
                    None,
                )
                output = formatter.format(record)
                self.assertIn(path, output)
                self.assertIn("abcdef0", output)
                self.assertNotIn("sentinel", output)
                self.assertIn(str(status), output)


class CallbackLauncherTests(unittest.TestCase):
    def test_actual_uvicorn_factory_redacts_callback_access_targets(self):
        # Unix sockets work in CI's network-isolated namespace. The backend
        # is the normal launcher factory, not a fake callback or ASGI app.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            socket = root / "server.sock"
            logfile = root / "server.log"
            env = {
                **os.environ,
                "SIGMA_CLOUD_AUTH_ENABLED": "1",
                "SIGMA_CLOUD_AUTH_LOCAL": "1",
                "SIGMA_CLOUD_AUTH_HOME": str(root / "auth"),
                "SIGMA_CLOUD_PUBLIC_ORIGIN": "http://127.0.0.1:5173",
                "SIGMA_CLOUD_ADMIN_CONTACT_EMAIL": "admin@example.invalid",
                "SIGMA_PROVIDER_REGISTRATION_ENABLED": "0",
                "SIGMA_LOCAL_AUTO_ADMIN": "0",
                "SIGMA_MOCK_AUTH": "0",
            }
            with logfile.open("wb") as output:
                process = subprocess.Popen(
                    [
                        sys.executable,
                        "-m",
                        "uvicorn",
                        "sigma.server:create_app",
                        "--factory",
                        "--uds",
                        str(socket),
                        "--lifespan",
                        "off",
                    ],
                    env=env,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                )
                try:
                    deadline = time.monotonic() + 20
                    while not socket.exists() and process.poll() is None:
                        if time.monotonic() >= deadline:
                            break
                        time.sleep(0.05)
                    self.assertTrue(socket.exists(), "Local backend did not start.")
                    with httpx.Client(
                        transport=httpx.HTTPTransport(uds=str(socket)),
                        base_url="http://127.0.0.1:5173",
                        timeout=5,
                    ) as client:
                        for path in (
                            "/api/ai/auth/callback/gemini",
                            "/api/ai/auth/callback/gemini/",
                            "/api/cloud-auth/callback",
                            "/api/cloud-auth/callback/",
                        ):
                            response = client.get(
                                path,
                                params={
                                    "code": "code-sentinel",
                                    "state": "state-sentinel",
                                    "error": "error-sentinel",
                                },
                            )
                            self.assertIn(response.status_code, (200, 307, 400, 401, 403, 503))
                finally:
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)
            logs = logfile.read_text()
            self.assertIn("GET /api/ai/auth/callback/gemini", logs)
            self.assertIn("GET /api/cloud-auth/callback", logs)
            self.assertNotIn("code-sentinel", logs)
            self.assertNotIn("state-sentinel", logs)
            self.assertNotIn("error-sentinel", logs)


if __name__ == "__main__":
    unittest.main()
