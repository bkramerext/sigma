"""Signed-in mixed-provider research acceptance; no real inference network."""

import asyncio
import hashlib
import json
import tempfile
import unittest
from copy import deepcopy
from dataclasses import asdict, replace
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
import httpx2
from fastapi import Depends, FastAPI, Request
from research_sessions_part1 import investigation, provider_response, skeptic
from test_registered_gemini_paper_http_1341 import make_gemini_fixture

from sigma import (
    api,
    chat,
    cloud_auth,
    cloud_research,
    cloud_workspaces,
    login_sessions,
    project_transfer,
    projects,
    provider_router,
    research_role_ingress,
    research_sessions,
)
from sigma.cloud_auth import current_principal as real_current_principal
from sigma.context_optimization import OptimizationConfig, wire_context
from sigma.inference_adapter import Limits, dispatch_openai
from sigma.inference_vertex import dispatch_vertex, dispatch_vertex_raw
from sigma.provider_accounting import maximum_liability
from sigma.provider_admission import _read_tariff, _units, historical_binding
from sigma.provider_inventory import opaque_connection_id
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_registration import ExecutionBudget
from sigma.provider_release_policy import OrdinaryExecutionBudgetPolicy
from sigma.provider_settlement_proof import read_research_settlement
from sigma.research_adaptive_iteration_records import _committed_pairs
from sigma.research_admitted_evidence import FIELD, accepted_evidence, settled_evidence
from sigma.research_iteration import AcceptedRole, PairObservation, Scope


class MixedResearchHTTP(unittest.IsolatedAsyncioTestCase):
    async def test_registered_switch_and_resume(self):
        await self._exercise_mixed_recovery(unknown_vertex=False, recipient_acceptance=True)

    async def test_ordinary_budget_switch_and_resume(self):
        await self._exercise_mixed_recovery(unknown_vertex=False, ordinary=True)

    async def test_registered_switch_and_resume_retains_unknown_vertex_liability(self):
        await self._exercise_mixed_recovery(unknown_vertex=True)

    async def test_optimized_registered_switch_with_unknown_liability(self):
        await self._exercise_mixed_recovery(
            unknown_vertex=True, optimization=OptimizationConfig(compact_json=True)
        )

    async def test_default_compression_without_local_tokenizer_switch_and_resume(self):
        with patch.object(wire_context, "counter_for_model", return_value=None):
            await self._exercise_mixed_recovery(
                unknown_vertex=False, optimization=OptimizationConfig.for_new_session()
            )

    async def _exercise_mixed_recovery(
        self, *, unknown_vertex, optimization=None, recipient_acceptance=False, ordinary=False
    ):
        optimization = optimization if optimization is not None else OptimizationConfig()
        fixture = make_gemini_fixture()
        fixture.bounded_first_call = ordinary
        if ordinary:
            fixture.selected_model = "gemini-3.7-flash"
            fixture.selected_effort = "low"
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
        application.include_router(
            registration.router(), dependencies=[Depends(api.cloud_workspace_scope)]
        )
        application.state.provider_registration = registration
        application.state.provider_registration_enabled = True
        application.middleware("http")(cloud_auth.middleware)
        budget = ExecutionBudget(
            6, 20000000, Decimal(100), "all_provider", Limits(30, 500000, 1000000, 4000)
        )

        recipient_authority = None
        ordinary_policy = OrdinaryExecutionBudgetPolicy(registration)
        original_budget = budget

        async def policy(browser, candidate_project, candidate_path, operation, operation_id):
            nonlocal budget, original_budget
            if browser == fixture.browser:
                self.assertEqual((candidate_project, candidate_path), (project_id, path))
            else:
                self.assertEqual(
                    (browser.owner, candidate_project, candidate_path), recipient_authority
                )
            self.assertIn(operation, ("start", "resume"))
            self.assertTrue(operation_id)
            if ordinary:
                resolved = await ordinary_policy(
                    browser, candidate_project, candidate_path, operation, operation_id
                )
                if operation == "start" and not resumed:
                    budget = original_budget = resolved
                elif operation == "resume":
                    self.assertEqual(resolved, original_budget)
                return resolved
            return budget

        application.state.registered_execution_budget_policy = policy
        routes = {}
        sends = []
        role_inputs = {}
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
            if identity.role in ("investigator", "skeptic"):
                payload = json.loads(request.content)
                self.assertNotIn("previous_response_id", payload)
                actual = (
                    payload["contents"][0]["parts"][0]["text"]
                    if binding.family == "vertex"
                    else payload["input"]
                )
                self.assertIsInstance(actual, str)
                canonical = wire_context.canonical_text(actual)
                wire_context.verify_context(canonical, actual, optimization)
                role_inputs[binding.attempt_id] = (canonical, actual)
                if identity.role == "skeptic":
                    self.assertIn(investigation(identity.cycle)["claim"], canonical)
            elif identity.role == "supervisor":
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
                usage = {
                    "promptTokenCount": 120,
                    "candidatesTokenCount": 80,
                    "totalTokenCount": 200,
                    "thoughtsTokenCount": 0,
                    "cachedContentTokenCount": 0,
                }
                if ordinary:
                    self.assertEqual(binding.model, fixture.selected_model)
                    self.assertEqual(binding.effort, fixture.selected_effort)
                    del usage["cachedContentTokenCount"]
                if unknown_vertex and routes[binding.attempt_id].role == "skeptic":
                    # Cache eligibility is now proven for short prompts. Use
                    # an eligible-length prompt to exercise truly unknown cost.
                    usage["promptTokenCount"] = 4096
                    usage["totalTokenCount"] = 4096 + usage["candidatesTokenCount"]
                    del usage["cachedContentTokenCount"]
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
                        "usageMetadata": usage,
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
                    "thinking_id": fixture.selected_effort if connection == vertex else "high",
                },
            )
            self.assertEqual(preference.status_code, 200, preference.text)
            self.assertEqual(preference.json()["status"], "applied")

        task = None
        with (
            patch.object(cloud_auth, "current_principal", real_current_principal),
            patch.object(cloud_workspaces, "workspace_for_subject", return_value=workspace),
            patch.object(api, "_PROVIDER_RELEASE_READY", True),
            patch.object(registration, "research_resolver", side_effect=resolver),
            patch.object(OptimizationConfig, "for_new_session", return_value=optimization),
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
                    await select(client, vertex, fixture.selected_model)
                    proceed.set()
                    await asyncio.wait_for(restart.wait(), timeout=30)
                    control = f"{url}/{run_id}/control"
                    stopped = await client.post(control, json={"path": path, "action": "stop"})
                    self.assertEqual(stopped.status_code, 200, stopped.text)
                    await asyncio.gather(task, return_exceptions=True)
                    self.assertEqual(len(sends), 3)

                    def ledger_snapshot():
                        with cloud_research._transaction() as db:
                            caps = db.execute(
                                "SELECT cost_scope,cost_limit_units,call_limit,token_limit "
                                "FROM provider_job_caps_v1 WHERE job_id=?",
                                (run_id,),
                            ).fetchone()
                            rows = db.execute(
                                "SELECT p.*,c.status AS call_status,c.amount_usd,"
                                "c.maximum_liability_usd,c.token_reservation "
                                "FROM provider_attempts_v1 p JOIN calls c "
                                "ON c.call_id=p.attempt_id WHERE p.job_id=? ORDER BY p.rowid",
                                (run_id,),
                            ).fetchall()
                            assert caps is not None
                            return tuple(caps), [dict(row) for row in rows]

                    original_cap, before = ledger_snapshot()
                    self.assertEqual(len(before), 3)
                    self.assertEqual(
                        original_cap,
                        (
                            original_budget.cost_scope,
                            cloud_research._ceiling_units(original_budget.cost_limit or Decimal(0)),
                            original_budget.call_limit,
                            original_budget.token_limit,
                        ),
                    )
                    self.assertEqual(
                        [row["state"] for row in before],
                        ["settled", "unknown" if unknown_vertex else "settled", "settled"],
                    )
                    if unknown_vertex:
                        hold = before[1]
                        self.assertEqual(hold["funding"], "google_project")
                        self.assertEqual(hold["call_status"], "unknown")
                        self.assertIsNone(hold["charged_units"])
                        self.assertIsNone(hold["receipt_digest"])
                        self.assertEqual(hold["conflict"], 0)
                        self.assertEqual(hold["amount_usd"], 0)
                        self.assertEqual(hold["maximum_liability_usd"], 0)
                        with cloud_research._transaction() as db:
                            terminal = db.execute(
                                "SELECT state,input_tokens,output_tokens,cached_input_tokens,"
                                "reasoning_output_tokens,invalid FROM provider_receipt_evidence_v1 "
                                "WHERE attempt_id=? AND state='terminal'",
                                (hold["attempt_id"],),
                            ).fetchall()
                        self.assertEqual(
                            [tuple(row) for row in terminal], [("terminal", 4096, 80, None, 0, 0)]
                        )
                        self.assertEqual(
                            hold["held_units"],
                            _units(
                                maximum_liability(
                                    _read_tariff(hold["tariff"]),
                                    hold["input_bound"],
                                    hold["output_bound"],
                                )
                            ),
                        )
                        self.assertEqual(
                            hold["token_reservation"], hold["input_bound"] + hold["output_bound"]
                        )
                    token = cloud_auth._CURRENT_PRINCIPAL.set(fixture.principal)
                    try:
                        saved_before = rs._read(path, run_id)
                        lifecycle = registration.research_jobs(
                            fixture.browser, budget=budget, funding="sponsored"
                        )
                        verified = lifecycle.verified_budget(path, saved_before)
                        self.assertEqual(verified, budget.auxiliary_budget())
                        self.assertEqual(len(saved_before["artifacts"]), 1)
                        artifact = saved_before["artifacts"][0]
                        checkpoint = artifact["iteration_checkpoint"]
                        roles = [
                            next(
                                step
                                for step in saved_before["steps"]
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

                        scope = Scope(run_id, strategy.id, 2)
                        pair = PairObservation(
                            scope,
                            AcceptedRole(scope, "investigator", "next-investigator"),
                            AcceptedRole(scope, "skeptic", "next-skeptic"),
                        )
                        if unknown_vertex:
                            self.assertEqual(settled(roles[0]), roles[0][FIELD])
                            self.assertIsNotNone(accepted_evidence(roles[1]))
                            self.assertIsNone(settled(roles[1]))
                            self.assertEqual(
                                _committed_pairs(saved_before, pair, settled_reader=settled), []
                            )
                        else:
                            for step in roles:
                                self.assertEqual(settled(step), step[FIELD])
                            self.assertEqual(_committed_pairs(saved_before, pair), [])
                            self.assertEqual(
                                len(_committed_pairs(saved_before, pair, settled_reader=settled)), 1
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
                                tampered = deepcopy(saved_before)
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
                                    "UPDATE provider_attempts_v1 SET state='unknown' "
                                    "WHERE attempt_id=?",
                                    (skeptic_id,),
                                )
                            try:
                                self.assertIsNotNone(accepted_evidence(roles[1]))
                                self.assertIsNone(settled(roles[1]))
                                self.assertEqual(
                                    _committed_pairs(saved_before, pair, settled_reader=settled), []
                                )
                            finally:
                                with cloud_research._transaction() as db:
                                    db.execute(
                                        "UPDATE provider_attempts_v1 SET state=? "
                                        "WHERE attempt_id=?",
                                        (original_state, skeptic_id),
                                    )
                            self.assertEqual(
                                len(_committed_pairs(saved_before, pair, settled_reader=settled)), 1
                            )
                    finally:
                        cloud_auth._CURRENT_PRINCIPAL.reset(token)
                    await select(client, sponsored, "gpt-6.1-sol")
                    if unknown_vertex:
                        budget = replace(original_budget, call_limit=7)
                        denied = await client.post(control, json={"path": path, "action": "resume"})
                        self.assertIn(denied.status_code, (400, 409, 503), denied.text)
                        self.assertEqual(ledger_snapshot(), (original_cap, before))
                        token = cloud_auth._CURRENT_PRINCIPAL.set(fixture.principal)
                        try:
                            self.assertEqual(rs._read(path, run_id), saved_before)
                        finally:
                            cloud_auth._CURRENT_PRINCIPAL.reset(token)
                        self.assertEqual(len(sends), 3)
                        budget = original_budget
                    if ordinary:
                        # A settings edit must not replace the original durable cap.
                        token = cloud_auth._CURRENT_PRINCIPAL.set(fixture.principal)
                        try:
                            rs.save_limits(
                                path,
                                {
                                    **rs.DEFAULT_LIMITS,
                                    "model_calls": 2,
                                    "maximum_estimated_cost_usd": 0.25,
                                },
                            )
                        finally:
                            cloud_auth._CURRENT_PRINCIPAL.reset(token)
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
                    with cloud_research._transaction() as db:
                        rows = db.execute(
                            "SELECT funding,state FROM provider_attempts_v1 "
                            "WHERE job_id=? ORDER BY rowid",
                            (run_id,),
                        ).fetchall()
                    self.assertEqual(
                        [tuple(row) for row in rows],
                        [
                            (funding, "unknown" if unknown_vertex and index == 1 else "settled")
                            for index, (_, funding, _) in enumerate(sends)
                        ],
                    )
                    final_cap, after = ledger_snapshot()
                    self.assertEqual(final_cap, original_cap)
                    self.assertEqual(after[:3], before)
                    if ordinary:
                        self.assertEqual(len(after), 6)
                        self.assertLessEqual(len(after), original_budget.call_limit)
                    else:
                        self.assertEqual(len(after), original_budget.call_limit)
                    replay = await client.post(f"{url}/start", json=payload)
                    self.assertEqual(replay.status_code, 200, replay.text)
                    self.assertEqual(replay.json()["id"], run_id)
                    self.assertEqual(len(sends), 6)
                    self.assertEqual(ledger_snapshot(), (final_cap, after))
                    # ASGI middleware restores its request principal on return.
                    # Historical proof must be read in the verified owner context,
                    # not by the unauthenticated test client task.
                    principal = cloud_auth.resolve_session(fixture.raw)
                    assert principal is not None
                    self.assertEqual(principal.subject, workspace.verified_subject)
                    token = cloud_auth._CURRENT_PRINCIPAL.set(principal)
                    try:
                        self.assertEqual(cloud_auth.current_principal(), principal)
                        if optimization.enabled:
                            final = rs._read(path, run_id)
                            self.assertEqual(
                                final["context_optimization_config"], optimization.snapshot()
                            )
                            for step in final["steps"]:
                                if step["id"] not in role_inputs:
                                    continue
                                self.assertIsNotNone(accepted_evidence(step))
                                canonical, actual = role_inputs[step["id"]]
                                proof = step[FIELD]["context_optimization"]
                                self.assertEqual(proof["config"], optimization.snapshot())
                                self.assertEqual(
                                    proof["baseline_context_sha256"],
                                    hashlib.sha256(canonical.encode()).hexdigest(),
                                )
                                self.assertEqual(
                                    proof["actual_context_sha256"],
                                    hashlib.sha256(actual.encode()).hexdigest(),
                                )
                                self.assertEqual(
                                    proof["baseline_context_bytes"], len(canonical.encode())
                                )
                                self.assertEqual(proof["final_context_bytes"], len(actual.encode()))
                                if optimization.version == 3:
                                    self.assertEqual(proof["status"], "fallback")
                                    self.assertEqual(actual, canonical)
                                else:
                                    self.assertEqual(proof["status"], "applied")
                                    self.assertLess(len(actual.encode()), len(canonical.encode()))
                        final = rs._read(path, run_id)
                        observations = {
                            item["inference_observation"]["attempt_id"]: item[
                                "inference_observation"
                            ]
                            for item in final["steps"] + final.get("supervisor_reviews", [])
                            if "inference_observation" in item
                        }
                        for row in after:
                            proof = read_research_settlement(
                                path=path,
                                project_id=project_id,
                                session_id=run_id,
                                attempt_id=row["attempt_id"],
                                claim_id=row["claim_id"],
                                wire_sha256=row["wire_sha"],
                                family=row["family"],
                                model=row["model"],
                                effort=row["effort"],
                                budget=original_budget.auxiliary_budget(),
                            )
                            if row["state"] == "unknown":
                                self.assertIsNone(proof)
                            else:
                                assert proof is not None, (
                                    row["funding"],
                                    row["state"],
                                    row["conflict"],
                                )
                                self.assertEqual(proof.funding, row["funding"])
                                binding = historical_binding(row["attempt_id"])
                                assert binding is not None
                                observation = observations[row["attempt_id"]]
                                self.assertEqual(observation["funding"], binding.funding)
                                self.assertEqual(
                                    observation["connection_id"], binding.connection_id
                                )
                                self.assertEqual(observation["reasoning_effort"], binding.effort)
                                self.assertEqual(observation["usage"], asdict(proof.usage))
                                self.assertEqual(proof.charged_units, row["charged_units"])
                                self.assertEqual(proof.usage.input_tokens, row["observed_input"])
                                self.assertEqual(proof.usage.output_tokens, row["observed_output"])
                        if not unknown_vertex:
                            payload = json.loads(project_transfer.export_project(path))
                            decoded = project_transfer.decode_bundle(payload)
                            for raw in decoded.values():
                                self.assertNotIn(b"fixture-access", raw)
                                self.assertNotIn(b"fixture-provider-key-123456789", raw)
                            recipient = Path(path).with_name("provenance-recipient.sigma")
                            project_transfer.import_project(payload, recipient)
                            copied = project_transfer.decode_bundle(
                                json.loads(project_transfer.export_project(recipient))
                            )
                            imported = [
                                json.loads(raw)
                                for name, raw in copied.items()
                                if name.startswith("research-sessions/")
                                and name.endswith(".json")
                                and isinstance(json.loads(raw), dict)
                                and json.loads(raw).get("source_session_id") == run_id
                            ]
                            self.assertEqual(len(imported), 1)
                            self.assertNotEqual(imported[0]["id"], run_id)
                            copied_steps = imported[0]["steps"] + imported[0].get(
                                "supervisor_reviews", []
                            )
                            imported_observations = {
                                item["inference_observation"]["attempt_id"]: item[
                                    "inference_observation"
                                ]
                                for item in copied_steps
                                if "inference_observation" in item
                            }
                            self.assertEqual(imported_observations, observations)
                    finally:
                        cloud_auth._CURRENT_PRINCIPAL.reset(token)
                    if recipient_acceptance:
                        bundle = await client.get("/api/projects/export", params={"path": path})
                        self.assertEqual(bundle.status_code, 200, bundle.text)
                        recipient_subject = "verified-portability-recipient"
                        recipient_email = "recipient@example.invalid"
                        recipient_cookie = uuid4().hex
                        recipient_dir = tempfile.TemporaryDirectory()
                        self.addCleanup(recipient_dir.cleanup)
                        recipient_workspace = cloud_workspaces.Workspace(
                            "recipient-workspace",
                            "recipient-hash",
                            Path(recipient_dir.name),
                            recipient_email,
                            recipient_subject,
                        )
                        with cloud_auth._db(cloud_auth.config()) as db:
                            db.execute(
                                "INSERT INTO grants(kind,value,role,active,updated_at) "
                                "VALUES ('email',?,'member',1,?)",
                                (recipient_email, cloud_auth._now()),
                            )
                            login_sessions.issue(
                                db,
                                recipient_cookie,
                                recipient_subject,
                                recipient_email,
                                cloud_auth._now(),
                                persistent=True,
                            )
                        recipient_principal = cloud_auth.resolve_session(recipient_cookie)
                        assert recipient_principal is not None
                        recipient_connection = opaque_connection_id(
                            recipient_subject,
                            "chatgpt_sponsored",
                            "cloud_service_api_key:recipient-hash",
                        )
                        original_sends = list(sends)
                        original_ledger = ledger_snapshot()
                        original_verified = provider_router._verified

                        def verify_recipient_request(request: Request):
                            # Diagnose the actual session fence without exposing cookie material
                            # or replacing authentication with an asserted identity.
                            raw = cloud_auth._raw_session(request, cloud_auth.config())
                            resolved = cloud_auth.resolve_session(raw)
                            current = cloud_auth.current_principal()
                            bound = cloud_workspaces.current()
                            self.assertEqual(
                                {
                                    "cookie": raw == recipient_cookie,
                                    "resolved": resolved == recipient_principal,
                                    "generation": bool(
                                        cloud_auth.verified_provider_session_generation(raw)
                                    ),
                                    "request_principal": (
                                        request.state.cloud_principal.subject == recipient_subject
                                    ),
                                    "context_principal": (
                                        cloud_auth._CURRENT_PRINCIPAL.get() == recipient_principal
                                    ),
                                    "real_accessor": (
                                        cloud_auth.current_principal is real_current_principal
                                    ),
                                    "current": current == recipient_principal,
                                    "role": (
                                        cloud_auth.account_role(resolved) == "member"
                                        if resolved is not None
                                        else False
                                    ),
                                    "workspace": bound == recipient_workspace,
                                },
                                dict.fromkeys(
                                    (
                                        "cookie",
                                        "resolved",
                                        "generation",
                                        "request_principal",
                                        "context_principal",
                                        "real_accessor",
                                        "current",
                                        "role",
                                        "workspace",
                                    ),
                                    True,
                                ),
                            )
                            session = original_verified(request)
                            self.assertEqual(session.owner, recipient_subject)
                            self.assertEqual(
                                BrowserAuthority.verify(raw).generation, session.generation
                            )
                            return session

                        with (
                            patch.object(
                                cloud_workspaces,
                                "workspace_for_subject",
                                side_effect=lambda subject: (
                                    recipient_workspace
                                    if subject == recipient_subject
                                    else workspace
                                ),
                            ),
                            patch.object(
                                provider_router, "_verified", side_effect=verify_recipient_request
                            ),
                        ):
                            async with httpx.AsyncClient(
                                transport=httpx.ASGITransport(app=application),
                                base_url="http://localhost:9999",
                                cookies={"sigma_session": recipient_cookie},
                                headers={"Origin": "http://localhost:9999"},
                            ) as other:
                                inventory = await other.get("/api/ai/providers")
                                self.assertEqual(inventory.status_code, 200, inventory.text)
                                denied = await other.get(
                                    "/api/projects/export", params={"path": path}
                                )
                                self.assertGreaterEqual(denied.status_code, 400)
                                response = await other.post(
                                    "/api/projects/import", json={"bundle": bundle.json()}
                                )
                                self.assertEqual(response.status_code, 201, response.text)
                                recipient_path = response.json()["path"]
                                recipient_id = response.json()["project"]["id"]
                                self.assertNotEqual(recipient_id, project_id)
                                opened = await other.post(
                                    "/api/projects/open", json={"path": recipient_path}
                                )
                                self.assertEqual(opened.status_code, 200, opened.text)
                                recipient_authority = (
                                    recipient_subject,
                                    recipient_id,
                                    recipient_path,
                                )
                                inventory = await other.get("/api/ai/providers")
                                self.assertEqual(inventory.status_code, 200, inventory.text)
                                self.assertNotIn(vertex, inventory.text)
                                self.assertNotIn(sponsored, inventory.text)
                                await select(other, recipient_connection, "gpt-6.1-sol")
                                exported = await other.get(
                                    "/api/projects/export", params={"path": recipient_path}
                                )
                                self.assertEqual(exported.status_code, 200, exported.text)
                                copied = project_transfer.decode_bundle(exported.json())
                                imported_name, imported = next(
                                    (name, json.loads(raw))
                                    for name, raw in copied.items()
                                    if name.startswith("research-sessions/")
                                    and name.endswith(".json")
                                    and isinstance(json.loads(raw), dict)
                                    and json.loads(raw).get("source_session_id") == run_id
                                )
                                self.assertNotEqual(imported["id"], run_id)
                                self.assertEqual(imported["project_id"], recipient_id)
                                imported_observations = {
                                    item["inference_observation"]["attempt_id"]: item[
                                        "inference_observation"
                                    ]
                                    for item in imported["steps"]
                                    + imported.get("supervisor_reviews", [])
                                    if "inference_observation" in item
                                }
                                self.assertEqual(imported_observations, observations)
                                for raw in copied.values():
                                    self.assertNotIn(b"fixture-access", raw)
                                    self.assertNotIn(b"fixture-provider-key-123456789", raw)
                                    self.assertNotIn(b"previous_response_id", raw)
                                with cloud_research._transaction() as db:
                                    self.assertEqual(
                                        db.execute(
                                            "SELECT COUNT(*) FROM calls WHERE workspace_id=?",
                                            (recipient_workspace.workspace_id,),
                                        ).fetchone()[0],
                                        0,
                                    )
                                token = cloud_auth._CURRENT_PRINCIPAL.set(recipient_principal)
                                workspace_token = cloud_workspaces.bind_workspace(
                                    recipient_workspace
                                )
                                try:
                                    for attempt in observations:
                                        self.assertIsNone(historical_binding(attempt))
                                finally:
                                    cloud_workspaces.reset(workspace_token)
                                    cloud_auth._CURRENT_PRINCIPAL.reset(token)
                                # A new recipient job consumes imported scientific findings;
                                # it never adopts the sender's physical job or budget.
                                response = await other.post(
                                    f"{url}/start",
                                    json={
                                        "path": recipient_path,
                                        "strategy_id": strategy.id,
                                        "expected_project_id": recipient_id,
                                        "expected_binding": recipient_connection,
                                        "idempotency_key": str(uuid4()),
                                        "session_settings": {
                                            "turn_limit": 2,
                                            "supervisor_mode": "none",
                                        },
                                    },
                                )
                                self.assertEqual(response.status_code, 200, response.text)
                                recipient_run = response.json()["id"]
                                self.assertNotEqual(recipient_run, run_id)
                                recipient_task = rs._tasks[recipient_run]
                                try:
                                    await asyncio.wait_for(recipient_task, timeout=30)
                                finally:
                                    if not recipient_task.done():
                                        recipient_task.cancel()
                                        await asyncio.gather(recipient_task, return_exceptions=True)
                                exported = await other.get(
                                    "/api/projects/export", params={"path": recipient_path}
                                )
                                self.assertEqual(exported.status_code, 200, exported.text)
                                continued = project_transfer.decode_bundle(exported.json())
                                self.assertEqual(json.loads(continued[imported_name]), imported)
                                new_record = json.loads(
                                    continued[f"research-sessions/{recipient_run}.json"]
                                )
                                self.assertEqual(new_record["status"], "ended")
                                prior_ids = {a["id"] for a in imported["artifacts"]}
                                first_step = new_record["steps"][0]
                                self.assertTrue(
                                    prior_ids & set(first_step["prior_session_artifact_ids"])
                                )
                                self.assertTrue(
                                    any(
                                        artifact["claim_or_question"]
                                        in role_inputs[first_step["id"]][0]
                                        for artifact in imported["artifacts"]
                                    )
                                )
                                new_sends = sends[len(original_sends) :]
                                self.assertEqual(sends[: len(original_sends)], original_sends)
                                self.assertEqual(len(new_sends), 6)
                                for step in new_record["steps"] + new_record.get(
                                    "supervisor_reviews", []
                                ):
                                    observation = step["inference_observation"]
                                    self.assertEqual(observation["funding"], "sponsored")
                                    self.assertEqual(
                                        observation["connection_id"], recipient_connection
                                    )
                                self.assertTrue(
                                    all(funding == "sponsored" for _, funding, _ in new_sends)
                                )
                                self.assertFalse({a for a, _, _ in new_sends} & set(observations))
                                with cloud_research._transaction() as db:
                                    recipient_rows = db.execute(
                                        "SELECT p.attempt_id,p.funding,p.state,p.workspace_id,"
                                        "p.job_id,c.amount_usd FROM provider_attempts_v1 p "
                                        "JOIN calls c ON c.call_id=p.attempt_id "
                                        "WHERE p.workspace_id=? ORDER BY p.rowid",
                                        (recipient_workspace.workspace_id,),
                                    ).fetchall()
                                self.assertEqual(
                                    [row[0] for row in recipient_rows],
                                    [attempt for attempt, _, _ in new_sends],
                                )
                                for row in recipient_rows:
                                    self.assertEqual(
                                        tuple(row)[1:5],
                                        (
                                            "sponsored",
                                            "settled",
                                            recipient_workspace.workspace_id,
                                            recipient_run,
                                        ),
                                    )
                                    self.assertGreater(row[5], 0)
                                self.assertEqual(ledger_snapshot(), original_ledger)
                    self.assertLessEqual(
                        sum(row["token_reservation"] for row in after),
                        original_budget.token_limit,
                    )
                    self.assertLessEqual(
                        sum(
                            row["held_units"]
                            if row["charged_units"] is None
                            else row["charged_units"]
                            for row in after
                        ),
                        original_cap[1],
                    )
                finally:
                    if task is not None and not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
