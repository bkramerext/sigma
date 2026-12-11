"""Offline signed-in strategy inference HTTP acceptance through real funded dispatch."""

import asyncio
import hashlib
import json
import os
import tempfile
import time
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi import FastAPI

from sigma import (
    api,
    cloud_auth,
    cloud_research,
    cloud_workspaces,
    login_sessions,
    openai_connection,
    project_collaboration,
    projects,
    proposals,
)
from sigma.inference_adapter import Limits, dispatch_openai
from sigma.provider_inventory import make_snapshot_fence, opaque_connection_id
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_registration import ExecutionBudget, ProviderRegistration
from sigma.provider_router import VerifiedSession, _authorized, _inventory


class RegisteredProposalHTTPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        env = patch.dict(
            os.environ,
            {
                "SIGMA_CLOUD_AUTH_ENABLED": "1",
                "SIGMA_CLOUD_AUTH_LOCAL": "1",
                "SIGMA_CLOUD_AUTH_HOME": str(root / "auth"),
                "SIGMA_CLOUD_PUBLIC_ORIGIN": "http://localhost:9999",
                "SIGMA_CLOUD_ADMIN_CONTACT_EMAIL": "admin@example.invalid",
                "SIGMA_CLOUD_SPONSORED_ENABLED": "1",
                "SIGMA_CLOUD_INFERENCE_PROVIDER": "api_key",
                "SIGMA_CLOUD_OPENAI_API_KEY": "fixture-provider-key-123456789",
                "SIGMA_CLOUD_GLOBAL_SPEND_CEILING_USD": "10",
                "SIGMA_CLOUD_USER_SPEND_CEILING_USD": "5",
                "SIGMA_CLOUD_USER_TOKEN_BUDGET": "1000000",
                "SIGMA_MOCK_AUTH": "0",
                "SIGMA_AUTH_HOME": str(root / "credential-store"),
            },
            clear=True,
        )
        env.start()
        self.addCleanup(env.stop)
        self.raw = uuid4().hex
        self.owner = "signed-in-owner"
        self.email = "member@example.invalid"
        cfg = cloud_auth.config()
        assert cfg.database is not None and not cfg.error
        with cloud_auth._db(cfg) as db:
            db.execute(
                "INSERT INTO grants(kind,value,role,active,updated_at) VALUES ('email',?,'member',1,?)",
                (self.email, cloud_auth._now()),
            )
            login_sessions.issue(
                db, self.raw, self.owner, self.email, cloud_auth._now(), persistent=True
            )
        self.browser = BrowserAuthority.verify(self.raw)
        self.principal = cloud_auth.resolve_session(self.raw)
        assert self.principal is not None
        for target, name, value in (
            (cloud_workspaces, "storage_root", root),
            (api, "_PROVIDER_RELEASE_READY", True),
        ):
            fixture = patch.object(target, name, return_value=value)
            fixture.start()
            self.addCleanup(fixture.stop)
        # The actual request dependency must resolve the same durable mapping.
        token = cloud_workspaces.bind(self.principal)
        self.addCleanup(cloud_workspaces.reset, token)
        workspace = cloud_workspaces.current()
        assert workspace is not None
        self.workspace_id = workspace.workspace_id
        workspace_fixture = patch.object(
            cloud_workspaces, "workspace_for_subject", return_value=workspace
        )
        workspace_fixture.start()
        self.addCleanup(workspace_fixture.stop)
        key = hashlib.sha256(
            ("api_key" + os.environ["SIGMA_CLOUD_OPENAI_API_KEY"]).encode()
        ).hexdigest()
        state = openai_connection._CredentialState(
            result={"status": "connected", "checked_at": "fixture", "ttl_seconds": 300},
            checked_at=time.monotonic(),
            known={"gpt-6.1-sol"},
            last_verified_at=time.monotonic(),
        )
        cache = patch.dict(openai_connection._credential_states, {key: state}, clear=True)
        cache.start()
        self.addCleanup(cache.stop)
        network = patch.object(
            openai_connection, "_check", side_effect=AssertionError("No provider network call")
        )
        network.start()
        self.addCleanup(network.stop)
        self.view = projects.initialize_project(
            workspace.path / "fixture.sigma", "Fixture", "Question", research_mode="mathematical"
        )
        # Seed the real collaboration ledger with the verified setup identity.
        # Request authentication itself is still exclusively middleware-owned.
        principal_token = cloud_auth._CURRENT_PRINCIPAL.set(self.principal)
        try:
            project_collaboration.register_owner(self.view)
        finally:
            cloud_auth._CURRENT_PRINCIPAL.reset(principal_token)
        with project_collaboration._db() as db:
            row = project_collaboration._row(db, self.view.path)
            self.assertEqual(row["owner_hash"], workspace.subject_hash)
            self.assertEqual(row["project_id"], self.view.project.id)
        self.registration = ProviderRegistration(root)
        self.store = self.registration.store
        self.snapshot = make_snapshot_fence(self.browser, self.registration.cache)
        self.session = VerifiedSession(self.owner, self.browser.generation)
        self.connection = opaque_connection_id(
            self.owner, "chatgpt_sponsored", f"cloud_service_api_key:{workspace.subject_hash}"
        )
        async with self.snapshot(self.session, self.connection) as snapshot:
            inventory = _inventory(self.store, self.session, snapshot)
            self.assertEqual(inventory["effective_connection_id"], self.connection)
            assert snapshot.scope is not None
            capability, evidence = next(
                pair for pair in snapshot.models if pair[0].model_id == "gpt-6.1-sol"
            )
            result = self.store.mutate(
                self.owner,
                self.browser.generation,
                str(uuid4()),
                action="preference",
                expected_revision="0",
                connection_id=self.connection,
                model_id="gpt-6.1-sol",
                thinking_id="high",
                verified_connections=_authorized(snapshot),
                current_scope=snapshot.scope,
                capability=capability,
                evidence=evidence,
            )
            self.assertEqual(result["status"], "applied")
        self.application = FastAPI()
        self.application.router.routes.extend(api.app.router.routes)
        self.application.state.provider_registration = self.registration
        self.application.state.provider_registration_enabled = True

        self.application.middleware("http")(cloud_auth.middleware)

    def payload(self, request_id):
        return {
            "path": self.view.path,
            "expected_project_id": self.view.project.id,
            "expected_binding": self.connection,
            "expected_mode": "api_key",
            "request_id": request_id,
        }

    async def test_actual_funded_http_replay_cancel_and_receipt(self):
        request_id = str(uuid4())
        cancel_id = str(uuid4())
        budget = ExecutionBudget(
            1, 200000, Decimal("0.25"), "metered", Limits(5, 200000, 20000, 1000)
        )
        calls = []
        entered = asyncio.Event()

        async def policy(browser, project_id, path, operation, operation_id):
            self.assertEqual(browser, self.browser)
            self.assertEqual(
                (project_id, path, operation), (self.view.project.id, self.view.path, "proposal")
            )
            calls.append(operation_id)
            if operation_id == cancel_id:
                entered.set()
                await asyncio.Event().wait()
            return budget

        self.application.state.registered_execution_budget_policy = policy
        sends = []

        async def handler(request):
            sends.append(request)
            return httpx.Response(
                200,
                json={
                    "status": "completed",
                    "model": "gpt-6.1-sol",
                    "output": [
                        {
                            "type": "message",
                            "content": [
                                {
                                    "type": "output_text",
                                    "text": json.dumps(
                                        {
                                            "title": "Test a construction",
                                            "summary": "Check a specific construction.",
                                            "approach": "Compare the boundary conditions.",
                                        }
                                    ),
                                }
                            ],
                        }
                    ],
                    "usage": {
                        "input_tokens": 100,
                        "output_tokens": 10,
                        "input_tokens_details": {"cached_tokens": 0},
                        "output_tokens_details": {"reasoning_tokens": 0},
                    },
                },
            )

        async def adapter(prepared, **kwargs):
            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handler))

        with (
            patch.object(proposals, "dispatch_openai", side_effect=adapter),
            patch.object(proposals, "auth_context", side_effect=AssertionError("Legacy auth")),
            patch.object(
                api, "require_cloud_inference_binding", side_effect=AssertionError("Legacy API")
            ),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.application),
                base_url="http://localhost:9999",
                cookies={"sigma_session": self.raw},
                headers={"Origin": "http://localhost:9999"},
            ) as client:
                url = "/api/projects/strategy-inference"
                denied = await client.post(
                    url,
                    json=self.payload(request_id),
                    headers={"Origin": "https://invalid.example"},
                )
                self.assertEqual(denied.status_code, 403, denied.text)
                self.assertEqual(calls, [])
                self.assertEqual(sends, [])
                accepted = await client.post(url, json=self.payload(request_id))
                self.assertEqual(accepted.status_code, 200, accepted.text)
                self.assertEqual(accepted.json()["inference_status"], "completed")
                del self.application.state.registered_execution_budget_policy
                replay = await client.post(url, json=self.payload(request_id))
                self.assertEqual(replay.status_code, 200, replay.text)
                self.assertEqual(replay.json()["inference_status"], "completed")
                self.assertEqual(calls, [request_id])
                self.assertEqual(len(sends), 1)
                self.application.state.registered_execution_budget_policy = policy
                task = asyncio.create_task(client.post(url, json=self.payload(cancel_id)))
                try:
                    await asyncio.wait_for(entered.wait(), timeout=5)
                    status_params = self.payload(cancel_id)
                    del status_params["expected_mode"]
                    reserved = await client.get(f"{url}/status", params=status_params)
                    self.assertEqual(reserved.status_code, 200, reserved.text)
                    self.assertEqual(reserved.json()["status"], "reserved")
                    cancelled = await client.post(
                        "/api/projects/proposals/cancel", json=self.payload(cancel_id)
                    )
                    self.assertEqual(cancelled.status_code, 200, cancelled.text)
                    self.assertEqual(cancelled.json()["status"], "cancelled")
                    result = await asyncio.wait_for(task, timeout=5)
                    self.assertEqual(result.status_code, 409, result.text)
                finally:
                    if not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                self.assertEqual(len(sends), 1)
                self.assertEqual(calls, [request_id, cancel_id])
                persisted = await client.get(f"{url}/status", params=status_params)
                self.assertEqual(persisted.status_code, 200, persisted.text)
                self.assertEqual(persisted.json()["status"], "cancelled")
        with cloud_research._transaction() as db:
            rows = db.execute(
                "SELECT a.owner,a.workspace_id,a.project_id,a.operation_id,a.kind,j.status,"
                "p.funding,p.state,p.operation_id,p.observed_input,p.observed_output,"
                "r.input_tokens,r.output_tokens FROM admitted_auxiliary_jobs_v1 a "
                "JOIN jobs j ON a.job_id=j.session_id "
                "JOIN provider_attempts_v1 p ON p.job_id=a.job_id "
                "JOIN provider_receipt_evidence_v1 r ON r.attempt_id=p.attempt_id "
                "AND r.digest=p.receipt_digest"
            ).fetchall()
            self.assertEqual(
                [tuple(row) for row in rows],
                [
                    (
                        self.owner,
                        self.workspace_id,
                        self.view.project.id,
                        request_id,
                        "proposal",
                        "terminal",
                        "sponsored",
                        "settled",
                        request_id,
                        100,
                        10,
                        100,
                        10,
                    )
                ],
            )
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 1)
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM admitted_auxiliary_jobs_v1").fetchone()[0], 1
            )


if __name__ == "__main__":
    unittest.main()
