"""Signed-in mixed-provider research acceptance; no real inference network."""

import asyncio
import hashlib
import json
import unittest
from dataclasses import replace
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import httpx
import httpx2
from fastapi import FastAPI
from research_sessions_part1 import investigation, provider_response, skeptic
from test_registered_gemini_paper_http_1341 import make_gemini_fixture

from sigma import (
    api,
    chat,
    cloud_auth,
    cloud_research,
    cloud_workspaces,
    projects,
    research_role_ingress,
    research_sessions,
)
from sigma.context_optimization import OptimizationConfig
from sigma.inference_adapter import Limits, dispatch_openai
from sigma.inference_vertex import dispatch_vertex, dispatch_vertex_raw
from sigma.provider_accounting import maximum_liability
from sigma.provider_admission import _read_tariff, _units
from sigma.provider_inventory import opaque_connection_id
from sigma.provider_project_fence import execution_locator
from sigma.provider_registration import ExecutionBudget
from sigma.provider_release_policy import ExecutionGrant, ExplicitBudgetPolicy


class MixedResearchHTTP(unittest.IsolatedAsyncioTestCase):
    async def test_registered_switch_and_resume(self):
        await self.exercise("success")

    async def test_vertex_429_retains_liability_without_replay(self):
        await self.exercise("429")

    async def test_vertex_lost_response_retains_liability_without_replay(self):
        await self.exercise("lost")

    async def test_vertex_cancel_retains_liability_without_replay(self):
        await self.exercise("cancel")

    async def test_expired_vertex_observation_denies_switch_dispatch(self):
        await self.exercise("expired")

    async def exercise(self, scenario):
        fixture = make_gemini_fixture()
        await fixture.asyncSetUp()
        self.addCleanup(fixture.doCleanups)
        self.addCleanup(fixture.google.tmp.cleanup)
        self.addAsyncCleanup(fixture.google.client.aclose)
        await fixture.select_gemini()
        workspace = cloud_workspaces.current()
        assert workspace is not None
        path = fixture.view.path
        project_id = fixture.view.project.id
        strategy = projects.create_strategy(
            path, "Independent approach", "Check synthetic boundary conditions."
        ).project.strategies[0]
        rs = research_sessions
        rs.save_limits(path, {**rs.DEFAULT_LIMITS, "research_rounds": 2, "model_calls": 4})
        registration = fixture.registration
        vertex = fixture.connection
        sponsored = opaque_connection_id(
            fixture.owner, "chatgpt_sponsored", f"cloud_service_api_key:{workspace.subject_hash}"
        )
        application = FastAPI()
        application.exception_handlers.update(api.app.exception_handlers)
        application.router.routes.extend(api.app.router.routes)
        application.include_router(registration.router())
        application.state.provider_registration = registration
        application.state.provider_registration_enabled = True
        application.middleware("http")(cloud_auth.middleware)
        budget = ExecutionBudget(
            6, 20000000, Decimal(100), "all_provider", Limits(30, 500000, 1000000, 4000)
        )

        trusted_policy = ExplicitBudgetPolicy(
            (
                ExecutionGrant(
                    fixture.owner,
                    project_id,
                    execution_locator(fixture.browser, path),
                    "research",
                    budget,
                ),
            )
        )
        selected_budget = budget

        async def policy(browser, candidate_project, candidate_path, operation, operation_id):
            await trusted_policy(browser, candidate_project, candidate_path, operation, operation_id)
            return selected_budget

        application.state.registered_execution_budget_policy = policy
        routes = {}
        sends = []
        ready = asyncio.Event()
        proceed = asyncio.Event()
        restart = asyncio.Event()
        claimed = asyncio.Event()
        resumed = False
        original = registration.research_resolver

        def resolver(browser, trusted_budget):
            resolve = original(browser, trusted_budget)

            async def gated(identity):
                if identity.cycle == 1 and identity.role == "skeptic":
                    ready.set()
                    await proceed.wait()
                if identity.cycle == 2 and identity.role == "investigator" and not resumed:
                    restart.set()
                    await asyncio.Event().wait()
                route = await resolve(identity)
                routes[identity.attempt_id] = identity
                return route

            return gated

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

        def record(binding, request):
            identity = routes[binding.attempt_id]
            with cloud_research._transaction() as db:
                row = db.execute(
                    "SELECT state,funding,wire_sha FROM provider_attempts_v1 WHERE attempt_id=?",
                    (binding.attempt_id,),
                ).fetchone()
                self.assertEqual(
                    tuple(row),
                    ("intent", binding.funding, hashlib.sha256(request.content).hexdigest()),
                )
            sends.append((binding.attempt_id, binding.funding, identity.role))
            if identity.role != "investigator":
                self.assertIn(investigation(identity.cycle)["claim"], request.content.decode())
            if identity.role == "supervisor":
                return assessment
            if identity.role == "investigator":
                return investigation(identity.cycle)
            return skeptic(identity.cycle)

        async def openai_adapter(prepared, **kwargs):
            binding = prepared.admission.binding

            async def handler(request):
                value = record(binding, request)
                response = provider_response(value)
                return httpx.Response(200, json={**response, "model": binding.model})

            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handler))

        async def vertex_adapter(binding, **kwargs):
            async def handler(request):
                self.assertEqual(request.url.host, "aiplatform.googleapis.com")
                self.assertNotIn("previous_response_id", request.content.decode())
                value = record(binding, request)
                claimed.set()
                if scenario == "429":
                    return httpx2.Response(
                        429, json={"error": {"code": 429, "status": "RESOURCE_EXHAUSTED"}}
                    )
                if scenario == "lost":
                    raise httpx2.ReadError("Synthetic response lost", request=request)
                if scenario == "cancel":
                    await asyncio.Event().wait()
                    raise AssertionError("Cancelled wire completed")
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
                            "promptTokenCount": 120,
                            "candidatesTokenCount": 80,
                            "totalTokenCount": 200,
                            "thoughtsTokenCount": 0,
                            "cachedContentTokenCount": 0,
                        },
                    },
                )

            kwargs["transport"] = httpx2.MockTransport(handler)
            if routes[binding.attempt_id].role == "supervisor":
                return await dispatch_vertex(binding, **kwargs)
            return await dispatch_vertex_raw(binding, **kwargs)

        async def select(client, connection, model):
            prefix = "/api/ai/providers"
            inventory = await client.get(prefix)
            self.assertEqual(inventory.status_code, 200, inventory.text)
            selected = await client.post(
                prefix + "/select",
                json={
                    "operation_id": str(uuid4()),
                    "expected_revision": inventory.json()["revision"],
                    "connection_id": connection,
                },
            )
            self.assertEqual(selected.status_code, 200, selected.text)
            self.assertEqual(selected.json()["status"], "applied")
            catalog = await client.get(f"{prefix}/{connection}/models")
            self.assertEqual(catalog.status_code, 200, catalog.text)
            preference = await client.put(
                f"{prefix}/{connection}/preferences",
                json={
                    "operation_id": str(uuid4()),
                    "expected_revision": catalog.json()["revision"],
                    "model_id": model,
                    "thinking_id": "high",
                },
            )
            self.assertEqual(preference.status_code, 200, preference.text)
            self.assertEqual(preference.json()["status"], "applied")

        def read_checkpoint(run_id):
            token = cloud_auth._CURRENT_PRINCIPAL.set(fixture.principal)
            try:
                return rs._read(path, run_id)
            finally:
                cloud_auth._CURRENT_PRINCIPAL.reset(token)

        def ledger(run_id):
            with cloud_research._transaction() as db:
                return {
                    name: [tuple(row) for row in db.execute(sql, (run_id,))]
                    for name, sql in (
                        (
                            "attempts",
                            "SELECT * FROM provider_attempts_v1 WHERE job_id=? ORDER BY rowid",
                        ),
                        ("caps", "SELECT * FROM provider_job_caps_v1 WHERE job_id=?"),
                        ("calls", "SELECT * FROM calls WHERE session_id=? ORDER BY rowid"),
                        (
                            "receipts",
                            "SELECT r.* FROM provider_receipt_evidence_v1 r "
                            "JOIN provider_attempts_v1 p ON r.attempt_id=p.attempt_id "
                            "WHERE p.job_id=? ORDER BY r.rowid",
                        ),
                    )
                }

        task = None
        with (
            patch.object(cloud_auth, "current_principal", fixture.real_principal),
            patch.object(cloud_workspaces, "workspace_for_subject", return_value=workspace),
            patch.object(api, "_PROVIDER_RELEASE_READY", True),
            patch.object(registration, "research_resolver", side_effect=resolver),
            patch.object(OptimizationConfig, "for_new_session", return_value=OptimizationConfig()),
            patch.object(rs, "auth_context", side_effect=AssertionError("Legacy auth")),
            patch.object(rs, "configuration", side_effect=AssertionError("Legacy configuration")),
            patch.object(chat, "respond", side_effect=AssertionError("Legacy Supervisor")),
            patch.object(research_role_ingress, "dispatch_openai", side_effect=openai_adapter),
            patch.object(chat, "dispatch_openai", side_effect=openai_adapter),
            patch.object(research_role_ingress, "dispatch_vertex_raw", side_effect=vertex_adapter),
            patch.object(chat, "dispatch_vertex", side_effect=vertex_adapter),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=application),
                base_url="http://localhost:9999",
                cookies={"sigma_session": fixture.raw},
                headers={"Origin": "http://localhost:9999"},
            ) as client:
                await select(client, sponsored, "gpt-6.1-sol")
                url = "/api/projects/research-sessions"
                key = str(uuid4())
                payload = {
                    "path": path,
                    "strategy_id": strategy.id,
                    "expected_project_id": project_id,
                    "expected_binding": sponsored,
                    "idempotency_key": key,
                    "session_settings": {"turn_limit": 2, "supervisor_mode": "none"},
                }
                try:
                    started = await client.post(f"{url}/start", json=payload)
                    self.assertEqual(started.status_code, 200, started.text)
                    run_id = started.json()["id"]
                    task = rs._tasks[run_id]
                    await asyncio.wait_for(ready.wait(), timeout=15)
                    await select(client, vertex, "gemini-3.5-flash")
                    control = f"{url}/{run_id}/control"
                    if scenario == "expired":
                        source = registration._vertex_source
                        assert source is not None
                        expiry = patch.object(
                            source, "_clock", return_value=fixture.observation_time + 301
                        )
                        expiry.start()
                        self.addCleanup(expiry.stop)
                    proceed.set()
                    if scenario != "success":
                        if scenario == "cancel":
                            await asyncio.wait_for(claimed.wait(), timeout=15)
                            stopped = await client.post(
                                control, json={"path": path, "action": "stop"}
                            )
                            self.assertEqual(stopped.status_code, 200, stopped.text)
                        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 30)
                        expected = ["sponsored"] if scenario == "expired" else [
                            "sponsored", "google_project"
                        ]
                        self.assertEqual([funding for _, funding, _ in sends], expected)
                        checkpoint = read_checkpoint(run_id)
                        self.assertEqual(checkpoint["artifacts"], [])
                        self.assertEqual(checkpoint["supervisor_reviews"], [])
                        with cloud_research._transaction() as db:
                            evidence = db.execute(
                                "SELECT attempt_id,funding,state,held_units,token_hold "
                                "FROM provider_attempts_v1 WHERE job_id=? ORDER BY rowid",
                                (run_id,),
                            ).fetchall()
                            cap = db.execute(
                                "SELECT cost_scope,call_limit,token_limit "
                                "FROM provider_job_caps_v1 WHERE job_id=?",
                                (run_id,),
                            ).fetchone()
                            self.assertEqual(tuple(cap), ("all_provider", 6, 20000000))
                            self.assertEqual([row[1] for row in evidence], expected)
                            self.assertEqual(evidence[0][2], "settled")
                            if scenario != "expired":
                                self.assertEqual(evidence[1][2], "unknown")
                                self.assertGreater(evidence[1][3], 0)
                                self.assertGreater(evidence[1][4], 0)
                        before = list(sends)
                        before_ledger = ledger(run_id)
                        await select(client, sponsored, "gpt-6.1-sol")
                        replay = await client.post(f"{url}/start", json=payload)
                        self.assertEqual(replay.status_code, 200, replay.text)
                        self.assertEqual(replay.json()["id"], run_id)
                        self.assertEqual(sends, before)
                        self.assertEqual(ledger(run_id), before_ledger)
                        self.assertEqual(read_checkpoint(run_id), checkpoint)
                        return
                    await asyncio.wait_for(restart.wait(), timeout=30)
                    stopped = await client.post(control, json={"path": path, "action": "stop"})
                    self.assertEqual(stopped.status_code, 200, stopped.text)
                    await asyncio.gather(task, return_exceptions=True)
                    self.assertEqual(len(sends), 3)
                    await select(client, sponsored, "gpt-6.1-sol")
                    checkpoint = read_checkpoint(run_id)
                    before_ledger = ledger(run_id)
                    selected_budget = replace(budget, call_limit=7)
                    denied = await client.post(control, json={"path": path, "action": "resume"})
                    self.assertEqual(denied.status_code, 400, denied.text)
                    self.assertEqual(read_checkpoint(run_id), checkpoint)
                    self.assertEqual(ledger(run_id), before_ledger)
                    self.assertEqual(len(sends), 3)
                    selected_budget = budget
                    resumed = True
                    response = await client.post(control, json={"path": path, "action": "resume"})
                    self.assertEqual(response.status_code, 200, response.text)
                    task = rs._tasks[run_id]
                    await asyncio.wait_for(task, timeout=30)
                    self.assertEqual(
                        [funding for _, funding, _ in sends],
                        ["sponsored", "google_project", "google_project"] + ["sponsored"] * 3,
                    )
                    self.assertEqual(len({attempt for attempt, _, _ in sends}), 6)
                    final = read_checkpoint(run_id)
                    self.assertIn(final["status"], ("completed", "ended"))
                    self.assertEqual(len(final["artifacts"]), 2)
                    self.assertEqual(len(final["supervisor_reviews"]), 2)
                    self.assertEqual(final["artifacts"][:1], checkpoint["artifacts"])
                    self.assertEqual(final["steps"][:2], checkpoint["steps"])
                    self.assertEqual(ledger(run_id)["caps"], before_ledger["caps"])
                    with cloud_research._transaction() as db:
                        rows = db.execute(
                            "SELECT funding,state FROM provider_attempts_v1 "
                            "WHERE job_id=? ORDER BY rowid",
                            (run_id,),
                        ).fetchall()
                    self.assertEqual(
                        [tuple(row) for row in rows],
                        [(funding, "settled") for _, funding, _ in sends],
                    )
                    with cloud_research._transaction() as db:
                        receipts = db.execute(
                            "SELECT p.*,r.input_tokens,r.output_tokens,r.state AS receipt_state,"
                            "c.amount_usd,c.status AS call_status "
                            "FROM provider_attempts_v1 p "
                            "JOIN provider_receipt_evidence_v1 r ON r.attempt_id=p.attempt_id "
                            "AND r.digest=p.receipt_digest "
                            "JOIN calls c ON c.call_id=p.attempt_id WHERE p.job_id=?",
                            (run_id,),
                        ).fetchall()
                        self.assertEqual(len(receipts), 6)
                        for row in receipts:
                            self.assertEqual(row["receipt_state"], "terminal")
                            self.assertEqual(row["call_status"], "usage_estimated")
                            self.assertEqual(
                                row["token_hold"], row["input_tokens"] + row["output_tokens"]
                            )
                            self.assertEqual(
                                row["held_units"],
                                _units(
                                    maximum_liability(
                                        _read_tariff(row["tariff"]),
                                        row["input_bound"],
                                        row["output_bound"],
                                    )
                                ),
                            )
                            self.assertLessEqual(row["charged_units"], row["held_units"])
                            if row["funding"] == "google_project":
                                self.assertEqual(row["amount_usd"], 0)
                    self.assertEqual(cloud_research.job_status(run_id), "terminal")
                finally:
                    if task is not None and not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
