"""Bounded gateway research and paper conformance through registered HTTP paths."""

import asyncio
import hashlib
import json
import os
import unittest
from collections.abc import Mapping
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import httpx
import test_gateway_adapter_1461 as gateway_fixture
import test_provider_sponsored_route_1340 as sponsored_fixture
import test_registered_paper_http_acceptance_1341 as paper_fixture
from fastapi import Depends, FastAPI
from research_sessions_part1 import investigation, skeptic
from test_gateway_adapter_1461 import (
    FIXTURE_TOKEN,
    FIXTURE_URL,
    FixtureGatewayAdapter,
    response_stream,
)

from sigma import (
    api,
    chat,
    cloud_auth,
    cloud_research,
    cloud_workspaces,
    projects,
    research_sessions,
)
from sigma.context_optimization import OptimizationConfig
from sigma.inference_adapter import (
    GatewayExchange,
    InferenceBinding,
    Limits,
    WireAdmission,
    admit_wire,
)
from sigma.provider_registration import ExecutionBudget, ProviderRegistration
from sigma.provider_router import _authorized, _inventory


class DomainGatewayAdapter(FixtureGatewayAdapter):
    """Only the synthetic provider edge is replaced; no authority is mocked."""

    def prepare(
        self, binding: InferenceBinding, payload: Mapping[str, Any], limits: Limits
    ) -> WireAdmission:
        assert binding.model in ("vendor-a/model", "vendor-b/model")
        assert payload["model"] == binding.model
        assert payload["reasoning"] == {"effort": binding.effort}
        assert payload["stream"] is True
        assert type(payload["max_output_tokens"]) is int
        body = httpx.Request("POST", FIXTURE_URL, json=dict(payload)).content
        return admit_wire(binding, body, limits)

    async def send(
        self,
        wire: WireAdmission,
        *,
        token: str,
        limits: Limits,
        transport: httpx.AsyncBaseTransport | None,
    ) -> GatewayExchange:
        assert token == FIXTURE_TOKEN
        assert transport is None
        return await super().send(
            wire,
            token=token,
            limits=limits,
            transport=httpx.MockTransport(lambda req: self.handler(wire, req)),
        )

    def handler(self, wire: WireAdmission, request: httpx.Request) -> httpx.Response:
        raise AssertionError("No fixture provider response installed")


def make_domain_fixture(method):
    class DomainFixture(sponsored_fixture.SponsoredRouteTests):
        async def asyncSetUp(self):
            self.real_principal = cloud_auth.current_principal
            await super().asyncSetUp()
            self.adapter = DomainGatewayAdapter()
            self.gateway = replace(
                gateway_fixture.RegisteredGatewayPathTests.make_registration(self.adapter),
                reviewed_input_capacity=100000,
                # Fixture-only token evidence: the simulated edge reports 10 input
                # tokens. This is not a production tokenizer or capacity estimate.
                reviewed_input_bound=lambda _wire: 16,
            )
            self.registration = ProviderRegistration(
                Path(self.view.path).parent, gateway_registration=self.gateway
            )
            self.store = self.registration.store
            self.snapshot = self.registration.snapshot_fence(self.browser)
            self.connection = self.gateway.connection_id(self.owner)

        async def select_gateway(self):
            current = self.store.initialize(self.owner)
            async with self.snapshot(self.session, self.connection) as snapshot:
                _inventory(self.store, self.session, snapshot)
                capability, evidence = next(
                    row for row in snapshot.models if row[0].model_id == "vendor-a/model"
                )
                selected = self.store.mutate(
                    self.owner,
                    self.browser.generation,
                    str(uuid4()),
                    action="select",
                    expected_revision=current.revision,
                    connection_id=self.connection,
                    verified_connections=_authorized(snapshot),
                )
                self.assertEqual(selected["status"], "applied")
                preference = self.store.mutate(
                    self.owner,
                    self.browser.generation,
                    str(uuid4()),
                    action="preference",
                    expected_revision="0",
                    connection_id=self.connection,
                    verified_connections=_authorized(snapshot),
                    model_id="vendor-a/model",
                    thinking_id="medium",
                    transport_mode="gateway",
                    current_scope=snapshot.scope,
                    capability=capability,
                    evidence=evidence,
                    expected_selection_revision=selected["revision"],
                )
                self.assertEqual(preference["status"], "applied")

    return DomainFixture(method)


def terminal(wire, request, answer):
    assert str(request.url) == FIXTURE_URL
    assert request.headers["Authorization"] == "Bearer " + FIXTURE_TOKEN
    with cloud_research._transaction() as db:
        row = db.execute(
            "SELECT state,wire_sha,funding,wire_bytes,input_bound "
            "FROM provider_attempts_v1 WHERE attempt_id=?",
            (wire.binding.attempt_id,),
        ).fetchone()
        assert tuple(row)[:3] == ("intent", hashlib.sha256(request.content).hexdigest(), "api_key")
        assert row["wire_bytes"] == len(request.content)
        assert 10 <= row["input_bound"] < row["wire_bytes"]
    return httpx.Response(
        200,
        headers={"Content-Type": "text/event-stream"},
        text=response_stream(wire.binding.model, effort=wire.binding.effort, text_output=answer),
    )


class GatewayDomainConformance(unittest.IsolatedAsyncioTestCase):
    async def test_signed_in_compiler_pair_and_resume(self):
        rs = research_sessions
        fixture = make_domain_fixture("test_registered_router_and_research_claim")
        await fixture.asyncSetUp()
        self.addCleanup(fixture.doCleanups)
        await fixture.select_gateway()
        workspace = cloud_workspaces.current()
        assert workspace is not None
        path, project_id = fixture.view.path, fixture.view.project.id
        strategy = projects.create_strategy(
            path, "Independent approach", "Check synthetic boundary conditions."
        ).project.strategies[0]
        rs.save_limits(path, {**rs.DEFAULT_LIMITS, "research_rounds": 2, "model_calls": 4})
        budget = ExecutionBudget(
            8, 1000000, Decimal(4), "metered", Limits(30, 500000, 1000000, 4000)
        )
        app = FastAPI()
        app.exception_handlers.update(api.app.exception_handlers)
        app.router.routes.extend(api.app.router.routes)
        app.include_router(fixture.registration.router())
        app.state.provider_registration = fixture.registration
        app.state.provider_registration_enabled = True
        app.middleware("http")(api.local_browser_only)

        async def policy(browser, candidate_project, candidate_path, operation, operation_id):
            self.assertEqual(browser, fixture.browser)
            self.assertEqual((candidate_project, candidate_path), (project_id, path))
            self.assertIn(operation, ("start", "resume"))
            self.assertTrue(operation_id)
            return budget

        app.state.registered_execution_budget_policy = policy
        excerpt = "Inspect assumptions and independently test boundary conditions."
        digest = hashlib.sha256(excerpt.encode()).hexdigest()
        url = "https://example.org/proof"
        catalog = {
            "version": "methodology-catalog-v2",
            "status": "selected",
            "mode": "mathematical",
            "branch": None,
            "selection_key": "fixture-guides",
            "sources": [
                {
                    "id": "proof",
                    "tier": "discipline",
                    "title": "Proof methods",
                    "url": url,
                    "notes": "Check base cases.",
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
        guidance = "Check boundary cases and independent counterexamples."
        sends = []
        reached = asyncio.Event()
        resumed = False
        original_resolver = fixture.registration.research_resolver

        def resolver(browser, trusted_budget):
            resolve = original_resolver(browser, trusted_budget)

            async def gated(identity):
                if identity.role == "investigator" and identity.cycle == 2 and not resumed:
                    reached.set()
                    await asyncio.Event().wait()
                return await resolve(identity)

            return gated

        def handler(wire, request):
            body = json.loads(request.content)
            name = body.get("text", {}).get("format", {}).get("name")
            if name == "research_reference_compilation":
                self.assertFalse(sends)
                answer = {
                    "guidance": guidance,
                    "selected_source_ids": ["proof"],
                    "omitted_source_ids": [],
                    "rationale": "Relevant method.",
                }
            elif name in ("research_investigator", "research_skeptic"):
                text = body["input"]
                if isinstance(text, list):
                    text = text[0]["content"]
                self.assertIn(guidance, text)
                cycle = json.loads(text)["cycle"]
                answer = investigation(cycle) if name == "research_investigator" else skeptic(cycle)
                answer["context_requests"] = []
            else:
                name = "research_supervisor"
                answer = {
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
            sends.append((wire.binding.attempt_id, name))
            return terminal(wire, request, json.dumps(answer))

        def read(run_id):
            token = cloud_auth._CURRENT_PRINCIPAL.set(fixture.principal)
            try:
                return rs._read(path, run_id)
            finally:
                cloud_auth._CURRENT_PRINCIPAL.reset(token)

        def ledger(run_id):
            with cloud_research._transaction() as db:
                return [
                    tuple(row)
                    for row in db.execute(
                        "SELECT attempt_id,state,wire_sha,receipt_digest,held_units,charged_units "
                        "FROM provider_attempts_v1 WHERE job_id=? ORDER BY rowid",
                        (run_id,),
                    )
                ]

        profile = {
            "SIGMA_REFERENCE_COMPILATION_ENABLED": "true",
            "SIGMA_RESEARCH_ITERATION_CONTRACT": "paired-v1",
            "SIGMA_RESEARCH_ITERATION_POLICY": "legacy-v1",
            "SIGMA_RESEARCH_SCHEDULE_POLICY": "legacy-v1",
            "SIGMA_RESEARCH_CONTEXT_POLICY": "targeted-v1",
            "SIGMA_OBLIGATION_MODEL_CURATION": "false",
        }
        task = None
        with (
            patch.dict(os.environ, profile),
            patch.object(fixture.adapter, "handler", side_effect=handler),
            patch.object(cloud_auth, "current_principal", fixture.real_principal),
            patch.object(cloud_workspaces, "workspace_for_subject", return_value=workspace),
            patch.object(api, "_PROVIDER_RELEASE_READY", True),
            patch.object(fixture.registration, "research_resolver", side_effect=resolver),
            patch.object(rs, "select_method_sources", return_value=catalog),
            patch.object(OptimizationConfig, "for_new_session", return_value=OptimizationConfig()),
            patch.object(rs, "auth_context", side_effect=AssertionError("Legacy auth")),
            patch.object(rs, "configuration", side_effect=AssertionError("Legacy configuration")),
            patch.object(chat, "respond", side_effect=AssertionError("Legacy supervisor")),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://localhost:9999",
                cookies={"sigma_session": fixture.raw},
                headers={"Origin": "http://localhost:9999"},
            ) as client:
                endpoint = "/api/projects/research-sessions"
                payload = {
                    "path": path,
                    "strategy_id": strategy.id,
                    "expected_project_id": project_id,
                    "expected_binding": fixture.connection,
                    "idempotency_key": str(uuid4()),
                    "session_settings": {"turn_limit": 2, "supervisor_mode": "none"},
                }
                try:
                    start = await client.post(endpoint + "/start", json=payload)
                    self.assertEqual(start.status_code, 200, start.text)
                    run_id = start.json()["id"]
                    task = rs._tasks[run_id]
                    waiter = asyncio.create_task(reached.wait())
                    try:
                        await asyncio.wait(
                            {task, waiter}, timeout=30, return_when=asyncio.FIRST_COMPLETED
                        )
                        self.assertTrue(reached.is_set(), read(run_id).get("message"))
                    finally:
                        waiter.cancel()
                        await asyncio.gather(waiter, return_exceptions=True)
                    control = f"{endpoint}/{run_id}/control"
                    stopped = await client.post(control, json={"path": path, "action": "stop"})
                    self.assertEqual(stopped.status_code, 200, stopped.text)
                    await asyncio.gather(task, return_exceptions=True)
                    saved = read(run_id)
                    before = ledger(run_id)
                    self.assertEqual(saved["reference_compilation"]["status"], "completed")
                    self.assertEqual(len(saved["artifacts"]), 1)
                    self.assertTrue(before and all(row[1] == "settled" for row in before))
                    resumed = True
                    response = await client.post(control, json={"path": path, "action": "resume"})
                    self.assertEqual(response.status_code, 200, response.text)
                    task = rs._tasks[run_id]
                    await asyncio.wait_for(task, timeout=30)
                    final = read(run_id)
                    self.assertEqual(final["reference_compilation"], saved["reference_compilation"])
                    self.assertEqual(final["artifacts"][:1], saved["artifacts"])
                    self.assertEqual(len(final["artifacts"]), 2, final.get("message"))
                    after = ledger(run_id)
                    self.assertEqual(after[: len(before)], before)
                    self.assertTrue(all(row[1] == "settled" for row in after))
                    names = [name for _, name in sends]
                    self.assertEqual(names.count("research_reference_compilation"), 1)
                    self.assertEqual(names.count("research_investigator"), 2)
                    self.assertEqual(names.count("research_skeptic"), 2)
                    self.assertEqual(len({attempt for attempt, _ in sends}), len(sends))
                finally:
                    if task is not None and not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)

    async def test_registered_paper_continuation_and_auxiliary(self):
        outer = self

        class PaperHarness(paper_fixture.RegisteredPaperHTTPAcceptance):
            def make_fixture(self):
                return make_domain_fixture("test_registered_paper_rejects_inflated_output_cap")

            async def select_fixture(self, fixture):
                await fixture.select_gateway()

            def provider_transport(self, fixture, respond):
                def handler(wire, request):
                    stage = json.loads(request.content)["text"]["format"]["name"]
                    return terminal(wire, request, respond(stage))

                return patch.object(fixture.adapter, "handler", side_effect=handler)

            def assert_provider_rows(self, rows, fixture, db):
                outer.assertTrue(rows)
                for row in rows:
                    outer.assertEqual(
                        tuple(row)[4:], ("settled", "api_key", 10, 4, "terminal", 10, 4)
                    )
                    observed = db.execute(
                        "SELECT g.observed_served_model,g.observed_served_effort "
                        "FROM provider_attempts_v1 p JOIN provider_receipt_gateway_evidence_v1 g "
                        "ON g.attempt_id=p.attempt_id AND g.digest=p.receipt_digest WHERE p.attempt_id=?",
                        (row[3],),
                    ).fetchone()
                    outer.assertEqual(tuple(observed), ("vendor-a/model", "medium"))

        harness = PaperHarness("test_generation_score_explanation_and_cached_http_replay")
        await harness.exercise_paper(
            recover_score=True,
            real_pdf=bool(os.environ.get("SIGMA_TECTONIC") and os.environ.get("SIGMA_STATE_DIR")),
        )

    async def test_registered_workspace_chat_and_replay(self):
        fixture = make_domain_fixture("test_registered_router_and_research_claim")
        await fixture.asyncSetUp()
        self.addCleanup(fixture.doCleanups)
        await fixture.select_gateway()
        workspace = cloud_workspaces.current()
        assert workspace is not None
        with cloud_research._transaction() as db:
            db.execute("DELETE FROM jobs WHERE session_id=?", (fixture.run_id,))
        budget = ExecutionBudget(
            1, 1000000, Decimal(4), "metered", Limits(30, 500000, 1000000, 4000)
        )
        application = FastAPI()
        application.exception_handlers.update(api.app.exception_handlers)
        application.router.routes.extend(api.app.router.routes)
        application.include_router(
            fixture.registration.router(), dependencies=[Depends(api.cloud_workspace_scope)]
        )
        application.middleware("http")(cloud_auth.middleware)
        application.state.provider_registration = fixture.registration
        application.state.provider_registration_enabled = True
        sends = []

        async def policy(browser, operation):
            self.assertEqual(browser, fixture.browser)
            self.assertEqual(operation.workspace_id, workspace.workspace_id)
            return budget

        application.state.registered_workspace_budget_policy = policy

        def handler(wire, request):
            self.assertEqual(wire.binding.connection_id, fixture.connection)
            self.assertEqual(wire.binding.owner, fixture.owner)
            self.assertIn("Gateway workspace question", str(json.loads(request.content)["input"]))
            sends.append(wire.binding.attempt_id)
            return terminal(wire, request, "Gateway workspace reply")

        def events(response):
            self.assertEqual(response.status_code, 200, response.text)
            return [
                json.loads(line.removeprefix("data: "))
                for line in response.text.splitlines()
                if line.startswith("data: ")
            ]

        with (
            patch.object(api, "_PROVIDER_RELEASE_READY", True),
            patch.object(cloud_auth, "current_principal", fixture.real_principal),
            patch.object(cloud_workspaces, "workspace_for_subject", return_value=workspace),
            patch.object(fixture.adapter, "handler", side_effect=handler),
            patch.object(chat, "configuration", side_effect=AssertionError("Legacy configuration")),
            patch.object(chat, "auth_context", side_effect=AssertionError("Legacy auth")),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=application),
                base_url="http://localhost:9999",
                headers={"Origin": "http://localhost:9999"},
                cookies={"sigma_session": fixture.raw},
            ) as client:
                config = await client.get("/api/chat/config")
                self.assertEqual(config.status_code, 200, config.text)
                self.assertEqual(config.json()["binding"], fixture.connection)
                opened = await client.post("/api/chat/session")
                self.assertEqual(opened.status_code, 200, opened.text)
                turn = {
                    "conversation_id": opened.json()["conversation_id"],
                    "model": "vendor-a/model",
                    "reasoning_effort": "medium",
                    "expected_binding": fixture.connection,
                    "research_objective": "Gateway workspace question",
                    "operation_id": str(uuid4()),
                    "speaker": "ai_1",
                    "messages": [{"speaker": "human", "text": "Gateway workspace question"}],
                }
                result = events(await client.post("/api/chat/turn", json=turn))
                self.assertEqual(
                    result[-1], {"type": "complete", "text": "Gateway workspace reply"}
                )
                replay = events(await client.post("/api/chat/turn", json=turn))
                self.assertEqual(replay[-1], result[-1])
                self.assertEqual(len(sends), 1)
        with cloud_research._transaction() as db:
            row = db.execute(
                "SELECT state,funding,operation_id FROM provider_attempts_v1 WHERE attempt_id=?",
                (sends[0],),
            ).fetchone()
            self.assertEqual(tuple(row), ("settled", "api_key", turn["operation_id"]))


if __name__ == "__main__":
    unittest.main()
