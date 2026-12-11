"""Signed-in mixed-provider research acceptance; no real inference network."""

import asyncio
import hashlib
import json
import unittest
from copy import deepcopy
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
from sigma.provider_inventory import opaque_connection_id
from sigma.provider_registration import ExecutionBudget
from sigma.research_adaptive_iteration_records import _committed_pairs
from sigma.research_admitted_evidence import FIELD, accepted_evidence, settled_evidence
from sigma.research_iteration import AcceptedRole, PairObservation, Scope


class MixedResearchHTTP(unittest.IsolatedAsyncioTestCase):
    async def test_registered_switch_and_resume(self):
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

        async def policy(browser, candidate_project, candidate_path, operation, operation_id):
            self.assertEqual(browser, fixture.browser)
            self.assertEqual((candidate_project, candidate_path), (project_id, path))
            self.assertIn(operation, ("start", "resume"))
            self.assertTrue(operation_id)
            return budget

        application.state.registered_execution_budget_policy = policy
        routes = {}
        sends = []
        ready = asyncio.Event()
        proceed = asyncio.Event()
        restart = asyncio.Event()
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
                    proceed.set()
                    await asyncio.wait_for(restart.wait(), timeout=30)
                    control = f"{url}/{run_id}/control"
                    stopped = await client.post(control, json={"path": path, "action": "stop"})
                    self.assertEqual(stopped.status_code, 200, stopped.text)
                    await asyncio.gather(task, return_exceptions=True)
                    self.assertEqual(len(sends), 3)
                    token = cloud_auth._CURRENT_PRINCIPAL.set(fixture.principal)
                    try:
                        before = rs._read(path, run_id)
                        lifecycle = registration.research_jobs(
                            fixture.browser, budget=budget, funding="sponsored"
                        )
                        verified = lifecycle.verified_budget(path, before)
                        self.assertEqual(verified, budget.auxiliary_budget())
                        self.assertEqual(len(before["artifacts"]), 1)
                        artifact = before["artifacts"][0]
                        checkpoint = artifact["iteration_checkpoint"]
                        roles = [
                            next(
                                step
                                for step in before["steps"]
                                if step["id"] == checkpoint[f"{role}_step_id"]
                            )
                            for role in ("investigator", "skeptic")
                        ]
                        self.assertEqual(
                            [step["provenance"]["provider"] for step in roles],
                            ["openai", "vertex"],
                        )

                        def settled(step):
                            return settled_evidence(
                                step,
                                path=path,
                                project_id=project_id,
                                session_id=run_id,
                                budget=verified,
                            )

                        for step in roles:
                            self.assertEqual(settled(step), step[FIELD])
                        scope = Scope(run_id, strategy.id, 2)
                        pair = PairObservation(
                            scope,
                            AcceptedRole(scope, "investigator", "next-investigator"),
                            AcceptedRole(scope, "skeptic", "next-skeptic"),
                        )
                        self.assertEqual(_committed_pairs(before, pair), [])
                        self.assertEqual(
                            len(_committed_pairs(before, pair, settled_reader=settled)), 1
                        )
                        skeptic_id = roles[1]["id"]
                        for field, replacement in (
                            ("claim_id", "different-claim"),
                            (
                                "usage",
                                {
                                    **roles[1]["inference_observation"]["usage"],
                                    "input_tokens": 121,
                                },
                            ),
                        ):
                            tampered = deepcopy(before)
                            step = next(s for s in tampered["steps"] if s["id"] == skeptic_id)
                            step["inference_observation"][field] = replacement
                            self.assertIsNone(settled(step))
                            self.assertEqual(
                                _committed_pairs(tampered, pair, settled_reader=settled), []
                            )
                        # A terminal observation is not itself durable settlement.
                        # Simulate a retained unknown hold in the isolated ledger,
                        # without changing the actual accepted semantic checkpoint.
                        with cloud_research._transaction() as db:
                            original_state = db.execute(
                                "SELECT state FROM provider_attempts_v1 WHERE attempt_id=?",
                                (skeptic_id,),
                            ).fetchone()[0]
                            self.assertEqual(original_state, "settled")
                            db.execute(
                                "UPDATE provider_attempts_v1 SET state='unknown' WHERE attempt_id=?",
                                (skeptic_id,),
                            )
                        try:
                            self.assertIsNotNone(accepted_evidence(roles[1]))
                            self.assertIsNone(settled(roles[1]))
                            self.assertEqual(
                                _committed_pairs(before, pair, settled_reader=settled), []
                            )
                        finally:
                            with cloud_research._transaction() as db:
                                db.execute(
                                    "UPDATE provider_attempts_v1 SET state=? WHERE attempt_id=?",
                                    (original_state, skeptic_id),
                                )
                        self.assertEqual(
                            len(_committed_pairs(before, pair, settled_reader=settled)), 1
                        )
                    finally:
                        cloud_auth._CURRENT_PRINCIPAL.reset(token)
                    await select(client, sponsored, "gpt-6.1-sol")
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
                    replay = await client.post(f"{url}/start", json=payload)
                    self.assertEqual(replay.status_code, 200, replay.text)
                    self.assertEqual(replay.json()["id"], run_id)
                    self.assertEqual(len(sends), 6)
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
                finally:
                    if task is not None and not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
