"""Offline signed-in modern paired research Start/Stop/Resume acceptance."""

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
from research_sessions_part1 import investigation, provider_response, skeptic

from sigma import (
    api,
    chat,
    cloud_auth,
    cloud_research,
    cloud_workspaces,
    login_sessions,
    openai_connection,
    project_collaboration,
    project_diagnostics,
    projects,
    research_role_ingress,
    research_role_scheduler,
    research_sessions,
)
from sigma.context_optimization import OptimizationConfig
from sigma.inference_adapter import Limits, dispatch_openai
from sigma.provider_inventory import make_snapshot_fence, opaque_connection_id
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_registration import ExecutionBudget, ProviderRegistration
from sigma.provider_router import VerifiedSession, _authorized, _inventory


class RegisteredModernPairedHTTPTests(unittest.IsolatedAsyncioTestCase):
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
                "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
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

    async def test_signed_in_start_rejects_revoked_selection_during_budget(self):
        path = self.view.path
        token = cloud_auth._CURRENT_PRINCIPAL.set(self.principal)
        try:
            strategy = projects.create_strategy(
                path, "Independent approach", "Check synthetic boundary conditions."
            ).project.strategies[0]
        finally:
            cloud_auth._CURRENT_PRINCIPAL.reset(token)

        budget = ExecutionBudget(
            6, 1000000, Decimal("2.00"), "metered", Limits(30, 500000, 1000000, 4000)
        )
        calls = []

        async def policy(browser, project_id, candidate_path, operation, operation_id):
            self.assertEqual(browser, self.browser)
            self.assertEqual((project_id, candidate_path), (self.view.project.id, path))
            calls.append((operation, operation_id))
            # Revoke the actual sponsor eligibility while the server-owned
            # budget policy is awaiting. The registry must recheck its fence.
            os.environ["SIGMA_CLOUD_SPONSORED_ENABLED"] = "0"
            await asyncio.sleep(0)
            return budget

        def ledger():
            with cloud_research._transaction() as db:
                names = {
                    row[0]
                    for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
                }
                return {
                    name: [tuple(row) for row in db.execute(f"SELECT * FROM {name} ORDER BY rowid")]
                    if name in names
                    else []
                    for name in ("jobs", "calls", "provider_attempts_v1", "provider_job_caps_v1")
                }

        key = str(uuid4())
        payload = {
            "path": path,
            "strategy_id": strategy.id,
            "expected_project_id": self.view.project.id,
            "expected_binding": self.connection,
            "idempotency_key": key,
            "session_settings": {"turn_limit": 2, "supervisor_mode": "none"},
        }
        self.application.state.registered_execution_budget_policy = policy
        with (
            patch.object(
                research_role_ingress, "dispatch_openai", side_effect=AssertionError("No wire")
            ) as wire,
            patch.object(
                research_sessions, "auth_context", side_effect=AssertionError("Legacy auth")
            ),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.application),
                base_url="http://localhost:9999",
                cookies={"sigma_session": self.raw},
                headers={"Origin": "http://localhost:9999"},
            ) as client:
                config = await client.get("/api/projects/proposals/config", params={"path": path})
                self.assertEqual(config.status_code, 200, config.text)
                self.assertEqual(config.json()["binding"], self.connection)
                self.assertEqual(config.json()["mode"], "api_key")
                before = ledger()
                denied = await client.post("/api/projects/research-sessions/start", json=payload)
                self.assertEqual(denied.status_code, 409, denied.text)
                self.assertEqual(calls, [("start", key)])
                self.assertEqual(ledger(), before)
                wire.assert_not_called()
                token = cloud_auth._CURRENT_PRINCIPAL.set(self.principal)
                try:
                    self.assertEqual(research_sessions._all(path), [])
                finally:
                    cloud_auth._CURRENT_PRINCIPAL.reset(token)

    async def test_registered_modern_paired_http_start_resume(self):
        rs = research_sessions
        path = self.view.path
        principal_token = cloud_auth._CURRENT_PRINCIPAL.set(self.principal)
        try:
            strategy = projects.create_strategy(
                path, "Independent approach", "Check synthetic boundary conditions."
            ).project.strategies[0]
            rs.save_limits(path, {**rs.DEFAULT_LIMITS, "research_rounds": 2, "model_calls": 4})
        finally:
            cloud_auth._CURRENT_PRINCIPAL.reset(principal_token)

        # The six-call offline success fixture must fund conservative wire
        # liabilities, not only the small mocked settled receipts. Freeze this
        # cap from Start; Resume may not change it.
        budget = ExecutionBudget(
            6, 1000000, Decimal("2.00"), "metered", Limits(30, 500000, 1000000, 4000)
        )
        selected_budget = budget
        policy_calls = []
        routes = {}
        sends = []
        entered = asyncio.Event()
        resumed = False
        original_resolver = self.registration.research_resolver
        original_dispatch = research_role_ingress.dispatch_saved_role
        failures = []

        async def traced_dispatch(*args, **kwargs):
            try:
                return await original_dispatch(*args, **kwargs)
            except Exception as exc:
                failures.append((type(exc).__name__, project_diagnostics.sanitize(str(exc))))
                raise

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

        async def policy(browser, project_id, candidate_path, operation, operation_id):
            self.assertEqual(browser, self.browser)
            self.assertEqual((project_id, candidate_path), (self.view.project.id, path))
            policy_calls.append((operation, operation_id))
            return selected_budget

        def gated_resolver(browser, trusted_budget):
            resolve = original_resolver(browser, trusted_budget)

            async def gated(identity):
                if not resumed and identity.role == "investigator" and identity.cycle == 2:
                    entered.set()
                    await asyncio.Event().wait()
                    raise AssertionError("Stopped preflight must not dispatch")
                route = await resolve(identity)
                routes[identity.attempt_id] = identity
                return route

            return gated

        async def adapter(prepared, **kwargs):
            binding = prepared.admission.binding
            identity = routes[binding.attempt_id]

            async def handler(request):
                with cloud_research._transaction() as db:
                    row = db.execute(
                        "SELECT job_id,state FROM provider_attempts_v1 WHERE attempt_id=?",
                        (binding.attempt_id,),
                    ).fetchone()
                    self.assertEqual(tuple(row), (identity.session_id, "intent"))
                sends.append(binding.attempt_id)
                if identity.role == "supervisor":
                    self.assertIn(investigation(identity.cycle)["claim"], request.content.decode())
                    response = {
                        "status": "completed",
                        "usage": {
                            "input_tokens": 120,
                            "output_tokens": 80,
                            "input_tokens_details": {"cached_tokens": 0},
                        },
                        "output": [
                            {
                                "type": "message",
                                "content": [
                                    {"type": "output_text", "text": json.dumps(assessment)}
                                ],
                            }
                        ],
                    }
                else:
                    response = provider_response(
                        investigation(identity.cycle)
                        if identity.role == "investigator"
                        else skeptic(identity.cycle)
                    )
                return httpx.Response(200, json={**response, "model": binding.model})

            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handler))

        def ledger():
            with cloud_research._transaction() as db:
                return {
                    table: [
                        tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")
                    ]
                    for table in ("jobs", "calls", "provider_attempts_v1", "provider_job_caps_v1")
                }

        self.application.state.registered_execution_budget_policy = policy
        key = str(uuid4())
        payload = {
            "path": path,
            "strategy_id": strategy.id,
            "expected_project_id": self.view.project.id,
            "expected_binding": self.connection,
            "idempotency_key": key,
            "session_settings": {"turn_limit": 2, "supervisor_mode": "none"},
        }
        task = None
        with (
            patch.object(self.registration, "research_resolver", side_effect=gated_resolver),
            patch.object(OptimizationConfig, "for_new_session", return_value=OptimizationConfig()),
            patch.object(rs, "auth_context", side_effect=AssertionError("Legacy auth")),
            patch.object(rs, "configuration", side_effect=AssertionError("Legacy configuration")),
            patch.object(chat, "respond", side_effect=AssertionError("Legacy Supervisor")),
            patch.object(research_role_ingress, "dispatch_saved_role", side_effect=traced_dispatch),
            patch.object(research_role_ingress, "dispatch_openai", side_effect=adapter),
            patch.object(chat, "dispatch_openai", side_effect=adapter),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.application),
                base_url="http://localhost:9999",
                cookies={"sigma_session": self.raw},
                headers={"Origin": "http://localhost:9999"},
            ) as client:
                url = "/api/projects/research-sessions"
                try:
                    started = await client.post(f"{url}/start", json=payload)
                    self.assertEqual(started.status_code, 200, started.text)
                    run_id = started.json()["id"]
                    task = rs._tasks[run_id]
                    await asyncio.wait_for(entered.wait(), timeout=10)
                    control = f"{url}/{run_id}/control"
                    stopped = await client.post(control, json={"path": path, "action": "stop"})
                    self.assertEqual(stopped.status_code, 200, stopped.text)
                    await asyncio.gather(task, return_exceptions=True)

                    def read_checkpoint():
                        token = cloud_auth._CURRENT_PRINCIPAL.set(self.principal)
                        try:
                            return rs._read(path, run_id)
                        finally:
                            cloud_auth._CURRENT_PRINCIPAL.reset(token)

                    before = read_checkpoint()
                    self.assertEqual(before["status"], "stopped")
                    self.assertEqual(before["calls_used"], 3)
                    self.assertEqual(len(before["artifacts"]), 1)
                    history = ledger()
                    selected_budget = ExecutionBudget(
                        7, budget.token_limit, budget.cost_limit, budget.cost_scope, budget.limits
                    )
                    denied = await client.post(control, json={"path": path, "action": "resume"})
                    self.assertEqual(denied.status_code, 400, denied.text)
                    self.assertEqual(read_checkpoint(), before)
                    self.assertEqual(ledger(), history)
                    self.assertEqual(len(sends), 3)
                    selected_budget = budget
                    resumed = True
                    response = await client.post(control, json={"path": path, "action": "resume"})
                    self.assertEqual(response.status_code, 200, response.text)
                    task = rs._tasks[run_id]
                    await asyncio.wait_for(task, timeout=30)
                    final = read_checkpoint()
                    self.assertIn(
                        final["status"],
                        {"ended", "completed"},
                        (
                            final.get("message"),
                            final.get("current_action"),
                            [(b["status"], b.get("reason")) for b in final["strategy_runs"]],
                            [
                                (s["role"], s["cycle"], s["status"], s.get("failure_kind"))
                                for s in final["steps"]
                            ],
                            len(sends),
                            failures,
                        ),
                    )
                    self.assertEqual(final["research_context_version"], 3)
                    self.assertEqual(final["call_limit"], 6)
                    self.assertEqual(final["calls_used"], 6)
                    self.assertEqual(len(set(sends)), 6)
                    self.assertEqual(len(final["artifacts"]), 2)
                    self.assertEqual(len(final["supervisor_reviews"]), 2)
                    self.assertEqual(final["steps"][:2], before["steps"])
                    self.assertEqual(final["artifacts"][:1], before["artifacts"])
                    for artifact in final["artifacts"]:
                        checkpoint = artifact["iteration_checkpoint"]
                        for role in ("investigator", "skeptic"):
                            step = next(
                                row
                                for row in final["steps"]
                                if row["id"] == checkpoint[f"{role}_step_id"]
                            )
                            self.assertEqual(
                                step["iteration_dispatch"]["action_cycle"], step["cycle"]
                            )
                    self.assertEqual(
                        ledger()["provider_job_caps_v1"], history["provider_job_caps_v1"]
                    )
                    self.assertEqual(cloud_research.job_status(run_id), "terminal")
                    self.assertEqual(
                        policy_calls, [("start", key), ("resume", run_id), ("resume", run_id)]
                    )
                    original_rows = ledger()
                    from sigma.provider_settlement_proof import read_original_run_attempts

                    proof = read_original_run_attempts(
                        project_id=self.view.project.id, session_id=run_id, idempotency_key=key
                    )
                    with cloud_research._transaction() as db:
                        diagnostics = {
                            "calls": [
                                tuple(row)
                                for row in db.execute(
                                    "SELECT status,COUNT(*) FROM calls WHERE session_id=? "
                                    "GROUP BY status",
                                    (run_id,),
                                )
                            ],
                            "attempts": [
                                tuple(row)
                                for row in db.execute(
                                    "SELECT state,conflict,COUNT(*) FROM provider_attempts_v1 "
                                    "WHERE job_id=? GROUP BY state,conflict",
                                    (run_id,),
                                )
                            ],
                        }
                    self.assertTrue(
                        proof is not None and proof.clean,
                        {
                            **diagnostics,
                            "proof_available": proof is not None,
                            "proof_states": (
                                [attempt.state for attempt in proof.attempts]
                                if proof is not None
                                else []
                            ),
                        },
                    )
                    assert proof is not None
                    self.assertEqual(len(proof.attempts), len(sends))
                    self.assertEqual(ledger(), original_rows)
                    token = cloud_auth._CURRENT_PRINCIPAL.set(self.principal)
                    try:
                        from sigma import research_metrics

                        with cloud_research._transaction() as db:
                            settled = db.execute(
                                "SELECT attempt_id,charged_units,held_units FROM provider_attempts_v1 "
                                "WHERE job_id=? ORDER BY attempt_id",
                                (run_id,),
                            ).fetchall()
                        self.assertEqual(len(settled), 6)
                        with patch.object(
                            self.registration,
                            "workspace_selection",
                            side_effect=AssertionError("Report must not resolve today's provider"),
                        ):
                            report = rs.get_session(path, run_id, browser=self.browser)
                        accounting = report["outcome"]["metrics"]["economics"][
                            "original_settlement"
                        ]
                        self.assertEqual(accounting["status"], "verified")
                        self.assertEqual(
                            accounting["verified_metered_estimate_usd"],
                            sum(row["charged_units"] for row in settled) / cloud_research.USD_UNITS,
                        )
                        self.assertEqual(
                            accounting["sum_original_metered_reservations_usd"],
                            sum(row["held_units"] for row in settled) / cloud_research.USD_UNITS,
                        )
                        self.assertEqual(
                            {row["attempt_id"] for row in accounting["attempts"]}, set(sends)
                        )
                        self.assertEqual(
                            {row["funding"] for row in accounting["attempts"]}, {"sponsored"}
                        )
                        with patch(
                            "sigma.provider_settlement_proof.read_original_run_attempts",
                            side_effect=AssertionError(
                                "Portable reporting must not read the ledger"
                            ),
                        ):
                            portable = research_metrics.from_saved_record(
                                final,
                                expand_audit=lambda _audit: None,
                                estimate_cost=lambda _model, _usage: None,
                            )["original_settlement"]
                            self.assertEqual(portable["status"], "unverified")
                            self.assertIsNone(portable["verified_metered_estimate_usd"])
                            self.assertIsNone(portable["sum_original_metered_reservations_usd"])
                            self.assertEqual(portable["attempts"], [])
                        with (
                            patch(
                                "sigma.provider_lifecycle.role_fence",
                                side_effect=projects.ProjectError(
                                    "Provider authorization revoked."
                                ),
                            ),
                            patch(
                                "sigma.provider_settlement_proof.read_original_run_attempts",
                                side_effect=AssertionError("Denied role must not read proof"),
                            ),
                            self.assertRaisesRegex(projects.ProjectError, "authorization revoked"),
                        ):
                            rs.get_session(path, run_id, browser=self.browser)
                        self.assertEqual(read_checkpoint(), final)
                        self.assertEqual(ledger(), original_rows)
                        self.assertEqual(len(sends), 6)
                        with self.assertRaisesRegex(projects.ProjectError, "clean saved"):
                            rs._continuation_source(
                                [{**final, "steps": [{"status": "unknown"}]}],
                                run_id,
                                self.view.project.id,
                                [strategy.id],
                            )
                        segment = await research_role_scheduler.start_admitted_session(
                            path,
                            strategy.id,
                            str(uuid4()),
                            self.view.project.id,
                            self.connection,
                            selection=research_role_scheduler.AdmittedSelection(
                                self.connection, "gpt-6.1-sol", "high"
                            ),
                            resolver=self.registration.research_resolver(self.browser, budget),
                            lifecycle=self.registration.research_jobs(
                                self.browser, budget=budget, funding="sponsored"
                            ),
                            session_settings=payload["session_settings"],
                            continuation_source_session_id=run_id,
                        )
                        self.assertNotEqual(segment["id"], run_id)
                        self.assertEqual(segment["continuation_source_session_id"], run_id)
                        self.assertEqual(segment["steps"], [])
                        self.assertEqual(
                            {item["session_id"] for item in segment["prior_session_findings"]},
                            {run_id},
                        )
                        task = rs._tasks[segment["id"]]
                        await asyncio.wait_for(task, timeout=30)
                        self.assertEqual(rs._read(path, segment["id"])["calls_used"], 6)
                        self.assertEqual(read_checkpoint(), final)
                        for table, rows in original_rows.items():
                            self.assertEqual(ledger()[table][: len(rows)], rows)
                        self.assertEqual(len(set(sends)), 12)
                    finally:
                        cloud_auth._CURRENT_PRINCIPAL.reset(token)
                finally:
                    if task is not None and not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
