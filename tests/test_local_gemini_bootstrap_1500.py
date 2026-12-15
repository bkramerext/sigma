"""Actual local bootstrap and funded Gemini HTTP acceptance; no upstream calls."""

import hashlib
import json
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import httpx2
import test_gemini_connection as google_fixture
from fastapi import FastAPI

from sigma import api, chat, cloud_auth, cloud_research, cloud_workspaces, login_sessions
from sigma import gemini_connection as gemini
from sigma.inference_vertex import dispatch_vertex
from sigma.local_config import load_local_config
from sigma.local_gemini_config import persist_credentials, provision_key
from sigma.projects import ProjectError
from sigma.provider_admission import ProviderLimitError
from sigma.provider_inventory import _VERTEX_LIST, _VERTEX_RESOURCE
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_release_policy import OrdinaryExecutionBudgetPolicy


class LocalGeminiBootstrapTests(unittest.IsolatedAsyncioTestCase):
    def test_only_typed_confirmed_limit_is_projected(self):
        plain = ProjectError("Gemini rate limit exceeded")
        self.assertEqual(api._provider_limit_projection(plain), {})
        typed = ProviderLimitError("gemini", "user_token_cap", "Shared token cap")
        wrapped = ProjectError("Funding unavailable")
        wrapped.__cause__ = typed
        self.assertEqual(
            api._provider_limit_projection(wrapped), {"provider_limit": typed.availability()}
        )
        self.assertEqual(api._provider_limit_projection(typed)["provider_limit"]["scope"], "shared")

    async def test_actual_bootstrap_commit_browse_and_funded_native_turn(self):
        fixture = google_fixture.GeminiConnectionTests()
        await fixture.asyncSetUp()
        self.addCleanup(fixture.tmp.cleanup)
        self.addAsyncCleanup(fixture.client.aclose)
        root = Path(fixture.tmp.name)
        origin = "http://127.0.0.1:5173"
        fixture.config = gemini.OAuthConfig(
            "222-gemini.apps.googleusercontent.com",
            "fixture-secret",
            origin + "/api/ai/auth/callback/gemini",
        )
        owner = "local-bootstrap-owner"
        email = "primary@example.invalid"
        raw = uuid4().hex
        environment = {
            "SIGMA_CLOUD_AUTH_ENABLED": "1",
            "SIGMA_CLOUD_AUTH_LOCAL": "1",
            "SIGMA_CLOUD_AUTH_HOME": str(root / "auth"),
            "SIGMA_CLOUD_PUBLIC_ORIGIN": origin,
            "SIGMA_LOCAL_AUTO_ADMIN": "0",
            "SIGMA_MOCK_AUTH": "0",
            "SIGMA_GEMINI_VAULT_KEY_FILE": str(fixture.vault.key_file),
            "SIGMA_CLOUD_USER_TOKEN_BUDGET": "20000000",
        }
        calls = []
        throttled = False

        def google_http(request):
            if str(request.url).split("?", 1)[0] == _VERTEX_LIST:
                return httpx.Response(200, json={"publisherModels": [{"name": _VERTEX_RESOURCE}]})
            return fixture.google(request)

        module_httpx = SimpleNamespace(**vars(httpx))
        module_httpx.AsyncClient = lambda **kw: httpx.AsyncClient(
            transport=httpx.MockTransport(google_http), **kw
        )

        async def vertex_adapter(binding, **kwargs):
            async def handler(request):
                self.assertEqual(binding.owner, owner)
                self.assertEqual(binding.funding, "google_project")
                self.assertEqual(binding.billing_project, "first-project")
                self.assertEqual(binding.inference_principal, fixture.subject)
                self.assertEqual(binding.model, "gemini-3.5-flash")
                self.assertEqual(request.headers["Authorization"], "Bearer fixture-access")
                wire = hashlib.sha256(request.content).hexdigest()
                with cloud_research._transaction() as db:
                    row = db.execute(
                        "SELECT state,wire_sha,funding FROM provider_attempts_v1 WHERE attempt_id=?",
                        (binding.attempt_id,),
                    ).fetchone()
                    self.assertEqual(tuple(row), ("intent", wire, "google_project"))
                calls.append(binding.attempt_id)
                if throttled:
                    return httpx2.Response(
                        429,
                        headers={"retry-after": "17"},
                        json={"error": {"code": 429, "status": "RESOURCE_EXHAUSTED"}},
                    )
                return httpx2.Response(
                    200,
                    json={
                        "modelVersion": binding.model,
                        "responseId": binding.attempt_id,
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [{"text": "Local bootstrap fixture reply."}],
                                },
                                "finishReason": "STOP",
                            }
                        ],
                        "usageMetadata": {
                            "promptTokenCount": 100,
                            "candidatesTokenCount": 50,
                            "thoughtsTokenCount": 0,
                            "cachedContentTokenCount": 0,
                            "totalTokenCount": 150,
                        },
                    },
                )

            return await dispatch_vertex(binding, **kwargs, transport=httpx2.MockTransport(handler))

        # Exercise ordinary startup with persisted administrator configuration
        # with the source-owned release gate enabled by the implementation.
        with (
            patch.dict(os.environ, environment, clear=True),
            patch.object(gemini, "httpx", module_httpx),
            patch.object(chat, "dispatch_vertex", side_effect=vertex_adapter),
        ):
            # Simulate completed assisted setup, then a new process loading
            # only the persisted owner-private configuration.
            persist_credentials(
                {
                    "SIGMA_CLOUD_ADMIN_CONTACT_EMAIL": "admin@example.invalid",
                    "GOOGLE_OIDC_CLIENT_ID": "111-login.apps.googleusercontent.com",
                    "GOOGLE_GEMINI_OAUTH_CLIENT_ID": fixture.config.client_id,
                },
                {
                    "GOOGLE_OIDC_CLIENT_SECRET": "fixture-login-secret",
                    "GOOGLE_GEMINI_OAUTH_CLIENT_SECRET": fixture.config.client_secret,
                },
            )
            provision_key()
            for name in (
                "SIGMA_CLOUD_ADMIN_CONTACT_EMAIL",
                "GOOGLE_OIDC_CLIENT_ID",
                "GOOGLE_OIDC_CLIENT_SECRET_FILE",
                "GOOGLE_GEMINI_OAUTH_CLIENT_ID",
                "GOOGLE_GEMINI_OAUTH_CLIENT_SECRET_FILE",
            ):
                os.environ.pop(name)
            load_local_config(root)
            cfg = cloud_auth.config()
            self.assertIsNone(cfg.error)
            with cloud_auth._db(cfg) as db:
                db.execute(
                    "INSERT INTO grants(kind,value,role,active,updated_at) "
                    "VALUES ('email',?,'member',1,?)",
                    (email, cloud_auth._now()),
                )
                login_sessions.issue(db, raw, owner, email, cloud_auth._now(), persistent=True)
            # This file runs in a fresh test process; exercise the actual app.
            self.assertFalse(api._PROVIDER_RELEASE_READY)
            migrated = FastAPI()
            with patch.object(api, "_MANAGED_LOCAL_RELEASE_READY", False):
                api._compose_local_provider_registration(migrated)
            self.assertFalse(getattr(migrated.state, "provider_registration_enabled", False))
            self.assertIsNone(getattr(migrated.state, "provider_registration", None))
            assert cfg.database is not None
            self.assertFalse((cfg.database.parent / "provider-registration").exists())
            from sigma import provider_native_claims

            self.assertNotIn("SIGMA_LOCAL_REGISTERED_EXECUTION", os.environ)
            api._compose_local_provider_registration(api.app)
            self.assertTrue(api.app.state.local_provider_connector)
            registration = api.app.state.provider_registration
            self.assertTrue(registration.store.explicit_only)
            self.assertTrue(registration.managed_local_candidate)
            self.assertIs(
                api.app.state.managed_native_workspace_claim,
                provider_native_claims.reserve_native_workspace,
            )
            self.assertIs(
                api.app.state.managed_legacy_project_claim,
                provider_native_claims.reserve_legacy_project_attempt,
            )
            self.assertIs(
                api.app.state.managed_native_session_reservation,
                provider_native_claims.require_native_session_reservation,
            )
            policy = api.app.state.registered_execution_budget_policy
            self.assertIsInstance(policy, OrdinaryExecutionBudgetPolicy)
            self.assertIs(policy.registration, registration)
            self.assertEqual(api.app.state.registered_workspace_budget_policy, policy.workspace)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=api.app),
                base_url=origin,
                headers={"Origin": origin},
            ) as client:
                status = await client.get("/api/cloud-auth/status")
                self.assertEqual(status.json()["provider_ui_version"], 2)
                self.assertTrue(status.json()["provider_connector_available"])
                self.assertTrue(status.json()["provider_registration_ready"])
                self.assertEqual(status.json()["provider_connector_setup_missing"], [])
                self.assertFalse(status.json()["authenticated"])
                self.assertEqual(status.json()["local_setup_missing"], [])
                self.assertIsNone(status.json()["provider_session_generation"])
                self.assertEqual((await client.get("/api/ai/providers")).status_code, 401)
                personal = await client.post("/api/ai/personal/stage/start", json={})
                self.assertEqual(personal.status_code, 401, personal.text)
                client.cookies.set(cloud_auth._session_cookie_name(cfg, None), raw)
                status = await client.get("/api/cloud-auth/status")
                self.assertEqual(status.json()["provider_ui_version"], 2)
                self.assertTrue(status.json()["authenticated"])
                self.assertEqual(status.json()["local_setup_missing"], [])
                self.assertEqual(
                    status.json()["provider_session_generation"],
                    cloud_auth.verified_provider_session_generation(raw),
                )
                self.assertIsNotNone(status.json()["provider_session_generation"])
                inventory = await client.get("/api/ai/providers")
                self.assertEqual(inventory.status_code, 200, inventory.text)
                self.assertEqual(inventory.json()["provider_ui_version"], 1)
                self.assertTrue(inventory.json()["explicit_selection"])
                self.assertTrue(inventory.json()["personal_staging_available"])
                attempt = {"attempt_id": uuid4().hex}
                wrong_origin = await client.post(
                    "/api/ai/personal/stage/status",
                    json=attempt,
                    headers={"Origin": "https://untrusted.example.invalid"},
                )
                self.assertEqual(wrong_origin.status_code, 403, wrong_origin.text)
                missing = await client.post("/api/ai/personal/stage/status", json=attempt)
                self.assertEqual(missing.status_code, 400, missing.text)
                self.assertIsNone(inventory.json()["effective_connection_id"])
                self.assertFalse((await client.get("/api/chat/config")).json()["available"])
                prefix = "/api/ai/gemini"
                start = await client.post(prefix + "/start", json={})
                self.assertEqual(start.status_code, 200, start.text)
                state = start.json()["attempt_id"]
                fixture.nonce = parse_qs(urlsplit(start.json()["authorization_url"]).query)[
                    "nonce"
                ][0]
                callback = await client.get(
                    "/api/ai/auth/callback/gemini",
                    params={"state": state, "code": "fixture-code"},
                )
                self.assertEqual(callback.status_code, 200, callback.text)
                pending = await client.post(prefix + "/status", json={"attempt_id": state})
                committed = await client.post(
                    prefix + "/commit-selection",
                    json={
                        "operation_id": str(uuid4()),
                        "pending_id": pending.json()["pending_id"],
                        "project_id": "first-project",
                        "location": "global",
                        "expected_revision": inventory.json()["revision"],
                        "model_id": "gemini-3.5-flash",
                        "thinking_id": "high",
                    },
                )
                self.assertEqual(committed.status_code, 200, committed.text)
                connection = committed.json()["connection_id"]
                catalog = await client.get(f"/api/ai/providers/{connection}/models")
                self.assertEqual(catalog.status_code, 200, catalog.text)
                preference = await client.put(
                    f"/api/ai/providers/{connection}/preferences",
                    json={
                        "operation_id": str(uuid4()),
                        "expected_revision": catalog.json()["revision"],
                        "model_id": "gemini-3.5-flash",
                        "thinking_id": "high",
                    },
                )
                self.assertEqual(preference.status_code, 200, preference.text)
                self.assertEqual(preference.json()["status"], "applied")
                config = await client.get("/api/chat/config")
                self.assertTrue(config.json()["available"], config.text)
                self.assertEqual(config.json()["mode"], "gemini")
                created = await client.post(
                    "/api/projects/create", json={"title": "Bootstrap fixture", "problem": "Test"}
                )
                self.assertEqual(created.status_code, 201, created.text)
                project = created.json()
                principal = cloud_auth.resolve_session(raw)
                assert principal is not None
                principal_token = cloud_auth._CURRENT_PRINCIPAL.set(principal)
                token = cloud_workspaces.bind(principal)
                try:
                    budget = await policy(
                        BrowserAuthority.verify(raw),
                        project["project"]["id"],
                        project["path"],
                        "proposal",
                        str(uuid4()),
                    )
                    self.assertEqual(budget.call_limit, 1)
                    self.assertGreater(budget.token_limit, 0)
                    self.assertGreater(budget.cost_limit, 0)
                finally:
                    cloud_workspaces.reset(token)
                    cloud_auth._CURRENT_PRINCIPAL.reset(principal_token)
                opened = await client.post("/api/chat/session")
                self.assertEqual(opened.status_code, 200, opened.text)
                turn = {
                    "conversation_id": opened.json()["conversation_id"],
                    "operation_id": str(uuid4()),
                    "model": "gemini-3.5-flash",
                    "reasoning_effort": "high",
                    "expected_binding": connection,
                    "research_objective": "Local bootstrap fixture",
                    "speaker": "ai_1",
                    "messages": [{"speaker": "human", "text": "Test local bootstrap"}],
                }
                result = await client.post("/api/chat/turn", json=turn)
                self.assertEqual(result.status_code, 200, result.text)
                events = [
                    json.loads(line.removeprefix("data: "))
                    for line in result.text.splitlines()
                    if line.startswith("data: ")
                ]
                self.assertEqual(
                    events[-1], {"type": "complete", "text": "Local bootstrap fixture reply."}
                )
                replay = await client.post("/api/chat/turn", json=turn)
                self.assertIn("Local bootstrap fixture reply.", replay.text)
                self.assertEqual(len(calls), 1)
                throttled = True
                limited_turn = {**turn, "operation_id": str(uuid4())}
                limited = await client.post("/api/chat/turn", json=limited_turn)
                self.assertEqual(limited.status_code, 200, limited.text)
                limited_events = [
                    json.loads(line.removeprefix("data: "))
                    for line in limited.text.splitlines()
                    if line.startswith("data: ")
                ]
                self.assertEqual(limited_events[-1]["type"], "error")
                guidance = limited_events[-1]["provider_limit"]
                self.assertEqual(guidance["provider"], "gemini")
                self.assertEqual(guidance["code"], "provider_rate_limit")
                self.assertEqual(guidance["scope"], "provider")
                self.assertEqual(guidance["retry_after_seconds"], 17)
                self.assertEqual(len(calls), 2)
                await client.post("/api/chat/turn", json=limited_turn)
                self.assertEqual(len(calls), 2)
                current = await client.get("/api/ai/providers")
                self.assertEqual(current.json()["effective_connection_id"], connection)
                self.assertEqual(current.json()["requested_connection_id"], connection)
                browse = await client.post(
                    "/api/ai/providers/select",
                    json={
                        "operation_id": str(uuid4()),
                        "expected_revision": current.json()["revision"],
                        "connection_id": None,
                        "model_selection_enabled": False,
                    },
                )
                self.assertEqual(browse.status_code, 200, browse.text)
                self.assertFalse((await client.get("/api/chat/config")).json()["available"])
                turn["operation_id"] = str(uuid4())
                refused = await client.post("/api/chat/turn", json=turn)
                self.assertGreaterEqual(refused.status_code, 400)
                self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
