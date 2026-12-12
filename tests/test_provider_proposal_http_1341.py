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
import httpx2
import test_registered_gemini_paper_http_1341 as gemini_fixture
from fastapi import FastAPI

from sigma import (
    agentic,
    api,
    cloud_auth,
    cloud_research,
    cloud_workspaces,
    login_sessions,
    openai_connection,
    project_collaboration,
    projects,
    proposals,
    research_sessions,
    strategy_inference_ingress,
)
from sigma.inference_adapter import Limits, dispatch_openai
from sigma.inference_vertex import dispatch_vertex, dispatch_vertex_raw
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
        for target, name, value in ((cloud_workspaces, "storage_root", root),):
            fixture = patch.object(target, name, return_value=value)
            fixture.start()
            self.addCleanup(fixture.stop)
        ready = patch.object(api, "_PROVIDER_RELEASE_READY", True)
        ready.start()
        self.addCleanup(ready.stop)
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
        self.application.exception_handlers.update(api.app.exception_handlers)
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
            patch.object(
                strategy_inference_ingress, "dispatch_proposal_openai", side_effect=adapter
            ),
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

    async def test_registered_agentic_http_admission_and_durable_receipts(self):
        # Exercise actual signed-in HTTP, registered job and adapter, not a fake lifecycle.
        call_limit = research_sessions.get_limits(self.view.path)["model_calls"]
        budget = ExecutionBudget(
            call_limit, 1000000, Decimal("0.25"), "metered", Limits(5, 200000, 20000, 1000)
        )
        policy_calls = []
        sends = []
        selected_budget = budget
        candidate = {
            "title": "Synthetic mechanism",
            "summary": "Test an independent mechanism.",
            "approach": "Investigate the synthetic bridge.",
            "first_tests": "Check the toy case.",
            "assumptions": "Assume the fixture.",
            "failure_modes": "Reject unsupported transfer.",
            "mechanism": "A synthetic bridge with independent conditions.",
            "evidence_boundary": "No real theorem is claimed.",
            "prior_finding_ids": [],
        }
        review = {
            "assessment": "distinct",
            "public_summary": "The toy mechanism is distinct.",
            "mechanism_comparison": "The candidate uses a different toy condition.",
            "objections": ["Check the toy boundary."],
            "missing_obligations": "No actual transfer has been established.",
            "revision_needed": False,
        }

        async def policy(browser, project_id, path, operation, operation_id):
            self.assertEqual(browser, self.browser)
            self.assertEqual(
                (project_id, path, operation), (self.view.project.id, self.view.path, "agentic")
            )
            self.assertEqual(len(operation_id), 32)
            policy_calls.append(operation_id)
            return selected_budget

        async def adapter(prepared, **kwargs):
            binding = prepared.admission.binding

            async def handler(request):
                with cloud_research._transaction() as db:
                    row = db.execute(
                        "SELECT a.operation_id,i.role,i.call_index,p.state "
                        "FROM admitted_agentic_attempts_v1 i "
                        "JOIN admitted_auxiliary_jobs_v1 a ON a.job_id=i.job_id "
                        "JOIN provider_attempts_v1 p ON p.attempt_id=i.attempt_id "
                        "WHERE i.attempt_id=?",
                        (binding.attempt_id,),
                    ).fetchone()
                    self.assertEqual(
                        tuple(row),
                        (
                            binding.operation_id,
                            "explore" if not sends else "challenge",
                            len(sends) + 1,
                            "intent",
                        ),
                    )
                if sends:
                    self.assertIn(candidate["mechanism"], request.content.decode())
                value = review if sends else candidate
                sends.append(binding.attempt_id)
                return httpx.Response(
                    200,
                    json={
                        "model": binding.model,
                        "status": "completed",
                        "output": [
                            {
                                "type": "message",
                                "content": [{"type": "output_text", "text": json.dumps(value)}],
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

            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handler))

        def events(response):
            self.assertEqual(response.status_code, 200, response.text)
            return [
                json.loads(line.removeprefix("data: "))
                for line in response.text.splitlines()
                if line.startswith("data: ")
            ]

        payload = {
            "path": self.view.path,
            "expected_project_id": self.view.project.id,
            "expected_binding": self.connection,
            "seed": "Synthetic direction",
        }
        url = "/api/projects/proposals/agentic"
        runs_url = f"{url}/runs"
        with (
            patch.object(
                strategy_inference_ingress, "dispatch_agentic_openai", side_effect=adapter
            ),
            patch.object(agentic, "auth_context", side_effect=AssertionError("Legacy auth")),
            patch.object(
                agentic, "configuration", side_effect=AssertionError("Legacy configuration")
            ),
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
                before = await client.get(runs_url, params={"path": self.view.path})
                self.assertEqual(before.status_code, 200, before.text)
                denied = await client.post(
                    url, json=payload, headers={"Origin": "https://invalid.example"}
                )
                self.assertEqual(denied.status_code, 403, denied.text)
                missing = await client.post(url, json=payload)
                self.assertEqual(missing.status_code, 503, missing.text)
                self.assertEqual(policy_calls, [])
                self.application.state.registered_execution_budget_policy = policy
                selected_budget = ExecutionBudget(
                    call_limit + 1,
                    1000000,
                    Decimal("0.25"),
                    "metered",
                    budget.limits,
                )
                failed = events(await client.post(url, json=payload))
                self.assertEqual(failed[-1]["type"], "run.failed")
                self.assertEqual(sends, [])
                unchanged = await client.get(runs_url, params={"path": self.view.path})
                self.assertEqual(unchanged.json(), before.json())
                with cloud_research._transaction() as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 0)
                selected_budget = budget
                completed = events(await client.post(url, json=payload))
                self.assertEqual(completed[-1]["type"], "run.completed", completed)
                run_id = completed[-1]["run_id"]
                self.assertEqual(policy_calls, [failed[-1]["run_id"], run_id])
                self.assertEqual(len(set(sends)), 2)
                saved = await client.get(
                    runs_url, params={"path": self.view.path, "run_id": run_id}
                )
                self.assertEqual(saved.status_code, 200, saved.text)
                self.assertEqual(saved.json()["terminal"]["status"], "completed")
                self.assertEqual([step["attempt_id"] for step in saved.json()["steps"]], sends)
                # Reading terminal evidence is not a new provider execution.
                del self.application.state.registered_execution_budget_policy
                replay = await client.get(
                    runs_url, params={"path": self.view.path, "run_id": run_id}
                )
                self.assertEqual(replay.json(), saved.json())
                self.assertEqual(len(sends), 2)
        with cloud_research._transaction() as db:
            rows = db.execute(
                "SELECT a.owner,a.workspace_id,a.project_id,a.operation_id,j.status,"
                "i.attempt_id,i.role,i.call_index,p.state,r.input_tokens,r.output_tokens "
                "FROM admitted_auxiliary_jobs_v1 a JOIN jobs j ON a.job_id=j.session_id "
                "JOIN admitted_agentic_attempts_v1 i ON i.job_id=a.job_id "
                "JOIN provider_attempts_v1 p ON p.attempt_id=i.attempt_id "
                "JOIN provider_receipt_evidence_v1 r ON r.attempt_id=p.attempt_id "
                "AND r.digest=p.receipt_digest ORDER BY i.call_index"
            ).fetchall()
            self.assertEqual(
                [tuple(row) for row in rows],
                [
                    (
                        self.owner,
                        self.workspace_id,
                        self.view.project.id,
                        run_id,
                        "terminal",
                        attempt_id,
                        role,
                        index,
                        "settled",
                        100,
                        10,
                    )
                    for index, (attempt_id, role) in enumerate(
                        zip(sends, ("explore", "challenge"), strict=True), 1
                    )
                ],
            )
            self.assertEqual(db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 2)

    async def test_registered_agentic_http_disconnect_retains_claim(self):
        call_limit = research_sessions.get_limits(self.view.path)["model_calls"]
        budget = ExecutionBudget(
            call_limit, 1000000, Decimal("0.25"), "metered", Limits(30, 200000, 20000, 1000)
        )
        entered = asyncio.Event()
        disconnect = asyncio.Event()
        policy_calls = []
        sends = []

        async def policy(browser, project_id, path, operation, operation_id):
            self.assertEqual(browser, self.browser)
            self.assertEqual(
                (project_id, path, operation), (self.view.project.id, self.view.path, "agentic")
            )
            policy_calls.append(operation_id)
            return budget

        async def adapter(prepared, **kwargs):
            async def handler(request):
                sends.append(prepared.admission.binding.attempt_id)
                entered.set()
                await asyncio.Event().wait()
                raise AssertionError("Disconnected wire must not complete")

            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handler))

        self.application.state.registered_execution_budget_policy = policy
        payload = json.dumps(
            {
                "path": self.view.path,
                "expected_project_id": self.view.project.id,
                "expected_binding": self.connection,
            }
        ).encode()
        url = "/api/projects/proposals/agentic"
        # ASGI 2.3 exposes the actual HTTP disconnect listener, unlike buffered
        # ASGITransport, which cannot deliver disconnect during a live stream.
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": url,
            "raw_path": url.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [
                (b"host", b"localhost:9999"),
                (b"origin", b"http://localhost:9999"),
                (b"cookie", f"sigma_session={self.raw}".encode()),
                (b"content-type", b"application/json"),
                (b"content-length", str(len(payload)).encode()),
            ],
            "client": ("127.0.0.1", 12345),
            "server": ("localhost", 9999),
        }
        received = False
        messages = []

        async def receive():
            nonlocal received
            if not received:
                received = True
                return {"type": "http.request", "body": payload, "more_body": False}
            await disconnect.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            messages.append(message)

        with (
            patch.object(
                strategy_inference_ingress, "dispatch_agentic_openai", side_effect=adapter
            ),
            patch.object(agentic, "auth_context", side_effect=AssertionError("Legacy auth")),
            patch.object(
                api, "require_cloud_inference_binding", side_effect=AssertionError("Legacy API")
            ),
        ):
            task = asyncio.create_task(self.application(scope, receive, send))
            try:
                await asyncio.wait_for(entered.wait(), timeout=5)
                disconnect.set()
                await asyncio.wait_for(task, timeout=5)
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            self.assertEqual(len(policy_calls), 1)
            self.assertEqual(len(sends), 1)
            self.assertTrue(
                any(
                    row["type"] == "http.response.start" and row["status"] == 200
                    for row in messages
                )
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.application),
                base_url="http://localhost:9999",
                cookies={"sigma_session": self.raw},
                headers={"Origin": "http://localhost:9999"},
            ) as client:
                saved = await client.get(
                    f"{url}/runs",
                    params={"path": self.view.path, "run_id": policy_calls[0]},
                )
                self.assertEqual(saved.status_code, 200, saved.text)
                self.assertEqual(saved.json()["terminal"]["status"], "cancelled")
                self.assertEqual(len(sends), 1)
        with cloud_research._transaction() as db:
            row = db.execute(
                "SELECT a.operation_id,j.status,c.status "
                "FROM admitted_auxiliary_jobs_v1 a JOIN jobs j ON a.job_id=j.session_id "
                "JOIN calls c ON c.session_id=a.job_id WHERE c.call_id=?",
                (sends[0],),
            ).fetchone()
            self.assertEqual(tuple(row), (policy_calls[0], "terminal", "unknown"))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 1)


class RegisteredVertexProposalHTTPTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_strategy_inference_and_agentic_http_receipts(self):
        fixture = gemini_fixture.make_gemini_fixture()
        environment = dict(os.environ)
        try:
            await fixture.asyncSetUp()
            await fixture.select_gemini()
            path, project_id = fixture.view.path, fixture.view.project.id
            workspace = cloud_workspaces.current()
            assert workspace is not None
            with cloud_research._transaction() as db:
                db.execute("DELETE FROM jobs WHERE session_id=?", (fixture.run_id,))
            application = FastAPI()
            application.exception_handlers.update(api.app.exception_handlers)
            application.router.routes.extend(api.app.router.routes)
            application.state.provider_registration = fixture.registration
            application.state.provider_registration_enabled = True
            application.middleware("http")(cloud_auth.middleware)
            call_limit = research_sessions.get_limits(path)["model_calls"]
            policy_calls = []
            sends = []
            request_id = str(uuid4())
            strategy = {
                "title": "Test a construction",
                "summary": "Check a specific construction.",
                "approach": "Compare the boundary conditions.",
            }
            candidate = {
                "title": "Synthetic independent mechanism",
                "summary": "Test an independent mechanism.",
                "approach": "Investigate the synthetic bridge.",
                "first_tests": "Check the toy case.",
                "assumptions": "Assume the fixture.",
                "failure_modes": "Reject unsupported transfer.",
                "mechanism": "A synthetic bridge with independent conditions.",
                "evidence_boundary": "No real theorem is claimed.",
                "prior_finding_ids": [],
            }
            review = {
                "assessment": "distinct",
                "public_summary": "The toy mechanism is distinct.",
                "mechanism_comparison": "The candidate uses a different toy condition.",
                "objections": ["Check the toy boundary."],
                "missing_obligations": "No actual transfer has been established.",
                "revision_needed": False,
            }

            async def policy(browser, candidate_id, candidate_path, operation, operation_id):
                self.assertEqual(browser, fixture.browser)
                self.assertEqual((candidate_id, candidate_path), (project_id, path))
                self.assertIn(operation, ("proposal", "agentic"))
                policy_calls.append((operation, operation_id))
                return ExecutionBudget(
                    1 if operation == "proposal" else call_limit,
                    20000000,
                    Decimal(100),
                    "all_provider",
                    Limits(30, 4000000, 2000000, 128000),
                )

            application.state.registered_execution_budget_policy = policy

            def transport(binding, value):
                async def handler(request):
                    self.assertEqual(request.url.host, "aiplatform.googleapis.com")
                    self.assertIn("/projects/first-project/locations/global/", request.url.path)
                    self.assertIn("gemini-3.5-flash", request.url.path)
                    self.assertEqual(request.headers["Authorization"], "Bearer fixture-access")
                    digest = hashlib.sha256(request.content).hexdigest()
                    self.assertIn((binding.attempt_id, digest), fixture.entitlements)
                    with cloud_research._transaction() as db:
                        row = db.execute(
                            "SELECT p.state,p.wire_sha,p.funding,a.operation_id,a.kind "
                            "FROM provider_attempts_v1 p "
                            "JOIN admitted_auxiliary_jobs_v1 a ON a.job_id=p.job_id "
                            "WHERE p.attempt_id=?",
                            (binding.attempt_id,),
                        ).fetchone()
                        self.assertEqual(tuple(row)[:3], ("intent", digest, "google_project"))
                        self.assertEqual(row[3], binding.operation_id)
                    if value is review:
                        self.assertIn(candidate["mechanism"], request.content.decode())
                    sends.append((row[4], binding.attempt_id))
                    return httpx2.Response(
                        200,
                        json={
                            "responseId": binding.attempt_id,
                            "modelVersion": binding.model,
                            "candidates": [
                                {
                                    "content": {
                                        "role": "model",
                                        "parts": [{"text": json.dumps(value)}],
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

                return httpx2.MockTransport(handler)

            async def proposal_adapter(binding, **kwargs):
                return await dispatch_vertex_raw(
                    binding, **kwargs, transport=transport(binding, strategy)
                )

            async def agentic_adapter(binding, **kwargs):
                value = review if kwargs["schema"] is agentic.Review else candidate
                return await dispatch_vertex(binding, **kwargs, transport=transport(binding, value))

            payload = {
                "path": path,
                "expected_project_id": project_id,
                "expected_binding": fixture.connection,
                "expected_mode": "gemini",
            }
            inference_url = "/api/projects/strategy-inference"
            agentic_url = "/api/projects/proposals/agentic"
            with (
                patch.object(api, "_PROVIDER_RELEASE_READY", True),
                patch.object(cloud_auth, "current_principal", fixture.real_principal),
                patch.object(cloud_workspaces, "workspace_for_subject", return_value=workspace),
                patch.object(
                    strategy_inference_ingress, "dispatch_vertex_raw", side_effect=proposal_adapter
                ),
                patch.object(
                    strategy_inference_ingress, "dispatch_vertex", side_effect=agentic_adapter
                ),
                patch.object(
                    strategy_inference_ingress,
                    "dispatch_proposal_openai",
                    side_effect=AssertionError("Fallback"),
                ),
                patch.object(
                    strategy_inference_ingress,
                    "dispatch_agentic_openai",
                    side_effect=AssertionError("Fallback"),
                ),
                patch.object(proposals, "auth_context", side_effect=AssertionError("Legacy auth")),
                patch.object(agentic, "auth_context", side_effect=AssertionError("Legacy auth")),
                patch.object(
                    api,
                    "require_cloud_inference_binding",
                    side_effect=AssertionError("Legacy API"),
                ),
            ):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=application),
                    base_url="http://localhost:9999",
                    cookies={"sigma_session": fixture.raw},
                    headers={"Origin": "http://localhost:9999"},
                ) as client:
                    config = await client.get(
                        "/api/projects/proposals/config", params={"path": path}
                    )
                    self.assertEqual(config.status_code, 200, config.text)
                    self.assertEqual(config.json()["binding"], fixture.connection)
                    self.assertEqual(config.json()["mode"], "gemini")
                    self.assertEqual(config.json()["model"], "gemini-3.5-flash")
                    denied = await client.post(
                        inference_url,
                        json={**payload, "request_id": request_id},
                        headers={"Origin": "https://invalid.example"},
                    )
                    self.assertEqual(denied.status_code, 403, denied.text)
                    self.assertEqual(policy_calls, [])
                    self.assertEqual(sends, [])
                    accepted = await client.post(
                        inference_url, json={**payload, "request_id": request_id}
                    )
                    self.assertEqual(accepted.status_code, 200, accepted.text)
                    self.assertEqual(accepted.json()["inference_status"], "completed")
                    generated = await client.post(agentic_url, json=payload)
                    self.assertEqual(generated.status_code, 200, generated.text)
                    events = [
                        json.loads(line.removeprefix("data: "))
                        for line in generated.text.splitlines()
                        if line.startswith("data: ")
                    ]
                    self.assertEqual(events[-1]["type"], "run.completed", events)
                    run_id = events[-1]["run_id"]
                    self.assertEqual(policy_calls, [("proposal", request_id), ("agentic", run_id)])
                    self.assertEqual(
                        [kind for kind, _ in sends], ["proposal", "agentic", "agentic"]
                    )
                    self.assertEqual(len({attempt for _, attempt in sends}), 3)
                    saved = await client.get(
                        f"{agentic_url}/runs", params={"path": path, "run_id": run_id}
                    )
                    self.assertEqual(saved.status_code, 200, saved.text)
                    self.assertEqual(saved.json()["terminal"]["status"], "completed")
                    self.assertEqual(
                        [step["attempt_id"] for step in saved.json()["steps"]],
                        [attempt for _, attempt in sends[1:]],
                    )
                    # Recompose registration from durable storage; terminal reads
                    # and logical replay cannot acquire funding or reach the wire.
                    fixture.configure_source()
                    application.state.provider_registration = fixture.registration
                    del application.state.registered_execution_budget_policy
                    replay = await client.post(
                        inference_url, json={**payload, "request_id": request_id}
                    )
                    self.assertEqual(replay.status_code, 200, replay.text)
                    self.assertEqual(replay.json()["inference_status"], "completed")
                    again = await client.get(
                        f"{agentic_url}/runs", params={"path": path, "run_id": run_id}
                    )
                    self.assertEqual(again.json(), saved.json())
                    self.assertEqual(len(sends), 3)
            with cloud_research._transaction() as db:
                rows = db.execute(
                    "SELECT a.kind,a.operation_id,j.status,p.attempt_id,p.state,p.funding,"
                    "r.input_tokens,r.output_tokens,c.amount_usd,c.maximum_liability_usd "
                    "FROM admitted_auxiliary_jobs_v1 a JOIN jobs j ON a.job_id=j.session_id "
                    "JOIN provider_attempts_v1 p ON p.job_id=a.job_id "
                    "JOIN provider_receipt_evidence_v1 r ON r.attempt_id=p.attempt_id "
                    "AND r.digest=p.receipt_digest JOIN calls c ON c.call_id=p.attempt_id "
                    "WHERE a.project_id=?",
                    (project_id,),
                ).fetchall()
                self.assertEqual(len(rows), 3)
                self.assertEqual({row[3] for row in rows}, {attempt for _, attempt in sends})
                self.assertEqual(
                    {(row[0], row[1]) for row in rows},
                    {("proposal", request_id), ("agentic", run_id)},
                )
                for row in rows:
                    self.assertEqual(row[2], "terminal")
                    self.assertEqual(tuple(row)[4:], ("settled", "google_project", 100, 50, 0, 0))
        finally:
            try:
                if hasattr(fixture, "google"):
                    await fixture.google.client.aclose()
                    fixture.google.tmp.cleanup()
            finally:
                fixture.doCleanups()
                os.environ.clear()
                os.environ.update(environment)


class RegisteredVertexAgenticFailureTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fixture = gemini_fixture.make_gemini_fixture()
        self.environment = dict(os.environ)
        self.addAsyncCleanup(self.cleanup_fixture)
        await self.fixture.asyncSetUp()
        await self.fixture.select_gemini()
        self.path = self.fixture.view.path
        self.project_id = self.fixture.view.project.id
        self.workspace = cloud_workspaces.current()
        assert self.workspace is not None
        with cloud_research._transaction() as db:
            db.execute("DELETE FROM jobs WHERE session_id=?", (self.fixture.run_id,))
        self.application = FastAPI()
        self.application.exception_handlers.update(api.app.exception_handlers)
        self.application.router.routes.extend(api.app.router.routes)
        self.application.include_router(self.fixture.registration.router())
        self.application.state.provider_registration = self.fixture.registration
        self.application.state.provider_registration_enabled = True
        self.application.middleware("http")(cloud_auth.middleware)
        self.call_limit = research_sessions.get_limits(self.path)["model_calls"]
        self.budget = ExecutionBudget(
            self.call_limit,
            20000000,
            Decimal(100),
            "all_provider",
            Limits(30, 4000000, 2000000, 128000),
        )
        self.application.state.registered_execution_budget_policy = self.policy
        self.policy_calls = []
        self.sends = []
        self.before = (Path(self.path) / "project.json").read_bytes()
        self.url = "/api/projects/proposals/agentic"
        self.payload = {
            "path": self.path,
            "expected_project_id": self.project_id,
            "expected_binding": self.fixture.connection,
        }
        for target, name, replacement in (
            (api, "_PROVIDER_RELEASE_READY", True),
            (cloud_auth, "current_principal", self.fixture.real_principal),
        ):
            context = patch.object(target, name, replacement)
            context.start()
            self.addCleanup(context.stop)
        workspace_patch = patch.object(
            cloud_workspaces, "workspace_for_subject", return_value=self.workspace
        )
        workspace_patch.start()
        self.addCleanup(workspace_patch.stop)
        for target, name in (
            (strategy_inference_ingress, "dispatch_agentic_openai"),
            (agentic, "auth_context"),
            (api, "require_cloud_inference_binding"),
        ):
            context = patch.object(target, name, side_effect=AssertionError("Legacy fallback"))
            context.start()
            self.addCleanup(context.stop)

    async def cleanup_fixture(self):
        try:
            if hasattr(self.fixture, "google"):
                await self.fixture.google.client.aclose()
                self.fixture.google.tmp.cleanup()
        finally:
            self.fixture.doCleanups()
            os.environ.clear()
            os.environ.update(self.environment)

    async def policy(self, browser, project_id, path, operation, operation_id):
        self.assertEqual(browser, self.fixture.browser)
        self.assertEqual((project_id, path, operation), (self.project_id, self.path, "agentic"))
        self.policy_calls.append(operation_id)
        return self.budget

    def client(self):
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.application),
            base_url="http://localhost:9999",
            cookies={"sigma_session": self.fixture.raw},
            headers={"Origin": "http://localhost:9999"},
        )

    def terminal(self, response):
        self.assertEqual(response.status_code, 200, response.text)
        events = [
            json.loads(line.removeprefix("data: "))
            for line in response.text.splitlines()
            if line.startswith("data: ")
        ]
        self.assertEqual(events[-1]["type"], "run.failed", events)
        return events[-1]

    def assert_no_claim(self):
        self.assertEqual(self.sends, [])
        self.assertEqual(self.fixture.entitlements, [])
        with cloud_research._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)
        self.assertEqual((Path(self.path) / "project.json").read_bytes(), self.before)

    async def test_wrong_binding_expired_entitlement_and_immutable_call_cap(self):
        with patch.object(
            strategy_inference_ingress,
            "dispatch_vertex",
            side_effect=AssertionError("Admission must fail"),
        ):
            async with self.client() as client:
                wrong = await client.post(
                    self.url, json={**self.payload, "expected_binding": "obsolete-binding"}
                )
                self.assertEqual(wrong.status_code, 400, wrong.text)
                with patch.object(self.fixture, "denial", "expired"):
                    self.fixture.configure_source()
                self.application.state.provider_registration = self.fixture.registration
                denied = await client.post(self.url, json=self.payload)
                self.assertEqual(denied.status_code, 400, denied.text)
                self.assertEqual(self.policy_calls, [])
                self.assert_no_claim()
                self.fixture.configure_source()
                self.application.state.provider_registration = self.fixture.registration
                self.budget = ExecutionBudget(
                    self.call_limit + 1,
                    self.budget.token_limit,
                    self.budget.cost_limit,
                    self.budget.cost_scope,
                    self.budget.limits,
                )
                failed = self.terminal(await client.post(self.url, json=self.payload))
                self.assertIn("frozen run limit", failed["summary"])
                self.assertEqual(self.policy_calls, [failed["run_id"]])
                self.assert_no_claim()

    async def test_real_selection_change_while_budget_awaits(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def delayed_policy(*args):
            result = await self.policy(*args)
            entered.set()
            await release.wait()
            return result

        self.application.state.registered_execution_budget_policy = delayed_policy
        with patch.object(
            strategy_inference_ingress,
            "dispatch_vertex",
            side_effect=AssertionError("Selection changed"),
        ):
            async with self.client() as client:
                task = asyncio.create_task(client.post(self.url, json=self.payload))
                try:
                    await asyncio.wait_for(entered.wait(), timeout=5)
                    inventory = await client.get("/api/ai/providers")
                    self.assertEqual(inventory.status_code, 200, inventory.text)
                    workspace = self.workspace
                    assert workspace is not None
                    sponsored = opaque_connection_id(
                        self.fixture.owner,
                        "chatgpt_sponsored",
                        f"cloud_service_api_key:{workspace.subject_hash}",
                    )
                    chosen = await client.post(
                        "/api/ai/providers/select",
                        json={
                            "operation_id": str(uuid4()),
                            "expected_revision": inventory.json()["revision"],
                            "connection_id": sponsored,
                        },
                    )
                    self.assertEqual(chosen.status_code, 200, chosen.text)
                    self.assertEqual(chosen.json()["status"], "applied")
                    catalog = await client.get(f"/api/ai/providers/{sponsored}/models")
                    self.assertEqual(catalog.status_code, 200, catalog.text)
                    model = next(
                        row for row in catalog.json()["models"] if row["id"] == "gpt-6.1-sol"
                    )
                    self.assertEqual(model["availability"], "available")
                    self.assertIn("high", [effort["id"] for effort in model["efforts"]])
                    preference = await client.put(
                        f"/api/ai/providers/{sponsored}/preferences",
                        json={
                            "operation_id": str(uuid4()),
                            "expected_revision": catalog.json()["revision"],
                            "model_id": "gpt-6.1-sol",
                            "thinking_id": "high",
                        },
                    )
                    self.assertEqual(preference.status_code, 200, preference.text)
                    self.assertEqual(preference.json()["status"], "applied")
                    config = await client.get(
                        "/api/projects/proposals/config", params={"path": self.path}
                    )
                    self.assertEqual(config.status_code, 200, config.text)
                    self.assertEqual(config.json()["binding"], sponsored)
                    self.assertEqual(config.json()["model"], "gpt-6.1-sol")
                    release.set()
                    failed = self.terminal(await asyncio.wait_for(task, timeout=5))
                    self.assertIn("changed before admission", failed["summary"])
                    self.assertEqual(self.policy_calls, [failed["run_id"]])
                    self.assert_no_claim()
                finally:
                    release.set()
                    if not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)

    async def test_ambiguous_native_wire_retains_liability_and_never_replays(self):
        async def adapter(binding, **kwargs):
            async def handler(request):
                digest = hashlib.sha256(request.content).hexdigest()
                self.assertIn((binding.attempt_id, digest), self.fixture.entitlements)
                self.assertEqual(request.url.host, "aiplatform.googleapis.com")
                with cloud_research._transaction() as db:
                    row = db.execute(
                        "SELECT state,wire_sha,funding FROM provider_attempts_v1 "
                        "WHERE attempt_id=?",
                        (binding.attempt_id,),
                    ).fetchone()
                    self.assertEqual(tuple(row), ("intent", digest, "google_project"))
                self.sends.append(binding.attempt_id)
                raise httpx2.ReadError("Synthetic ambiguous wire outcome", request=request)

            return await dispatch_vertex(binding, **kwargs, transport=httpx2.MockTransport(handler))

        with patch.object(strategy_inference_ingress, "dispatch_vertex", side_effect=adapter):
            async with self.client() as client:
                failed = self.terminal(await client.post(self.url, json=self.payload))
                run_id = failed["run_id"]
                self.assertEqual(self.policy_calls, [run_id])
                self.assertEqual(len(self.sends), 1)
                query = {"path": self.path, "run_id": run_id}
                saved = await client.get(f"{self.url}/runs", params=query)
                self.assertEqual(saved.status_code, 200, saved.text)
                self.assertEqual(saved.json()["terminal"]["status"], "failed")
                self.assertEqual(len(saved.json()["steps"]), 1)
                self.assertEqual(saved.json()["steps"][0]["attempt_id"], self.sends[0])
                self.fixture.configure_source()
                self.application.state.provider_registration = self.fixture.registration
                del self.application.state.registered_execution_budget_policy
                replay = await client.get(f"{self.url}/runs", params=query)
                self.assertEqual(replay.json(), saved.json())
                self.assertEqual(len(self.sends), 1)
                self.assertEqual(self.policy_calls, [run_id])
        with cloud_research._transaction() as db:
            row = db.execute(
                "SELECT a.operation_id,j.status,p.state,p.funding,c.status,p.charged_units "
                "FROM admitted_auxiliary_jobs_v1 a JOIN jobs j ON a.job_id=j.session_id "
                "JOIN provider_attempts_v1 p ON p.job_id=a.job_id "
                "JOIN calls c ON c.call_id=p.attempt_id WHERE p.attempt_id=?",
                (self.sends[0],),
            ).fetchone()
            self.assertEqual(
                tuple(row), (run_id, "terminal", "unknown", "google_project", "unknown", None)
            )
            self.assertEqual(db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 1)
        self.assertEqual((Path(self.path) / "project.json").read_bytes(), self.before)

    async def test_native_disconnect_preserves_unknown_receipt(self):
        entered, disconnect = asyncio.Event(), asyncio.Event()

        async def adapter(binding, **kwargs):
            async def handler(request):
                digest = hashlib.sha256(request.content).hexdigest()
                self.assertIn((binding.attempt_id, digest), self.fixture.entitlements)
                self.sends.append(binding.attempt_id)
                entered.set()
                await asyncio.Event().wait()
                raise AssertionError("Disconnected wire continued")

            return await dispatch_vertex(binding, **kwargs, transport=httpx2.MockTransport(handler))

        body = json.dumps(self.payload).encode()
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": self.url,
            "raw_path": self.url.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [
                (b"host", b"localhost:9999"),
                (b"origin", b"http://localhost:9999"),
                (b"cookie", f"sigma_session={self.fixture.raw}".encode()),
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
            "client": ("127.0.0.1", 12345),
            "server": ("localhost", 9999),
        }
        received = False
        messages = []

        async def receive():
            nonlocal received
            if not received:
                received = True
                return {"type": "http.request", "body": body, "more_body": False}
            await disconnect.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            messages.append(message)

        with patch.object(strategy_inference_ingress, "dispatch_vertex", side_effect=adapter):
            task = asyncio.create_task(self.application(scope, receive, send))
            try:
                await asyncio.wait_for(entered.wait(), timeout=5)
                disconnect.set()
                await asyncio.wait_for(task, timeout=5)
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            self.assertEqual(len(self.policy_calls), 1)
            self.assertEqual(len(self.sends), 1)
            self.assertTrue(
                any(
                    row["type"] == "http.response.start" and row["status"] == 200
                    for row in messages
                )
            )
            self.fixture.configure_source()
            self.application.state.provider_registration = self.fixture.registration
            del self.application.state.registered_execution_budget_policy
            async with self.client() as client:
                query = {"path": self.path, "run_id": self.policy_calls[0]}
                saved = await client.get(f"{self.url}/runs", params=query)
                self.assertEqual(saved.status_code, 200, saved.text)
                self.assertEqual(saved.json()["terminal"]["status"], "cancelled")
                self.assertEqual(saved.json()["steps"][0]["attempt_id"], self.sends[0])
                again = await client.get(f"{self.url}/runs", params=query)
                self.assertEqual(again.json(), saved.json())
                self.assertEqual(len(self.sends), 1)
        with cloud_research._transaction() as db:
            row = db.execute(
                "SELECT a.operation_id,j.status,p.state,p.funding,c.status "
                "FROM admitted_auxiliary_jobs_v1 a JOIN jobs j ON a.job_id=j.session_id "
                "JOIN provider_attempts_v1 p ON p.job_id=a.job_id "
                "JOIN calls c ON c.call_id=p.attempt_id WHERE p.attempt_id=?",
                (self.sends[0],),
            ).fetchone()
            self.assertEqual(
                tuple(row),
                (self.policy_calls[0], "terminal", "unknown", "google_project", "unknown"),
            )
            self.assertEqual(db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 1)
        self.assertEqual((Path(self.path) / "project.json").read_bytes(), self.before)


if __name__ == "__main__":
    unittest.main()
