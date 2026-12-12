"""Signed-in registered curation, real research history, synthetic native transport only."""

import asyncio
import hashlib
import json
import os
import unittest
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import httpx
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
    research_auxiliary_ingress,
    research_role_ingress,
    research_sessions,
)
from sigma.context_optimization import OptimizationConfig
from sigma.context_optimization.wire_context import decode_context
from sigma.inference_adapter import Limits, dispatch_openai
from sigma.provider_inventory import opaque_connection_id
from sigma.provider_registration import ExecutionBudget


class RegisteredCurationHTTP(unittest.IsolatedAsyncioTestCase):
    async def test_settled_curation_survives_resume_and_steers_next_role(self):
        await self._exercise("settled")

    async def test_insufficient_original_cap_denies_curation_only(self):
        await self._exercise("insufficient")

    async def test_unknown_curation_never_steers_or_replays(self):
        await self._exercise("unknown")

    async def _exercise(self, scenario):
        fixture = make_gemini_fixture()
        await fixture.asyncSetUp()
        self.addCleanup(fixture.doCleanups)
        self.addCleanup(fixture.google.tmp.cleanup)
        self.addAsyncCleanup(fixture.google.client.aclose)
        await fixture.select_gemini()
        workspace = cloud_workspaces.current()
        assert workspace is not None
        path, project_id = fixture.view.path, fixture.view.project.id
        strategy = projects.create_strategy(
            path, "Independent approach", "Check synthetic boundary conditions."
        ).project.strategies[0]
        rs = research_sessions
        rs.save_limits(path, {**rs.DEFAULT_LIMITS, "research_rounds": 2, "model_calls": 4})
        registration = fixture.registration
        sponsored = opaque_connection_id(
            fixture.owner, "chatgpt_sponsored", f"cloud_service_api_key:{workspace.subject_hash}"
        )
        app = FastAPI()
        app.exception_handlers.update(api.app.exception_handlers)
        app.router.routes.extend(api.app.router.routes)
        app.include_router(registration.router())
        app.state.provider_registration = registration
        app.state.provider_registration_enabled = True
        app.middleware("http")(cloud_auth.middleware)
        budget = ExecutionBudget(
            5 if scenario == "insufficient" else 8,
            20000000,
            Decimal(100),
            "all_provider",
            Limits(30, 500000, 1000000, 4000),
        )

        async def policy(browser, candidate_project, candidate_path, operation, operation_id):
            self.assertEqual(browser, fixture.browser)
            self.assertEqual((candidate_project, candidate_path), (project_id, path))
            self.assertIn(operation, ("start", "resume"))
            self.assertTrue(operation_id)
            return budget

        app.state.registered_execution_budget_policy = policy
        excerpt = "Inspect assumptions, check base cases, and test counterexamples independently."
        digest = hashlib.sha256(excerpt.encode()).hexdigest()
        url = "https://example.org/proof"
        catalog = {
            "version": "methodology-catalog-v2",
            "status": "selected",
            "mode": "mathematical",
            "branch": None,
            "selection_key": "fixture-mathematics-guides",
            "sources": [
                {
                    "id": "proof",
                    "tier": "discipline",
                    "title": "Mathematics proof methods",
                    "url": url,
                    "notes": "Check induction and boundary conditions.",
                    "project_type_id": "mathematical",
                    "retrieval": {
                        "status": "retrieved",
                        "url": url,
                        "excerpt": excerpt,
                        "excerpt_sha256": digest,
                        "content_sha256": digest,
                        "reason": None,
                    },
                }
            ],
        }
        sends = []
        transport_failures = []
        identities = {}
        reached_second_pair = asyncio.Event()
        original = registration.research_resolver
        resumed = False
        target = None
        second_role_seen = False

        def resolver(browser, trusted_budget):
            resolve = original(browser, trusted_budget)

            async def gated(identity):
                if identity.role == "investigator" and identity.cycle == 2 and not resumed:
                    reached_second_pair.set()
                    await asyncio.Event().wait()
                route = await resolve(identity)
                identities[identity.attempt_id] = identity
                return route

            return gated

        async def adapter(prepared, **kwargs):
            binding = prepared.admission.binding

            async def handler(request):
                nonlocal target, second_role_seen
                body = json.loads(request.content)
                identity = identities.get(binding.attempt_id)
                name = (
                    "research_supervisor"
                    if identity is not None and identity.role == "supervisor"
                    else body["text"]["format"]["name"]
                )
                wire = hashlib.sha256(request.content).hexdigest()
                sends.append((binding.attempt_id, name, wire))
                with cloud_research._transaction() as db:
                    row = db.execute(
                        "SELECT state,funding,wire_sha FROM provider_attempts_v1 WHERE attempt_id=?",
                        (binding.attempt_id,),
                    ).fetchone()
                    self.assertEqual(tuple(row), ("intent", "sponsored", wire))
                saved = rs._read(path, binding.operation_id)
                if name == "administrative_obligation_curation":
                    self.assertNotEqual(scenario, "insufficient")
                    self.assertEqual(len(saved["artifacts"]), 1)
                    self.assertEqual(len(saved["obligation_curation_attempts"]), 1)
                    attempt = saved["obligation_curation_attempts"][0]
                    self.assertEqual(attempt["admitted_attempt_id"], binding.attempt_id)
                    self.assertEqual(attempt["attempt_status"], "registered_pending")
                    task_input = json.loads(body["input"])
                    self.assertEqual(task_input["base_revision"], attempt["plan"]["base_revision"])
                    self.assertGreater(len(task_input["obligations"]), 2)
                    target = next(
                        row
                        for row in reversed(task_input["obligations"])
                        if row["text"].startswith("Check whether property")
                    )
                    if scenario == "unknown":
                        raise httpx.ReadError("Synthetic interruption after physical claim")
                    result = {
                        "base_revision": task_input["base_revision"],
                        "groups": [],
                        "attention": [
                            {
                                "operation": "prioritize",
                                "obligation_id": target["obligation_id"],
                                "exact_text": target["text"],
                                "rationale": "Focus the next bounded test on the supplied note.",
                            }
                        ],
                    }
                elif name == "research_supervisor":
                    result = {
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
                else:
                    self.assertIn(name, ("research_investigator", "research_skeptic"))
                    context = decode_context(body["input"])
                    cycle = context["cycle"]
                    result = (
                        investigation(cycle) if name == "research_investigator" else skeptic(cycle)
                    )
                    result["context_requests"] = []
                    if name == "research_investigator" and cycle == 1:
                        result["open_obligations"] = [
                            f"Check whether property {n} holds at the finite boundary."
                            for n in range(8)
                        ]
                    if name == "research_skeptic" and cycle == 1:
                        result["remaining_obligations"] = [
                            f"Check whether property {n} holds at the finite boundary."
                            for n in range(8)
                        ]
                    if name == "research_investigator" and cycle == 2:
                        self.assertTrue(resumed)
                        second_role_seen = True
                        diagnostic = context["context_manifest"]["obligation_attention"]
                        if scenario == "settled":
                            self.assertEqual(diagnostic["curation_source"], "validated_auxiliary")
                            assert target is not None
                            self.assertIn(
                                target["obligation_id"],
                                [row["obligation_id"] for row in context["obligation_ledger"]],
                            )
                            attempt = saved["obligation_curation_attempts"][0]
                            self.assertEqual(attempt["attempt_status"], "settled")
                            with cloud_research._transaction() as db:
                                closed = db.execute(
                                    "SELECT state,wire_sha FROM provider_attempts_v1 "
                                    "WHERE attempt_id=?",
                                    (attempt["admitted_attempt_id"],),
                                ).fetchone()
                                self.assertEqual(
                                    tuple(closed),
                                    ("settled", attempt["inference_observation"]["wire_sha256"]),
                                )
                        else:
                            self.assertNotEqual(
                                diagnostic["curation_source"], "validated_auxiliary"
                            )
                response = provider_response(result)
                if name == "research_supervisor":
                    response["output"][0]["content"][0]["text"] = json.dumps(result)
                return httpx.Response(200, json={**response, "model": binding.model})

            async def checked_handler(request):
                try:
                    return await handler(request)
                except httpx.ReadError:
                    raise
                except Exception as exc:
                    transport_failures.append(f"{type(exc).__name__}: {exc}")
                    raise

            return await dispatch_openai(
                prepared, **kwargs, transport=httpx.MockTransport(checked_handler)
            )

        def snapshot(run_id):
            with cloud_research._transaction() as db:
                cap = tuple(
                    db.execute(
                        "SELECT cost_scope,cost_limit_units,call_limit,token_limit "
                        "FROM provider_job_caps_v1 WHERE job_id=?",
                        (run_id,),
                    ).fetchone()
                )
                rows = [
                    tuple(row)
                    for row in db.execute(
                        "SELECT attempt_id,state,wire_sha,conflict FROM provider_attempts_v1 "
                        "WHERE job_id=? ORDER BY rowid",
                        (run_id,),
                    )
                ]
                return cap, rows

        def read(run_id):
            principal = cloud_auth.resolve_session(fixture.raw)
            assert principal is not None
            token = cloud_auth._CURRENT_PRINCIPAL.set(principal)
            try:
                return rs._read(path, run_id)
            finally:
                cloud_auth._CURRENT_PRINCIPAL.reset(token)

        profile = {
            "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
            "SIGMA_RESEARCH_ITERATION_CONTRACT": "paired-v1",
            "SIGMA_RESEARCH_ITERATION_POLICY": "legacy-v1",
            "SIGMA_RESEARCH_SCHEDULE_POLICY": "legacy-v1",
            "SIGMA_RESEARCH_CONTEXT_POLICY": "targeted-v1",
            "SIGMA_OBLIGATION_ATTENTION": "attention-v2",
            "SIGMA_OBLIGATION_ATTENTION_LIMIT": "2",
            "SIGMA_OBLIGATION_MODEL_CURATION": "true",
            "SIGMA_CURATION_MINIMUM_CHANGED_ROWS": "2",
        }
        task = None
        with (
            patch.dict(os.environ, profile),
            patch.object(cloud_auth, "current_principal", fixture.real_principal),
            patch.object(cloud_workspaces, "workspace_for_subject", return_value=workspace),
            patch.object(api, "_PROVIDER_RELEASE_READY", True),
            patch.object(registration, "research_resolver", side_effect=resolver),
            patch.object(rs, "select_method_sources", return_value=catalog),
            patch.object(OptimizationConfig, "for_new_session", return_value=OptimizationConfig()),
            patch.object(rs, "auth_context", side_effect=AssertionError("Legacy auth")),
            patch.object(rs, "configuration", side_effect=AssertionError("Legacy configuration")),
            patch.object(chat, "respond", side_effect=AssertionError("Legacy supervisor")),
            patch.object(research_auxiliary_ingress, "dispatch_openai", side_effect=adapter),
            patch.object(research_role_ingress, "dispatch_openai", side_effect=adapter),
            patch.object(chat, "dispatch_openai", side_effect=adapter),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://localhost:9999",
                cookies={"sigma_session": fixture.raw},
                headers={"Origin": "http://localhost:9999"},
            ) as client:
                prefix = "/api/ai/providers"
                inventory = await client.get(prefix)
                self.assertEqual(inventory.status_code, 200, inventory.text)
                selected = await client.post(
                    prefix + "/select",
                    json={
                        "operation_id": str(uuid4()),
                        "expected_revision": inventory.json()["revision"],
                        "connection_id": sponsored,
                    },
                )
                self.assertEqual(selected.status_code, 200, selected.text)
                models = await client.get(f"{prefix}/{sponsored}/models")
                self.assertEqual(models.status_code, 200, models.text)
                preference = await client.put(
                    f"{prefix}/{sponsored}/preferences",
                    json={
                        "operation_id": str(uuid4()),
                        "expected_revision": models.json()["revision"],
                        "model_id": "gpt-6.1-sol",
                        "thinking_id": "high",
                    },
                )
                self.assertEqual(preference.status_code, 200, preference.text)
                endpoint = "/api/projects/research-sessions"
                payload = {
                    "path": path,
                    "strategy_id": strategy.id,
                    "expected_project_id": project_id,
                    "expected_binding": sponsored,
                    "idempotency_key": str(uuid4()),
                    "session_settings": {"turn_limit": 2, "supervisor_mode": "none"},
                }
                try:
                    start = await client.post(endpoint + "/start", json=payload)
                    self.assertEqual(start.status_code, 200, start.text)
                    run_id = start.json()["id"]
                    task = rs._tasks[run_id]
                    waiter = asyncio.create_task(reached_second_pair.wait())
                    try:
                        await asyncio.wait(
                            {task, waiter}, timeout=30, return_when=asyncio.FIRST_COMPLETED
                        )
                        state = read(run_id)
                        self.assertTrue(
                            reached_second_pair.is_set(),
                            (
                                state.get("status"),
                                state.get("message"),
                                [(row.get("role"), row.get("status")) for row in state["steps"]],
                                snapshot(run_id),
                                sends,
                                transport_failures,
                            ),
                        )
                        self.assertFalse(transport_failures)
                    finally:
                        waiter.cancel()
                        await asyncio.gather(waiter, return_exceptions=True)
                    control = f"{endpoint}/{run_id}/control"
                    stopped = await client.post(control, json={"path": path, "action": "stop"})
                    self.assertEqual(stopped.status_code, 200, stopped.text)
                    await asyncio.gather(task, return_exceptions=True)
                    saved = read(run_id)
                    cap, claims = snapshot(run_id)
                    self.assertEqual(cap[2:], (budget.call_limit, budget.token_limit))
                    self.assertEqual(len(saved["artifacts"]), 1)
                    self.assertTrue(saved["obligation_attention"]["model_curation_enabled"])
                    self.assertEqual(saved["supervisor_reviews"][0]["status"], "completed")
                    attempts = saved.get("obligation_curation_attempts", [])
                    names = [name for _, name, _ in sends]
                    self.assertEqual(
                        names[:3],
                        ["research_investigator", "research_skeptic", "research_supervisor"],
                    )
                    if scenario == "insufficient":
                        self.assertEqual(attempts, [])
                        self.assertEqual(len(sends), 3)
                    else:
                        self.assertEqual(len(attempts), 1)
                        self.assertEqual(names[-1], "administrative_obligation_curation")
                        attempt = attempts[0]
                        expected = "settled" if scenario == "settled" else "registered_unknown"
                        self.assertEqual(attempt["attempt_status"], expected)
                        if scenario == "settled":
                            observation = attempt["inference_observation"]
                            self.assertEqual(observation["funding"], "sponsored")
                            self.assertEqual(observation["connection_id"], sponsored)
                        self.assertEqual(
                            claims[-1],
                            (
                                sends[-1][0],
                                "settled" if scenario == "settled" else "unknown",
                                sends[-1][2],
                                0,
                            ),
                        )
                    resumed = True
                    result = await client.post(control, json={"path": path, "action": "resume"})
                    self.assertEqual(result.status_code, 200, result.text)
                    task = rs._tasks.get(run_id)
                    if task is not None:
                        await asyncio.wait_for(task, timeout=30)
                    final = read(run_id)
                    final_cap, final_claims = snapshot(run_id)
                    self.assertEqual(final_cap, cap)
                    self.assertEqual(final_claims[: len(claims)], claims)
                    self.assertEqual(final.get("obligation_curation_attempts", []), attempts)
                    self.assertEqual(len(final["artifacts"]), 2)
                    self.assertFalse(transport_failures)
                    self.assertTrue(second_role_seen)
                    self.assertEqual(
                        [name for _, name, _ in sends].count("administrative_obligation_curation"),
                        0 if scenario == "insufficient" else 1,
                    )
                    self.assertEqual(
                        [(attempt, wire) for attempt, _, wire, _ in final_claims],
                        [(attempt, wire) for attempt, _, wire in sends],
                    )
                finally:
                    if task is not None and not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
