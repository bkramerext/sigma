"""Registered Vertex compiler and unchanged-proof Resume, offline native wire."""

import asyncio
import hashlib
import json
import os
import time
import unittest
from contextlib import ExitStack, nullcontext, redirect_stdout
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import httpx
import httpx2
from fastapi import FastAPI
from research_sessions_part1 import investigation, skeptic
from test_registered_gemini_paper_http_1341 import make_gemini_fixture

from sigma import (
    ai_store,
    api,
    chat,
    chatgpt_auth,
    cloud_auth,
    cloud_personal,
    cloud_research,
    cloud_workspaces,
    local_model_test_cli,
    openai_connection,
    projects,
    research_auxiliary_ingress,
    research_role_ingress,
    research_sessions,
    session_observability,
)
from sigma.context_optimization import OptimizationConfig
from sigma.inference_adapter import Limits, dispatch_openai
from sigma.inference_vertex import dispatch_vertex, dispatch_vertex_raw
from sigma.provider_admission import _receipt_digest, _receipt_from_row
from sigma.provider_inventory import opaque_connection_id
from sigma.provider_model_test import (
    ModelTestConsent,
    _require_test_cost,
    budget_commitment,
    diagnose_model_test,
    execute_model_test,
    model_test_budget,
    model_test_status,
    reserve_model_test,
    scope_commitment,
)
from sigma.provider_native_claims import _schema as native_workspace_schema
from sigma.provider_openai_authority import context_scope
from sigma.provider_registration import ExecutionBudget, ProviderRegistration
from sigma.provider_router import VerifiedSession, read_selection
from sigma.provider_vertex_models import VERTEX_MODELS
from sigma.provider_workspace_operations import WorkspaceJob, finish_workspace, semantic_digest


class RegisteredVertexCompilerResume(unittest.IsolatedAsyncioTestCase):
    async def test_vertex_compiler_once_then_successful_resume(self):
        await self._exercise_compiler()

    async def test_gemini_role_unknown_outcome_resumes_same_session(self):
        await self._exercise_compiler(bounded=True, role_failure=True)

    async def test_fresh_vertex_compiler_settled_invalid_guidance_stops(self):
        await self._exercise_compiler(compiler_failure="invalid_guidance")

    async def test_fresh_vertex_compiler_malformed_terminal_guidance_stops(self):
        await self._exercise_compiler(compiler_failure="response_not_accepted")

    async def test_fresh_vertex_compiler_rate_limit_unknown_stops(self):
        await self._exercise_compiler(compiler_failure="provider_rate_limited")

    async def test_bounded_36_compiler_once_then_successful_resume(self):
        await self._exercise_compiler(bounded=True)

    async def test_bounded_36_compiler_not_found_preserves_original_hold(self):
        await self._exercise_compiler(bounded=True, compiler_failure="provider_rejected")

    async def test_managed_native_personal_compiler_reaches_investigator(self):
        await self._exercise_native_compiler(unknown=False)

    async def test_managed_native_personal_unknown_compiler_preserves_hold(self):
        await self._exercise_native_compiler(unknown=True)

    async def test_managed_native_first_role_then_vertex_rejection(self):
        await self._exercise_native_compiler(unknown=False, second_failure=True)

    async def test_model_test_reservation_exact_secondary_no_dispatch(self):
        fixture = make_gemini_fixture()
        fixture.bounded_first_call = True
        fixture.selected_model = "gemini-3.6-flash"
        fixture.selected_effort = "medium"
        await fixture.asyncSetUp()
        self.addCleanup(fixture.doCleanups)
        self.addCleanup(fixture.google.tmp.cleanup)
        self.addAsyncCleanup(fixture.google.client.aclose)
        await fixture.select_gemini()
        registration = fixture.registration
        store = registration.store
        browser = fixture.browser
        session = VerifiedSession(browser.owner, browser.generation)
        fence = registration.snapshot_fence(browser)
        primary = await read_selection(store, fence, session)
        budget = model_test_budget(primary)
        consent = ModelTestConsent(
            operation_id=str(uuid4()),
            slot="secondary",
            connection_id=primary.connection_id,
            model=primary.model,
            effort="high",
            mode="standard",
            transport="gemini",
            selection_revision=primary.selection_revision,
            preference_revision=primary.preference_revision,
            budget_commitment=budget_commitment(budget),
            scope_commitment="unconfirmed",
            browser_generation=browser.generation,
            funding="google_project",
            region="global",
            consented=True,
        )
        with self.assertRaises(projects.ProjectError):
            await reserve_model_test(registration, browser, consent)
        workspace = cloud_workspaces.current()
        assert workspace is not None
        app = FastAPI()
        app.include_router(registration.router())
        app.middleware("http")(cloud_auth.middleware)
        with (
            patch.object(cloud_auth, "current_principal", fixture.real_principal),
            patch.object(cloud_workspaces, "workspace_for_subject", return_value=workspace),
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
                chosen = await client.post(
                    prefix + "/select",
                    json={
                        "operation_id": str(uuid4()),
                        "expected_revision": inventory.json()["revision"],
                        "connection_id": fixture.connection,
                        "slot": "secondary",
                    },
                )
                self.assertEqual(chosen.json()["status"], "applied", chosen.text)
                catalog = await client.get(
                    f"{prefix}/{fixture.connection}/models", params={"slot": "secondary"}
                )
                self.assertEqual(catalog.status_code, 200, catalog.text)
                preference = await client.put(
                    f"{prefix}/{fixture.connection}/preferences",
                    json={
                        "operation_id": str(uuid4()),
                        "expected_revision": catalog.json()["revision"],
                        "model_id": fixture.selected_model,
                        "thinking_id": "high",
                        "slot": "secondary",
                    },
                )
                self.assertEqual(preference.json()["status"], "applied", preference.text)
        selected = await read_selection(store, fence, session, slot="secondary")
        self.assertEqual((selected.slot, selected.effort), ("secondary", "high"))
        self.assertEqual(primary.effort, "medium")
        self.assertFalse(selected.require_secondary_absent)
        budget = model_test_budget(selected)
        consent = replace(
            consent,
            selection_revision=selected.selection_revision,
            preference_revision=selected.preference_revision,
            budget_commitment=budget_commitment(budget),
            scope_commitment=scope_commitment(browser, selected, budget, consent.operation_id),
        )

        async def diagnostic_request(method, suffix, **kwargs):
            with (
                patch.object(cloud_auth, "current_principal", fixture.real_principal),
                patch.object(cloud_workspaces, "workspace_for_subject", return_value=workspace),
            ):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://localhost:9999",
                    cookies={"sigma_session": fixture.raw},
                    headers={"Origin": "http://localhost:9999"},
                ) as client:
                    return await client.request(
                        method, "/api/ai/providers/model-test/" + suffix, **kwargs
                    )

        preview = await diagnostic_request(
            "POST", "preview", params={"slot": "secondary", "operation_id": consent.operation_id}
        )
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertIn(
            "no-store",
            {
                directive.strip().lower()
                for directive in preview.headers["cache-control"].split(",")
            },
        )
        self.assertEqual(preview.json()["scope_commitment"], consent.scope_commitment)
        self.assertEqual(preview.json()["effort"], "high")
        self.assertEqual(preview.json()["status"], "cost_bound_unavailable")
        self.assertFalse(preview.json()["execution_available"])
        self.assertEqual(
            Decimal(preview.json()["maximum_reviewed_liability_usd"]), Decimal("1.576704")
        )
        for private in (
            selected.scope.inference_principal,
            selected.scope.billing_project,
            selected.scope.authorization_generation,
            browser.owner,
            browser.generation,
            selected.connection_id,
        ):
            if private:
                self.assertNotIn(private, preview.text)

        diagnosis = await diagnose_model_test(registration, browser, "secondary", str(uuid4()))
        self.assertEqual(diagnosis["model"], selected.model)
        self.assertEqual(diagnosis["effort"], "high")
        self.assertEqual(diagnosis["project_access"]["iam"], "verified")
        self.assertEqual(diagnosis["status"], "cost_bound_unavailable")
        self.assertFalse(diagnosis["generation_verified"])
        self.assertFalse(diagnosis["execution_available"])
        for private in (
            selected.scope.billing_project,
            selected.scope.inference_principal,
            browser.owner,
            selected.connection_id,
        ):
            self.assertNotIn(private, json.dumps(diagnosis))

        with (
            TemporaryDirectory() as root,
            patch.object(local_model_test_cli, "auth_root", return_value=Path(root)),
        ):
            operation_id = str(uuid4())
            with local_model_test_cli.handoff("secondary", operation_id, False, None) as state:
                page = await diagnostic_request("GET", "cli-diagnose", params={"state": state})
                self.assertEqual(page.status_code, 200)
                self.assertIn("Confirm SIGMA account", page.text)
                invalid = await diagnostic_request(
                    "POST", "cli-diagnose", params={"state": state, "confirmation": "wrong"}
                )
                self.assertEqual(invalid.status_code, 404)
                confirmation = semantic_digest((state, browser.owner, browser.generation))
                entered = asyncio.Event()
                release = asyncio.Event()

                async def blocked_diagnosis(*args):
                    entered.set()
                    await release.wait()
                    return await diagnose_model_test(*args)

                params = {"state": state, "confirmation": confirmation}
                with patch(
                    "sigma.provider_model_test.diagnose_model_test",
                    side_effect=blocked_diagnosis,
                ) as diagnose:
                    first = asyncio.create_task(
                        diagnostic_request("POST", "cli-diagnose", params=params)
                    )
                    try:
                        await asyncio.wait_for(entered.wait(), timeout=5)
                        concurrent = await diagnostic_request("POST", "cli-diagnose", params=params)
                        self.assertEqual(concurrent.status_code, 404)
                    finally:
                        release.set()
                        completed = await first
                    diagnose.assert_awaited_once()
                self.assertEqual(completed.status_code, 200, completed.text)
                result = local_model_test_cli._read(
                    local_model_test_cli._directory(state) / "result.json"
                )
                self.assertEqual(result["operation_id"], operation_id)
                self.assertEqual(result["slot"], "secondary")
                self.assertEqual(result["status"], "cost_bound_unavailable")
                self.assertFalse(result["generation_verified"])
                duplicate = await diagnostic_request(
                    "POST", "cli-diagnose", params={"state": state, "confirmation": confirmation}
                )
                self.assertEqual(duplicate.status_code, 404)
                self.assertEqual(
                    {entry.name for entry in local_model_test_cli._directory(state).iterdir()},
                    {"request.json", "claim", "result.json"},
                )
            self.assertEqual(list(Path(root).iterdir()), [])

            with local_model_test_cli.handoff("secondary", operation_id, True, None) as state:
                page = await diagnostic_request("GET", "cli-diagnose", params={"state": state})
                self.assertIn("Read previous status", page.text)
                with patch.object(
                    local_model_test_cli.time, "time", return_value=time.time() + 121
                ):
                    expired = await diagnostic_request(
                        "GET", "cli-diagnose", params={"state": state}
                    )
                    self.assertEqual(expired.status_code, 404)

            def complete_cli(url, **_kwargs):
                state = url.split("state=", 1)[1]
                local_model_test_cli.claim(state)
                local_model_test_cli.publish(state, diagnosis)
                return True

            stdout = StringIO()
            with (
                patch.object(local_model_test_cli, "load_local_config"),
                patch.object(local_model_test_cli, "ordinary_local", return_value=True),
                patch.object(local_model_test_cli.webbrowser, "open", side_effect=complete_cli),
                redirect_stdout(stdout),
            ):
                code = local_model_test_cli.run("secondary", None, None)
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(stdout.getvalue()), diagnosis)
            self.assertEqual(list(Path(root).iterdir()), [])

        def execute_body(preview_data):
            keys = (
                "operation_id",
                "slot",
                "model",
                "effort",
                "mode",
                "transport",
                "funding",
                "region",
                "selection_revision",
                "preference_revision",
                "budget_commitment",
                "scope_commitment",
            )
            return {**{key: preview_data[key] for key in keys}, "consented": True}

        public_body = execute_body(preview.json())
        with cloud_research._transaction() as db:
            before = tuple(db.iterdump())
        with patch(
            "sigma.provider_model_test.execute_model_test",
            side_effect=AssertionError("Cost gate must prevent execution"),
        ):
            denied = await diagnostic_request("POST", "execute", json=public_body)
            self.assertEqual(denied.status_code, 409, denied.text)
            self.assertEqual(denied.json()["status"], "cost_bound_unavailable")
            self.assertEqual(denied.json()["maximum_test_liability_usd"], "0.01")
            for altered in (
                {**public_body, "consented": False},
                {**public_body, "scope_commitment": "0" * 64},
                {**public_body, "slot": "primary"},
            ):
                denied = await diagnostic_request("POST", "execute", json=altered)
                self.assertEqual(denied.status_code, 409, denied.text)
                self.assertEqual(denied.json()["status"], "consent_unavailable")
            for altered in (
                {**public_body, "consented": "true"},
                {**public_body, "tariff": "private-untrusted-value"},
            ):
                denied = await diagnostic_request("POST", "execute", json=altered)
                self.assertEqual(denied.status_code, 422, denied.text)
                self.assertEqual(denied.json(), {"status": "invalid_consent"})
        with cloud_research._transaction() as db:
            self.assertEqual(tuple(db.iterdump()), before)

        # An otherwise identical pair under changed credential scope or catalog
        # must not accept the original preview commitment.
        for field, value in (
            ("authorization_generation", "changed-generation"),
            ("inference_principal", "different-principal"),
            ("billing_project", "different-project"),
        ):
            altered = replace(selected, scope=replace(selected.scope, **{field: value}))
            with (
                patch("sigma.provider_model_test.read_selection", return_value=altered),
                self.assertRaises(projects.ProjectError),
            ):
                await reserve_model_test(registration, browser, consent)
        with (
            patch(
                "sigma.provider_model_test.read_selection",
                return_value=replace(selected, catalog_current=lambda: False),
            ),
            self.assertRaises(projects.ProjectError),
        ):
            await reserve_model_test(registration, browser, consent)

        settings = tuple(
            (
                store.selection(browser.owner, slot=slot),
                store.preference(browser.owner, fixture.connection, slot=slot),
            )
            for slot in ("primary", "secondary")
        )
        with (
            patch.object(chat, "dispatch_vertex", side_effect=AssertionError("No test dispatch")),
            patch.object(chat, "dispatch_openai", side_effect=AssertionError("No test dispatch")),
        ):
            for altered in (
                replace(consent, consented=False),
                replace(consent, browser_generation="stale"),
                replace(consent, selection_revision="stale"),
                replace(consent, preference_revision="stale"),
                replace(consent, effort="medium"),
                replace(consent, mode="pro"),
                replace(consent, transport="chatgpt"),
                replace(consent, funding="personal"),
                replace(consent, budget_commitment="0" * 64),
                replace(consent, scope_commitment="0" * 64),
            ):
                with self.assertRaises(projects.ProjectError):
                    await reserve_model_test(registration, browser, altered)
            with self.assertRaises(projects.ProjectError):
                await reserve_model_test(registration, replace(browser, owner="other"), consent)
            with self.assertRaises(projects.ProjectError):
                model_test_budget(replace(selected, kind="chatgpt", transport_mode="chatgpt"))

            with cloud_research._transaction() as db:
                native_workspace_schema(db)
                db.execute(
                    "INSERT INTO native_workspace_claims_v1 "
                    "(workspace_id,operation_id,owner,funding,fingerprint,model,epoch,state) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (
                        workspace.workspace_id,
                        consent.operation_id,
                        browser.owner,
                        "personal",
                        "fixture",
                        "gpt-6.1-sol",
                        "fixture",
                        "unknown",
                    ),
                )
            try:
                with self.assertRaises(projects.ProjectError):
                    await reserve_model_test(registration, browser, consent)
            finally:
                with cloud_research._transaction() as db:
                    db.execute(
                        "DELETE FROM native_workspace_claims_v1 WHERE operation_id=?",
                        (consent.operation_id,),
                    )
            outcomes = await asyncio.gather(
                reserve_model_test(registration, browser, consent),
                reserve_model_test(registration, browser, consent),
                return_exceptions=True,
            )
            jobs = [item for item in outcomes if isinstance(item, WorkspaceJob)]
            self.assertEqual(len(jobs), 1, outcomes)
            self.assertEqual(sum(isinstance(item, projects.ProjectError) for item in outcomes), 1)
            job = jobs[0]
            try:
                marker = json.loads(job.marker)
                self.assertEqual(marker["operation"]["kind"], "test_model")
                self.assertEqual(marker["model_test"]["slot"], "secondary")
                self.assertEqual(marker["model_test"]["effort"], "high")
                self.assertEqual(marker["model_test"]["model"], fixture.selected_model)
                self.assertEqual(marker["model_test"]["session_generation"], browser.generation)
                self.assertEqual(job.budget, budget.auxiliary_budget())
                with cloud_research._transaction() as db:
                    before = tuple(db.iterdump())
                status = await diagnostic_request("GET", "status/" + consent.operation_id)
                self.assertEqual(status.status_code, 200, status.text)
                self.assertIn(
                    "no-store",
                    {
                        directive.strip().lower()
                        for directive in status.headers["cache-control"].split(",")
                    },
                )
                self.assertEqual(
                    status.json(),
                    {
                        "status": "dispatch_disabled",
                        "slot": "secondary",
                        "http_status": None,
                        "physical_receipt_verified": False,
                        "execution_available": False,
                    },
                )
                with cloud_research._transaction() as db:
                    self.assertEqual(tuple(db.iterdump()), before)
                    db.execute(
                        "UPDATE admitted_workspace_operations_v1 SET owner='other' "
                        "WHERE operation_id=?",
                        (consent.operation_id,),
                    )
                try:
                    denied = await diagnostic_request("GET", "status/" + consent.operation_id)
                    self.assertEqual(denied.status_code, 404, denied.text)
                finally:
                    with cloud_research._transaction() as db:
                        db.execute(
                            "UPDATE admitted_workspace_operations_v1 SET owner=? "
                            "WHERE operation_id=?",
                            (browser.owner, consent.operation_id),
                        )
                with self.assertRaises(projects.ProjectError):
                    await registration.workspace_route(browser, job, budget)
                with cloud_research._transaction() as db:
                    self.assertEqual(
                        db.execute(
                            "SELECT COUNT(*) FROM admitted_workspace_operations_v1 "
                            "WHERE operation_id=?",
                            (consent.operation_id,),
                        ).fetchone()[0],
                        1,
                    )
                    self.assertEqual(
                        db.execute(
                            "SELECT COUNT(*) FROM calls WHERE session_id=?", (job.job_id,)
                        ).fetchone()[0],
                        0,
                    )
            finally:
                finish_workspace(job)
            with self.assertRaises(projects.ProjectError):
                await reserve_model_test(registration, browser, consent)
        self.assertEqual(
            tuple(
                (
                    store.selection(browser.owner, slot=slot),
                    store.preference(browser.owner, fixture.connection, slot=slot),
                )
                for slot in ("primary", "secondary")
            ),
            settings,
        )

        # Real production tariff stays blocked before reservation or I/O.
        async def forbidden(_request):
            self.fail("Production model test must not reach generation")

        with self.assertRaisesRegex(projects.ProjectError, "execution ceiling"):
            await execute_model_test(
                registration,
                browser,
                replace(consent, operation_id=str(uuid4())),
                transport=httpx2.MockTransport(forbidden),
            )

        # Synthetic reviewed tariff is scoped to this network-free fixture only.
        # It retains the full input capacity and all-output bound, so the exact
        # same admission, credential, wire and accounting code is exercised.
        model = VERTEX_MODELS[selected.model]
        cheap = replace(
            model,
            tariff=replace(
                model.tariff,
                input_rate=Decimal("0.001"),
                cached_input_rate=Decimal("0.001"),
            ),
        )
        with patch.dict(VERTEX_MODELS, {selected.model: cheap}):
            test_budget = model_test_budget(selected)
            assert test_budget.cost_limit is not None
            self.assertTrue(test_budget.cost_limit < Decimal("0.01"))
            for scenario in (
                "ok",
                "403",
                "404",
                "429",
                "malformed",
                "timeout",
                "incomplete",
                "wrong_text",
                "wrong_model",
                "cancel",
            ):
                operation_id = str(uuid4())
                test_consent = replace(
                    consent,
                    operation_id=operation_id,
                    budget_commitment=budget_commitment(test_budget),
                    scope_commitment=scope_commitment(browser, selected, test_budget, operation_id),
                )
                sends = []

                async def generate(
                    request, scenario=scenario, sends=sends, operation_id=operation_id
                ):
                    sends.append(request)
                    self.assertEqual(request.url.host, "aiplatform.googleapis.com")
                    self.assertIn("/projects/first-project/locations/global/", request.url.path)
                    self.assertIn(f"/models/{selected.model}:", request.url.path)
                    body = json.loads(request.content)
                    self.assertEqual(
                        body["contents"],
                        [{"role": "user", "parts": [{"text": "Reply with exactly OK."}]}],
                    )
                    self.assertEqual(body["generationConfig"]["maxOutputTokens"], 512)
                    self.assertEqual(
                        body["generationConfig"]["thinkingConfig"], {"thinkingLevel": "HIGH"}
                    )
                    with cloud_research._transaction() as db:
                        claim = db.execute(
                            "SELECT state,wire_sha,input_bound,output_bound "
                            "FROM provider_attempts_v1 WHERE operation_id=?",
                            (operation_id,),
                        ).fetchone()
                        self.assertEqual(
                            tuple(claim),
                            ("intent", hashlib.sha256(request.content).hexdigest(), 1048576, 512),
                        )
                    if scenario in ("403", "404", "429"):
                        return httpx2.Response(
                            int(scenario), json={"error": {"message": "private"}}
                        )
                    if scenario == "malformed":
                        return httpx2.Response(200, content=b"{")
                    if scenario == "timeout":
                        raise httpx2.ReadTimeout("synthetic timeout")
                    if scenario == "cancel":
                        raise asyncio.CancelledError
                    return httpx2.Response(
                        200,
                        json={
                            "responseId": "fixture-response",
                            "modelVersion": (
                                "unreviewed-model" if scenario == "wrong_model" else selected.model
                            ),
                            "candidates": [
                                {
                                    "content": {
                                        "role": "model",
                                        "parts": [
                                            {"text": "NO" if scenario == "wrong_text" else "OK"}
                                        ],
                                    },
                                    "finishReason": "MAX_TOKENS"
                                    if scenario == "incomplete"
                                    else "STOP",
                                }
                            ],
                            "usageMetadata": {
                                "promptTokenCount": 20,
                                "candidatesTokenCount": 2,
                                "thoughtsTokenCount": 8,
                                "cachedContentTokenCount": 0,
                                "totalTokenCount": 30,
                            },
                        },
                    )

                if scenario in ("ok", "403", "timeout"):
                    api_preview = await diagnostic_request(
                        "POST",
                        "preview",
                        params={"slot": "secondary", "operation_id": operation_id},
                    )
                    self.assertEqual(api_preview.status_code, 200, api_preview.text)
                    api_body = execute_body(api_preview.json())

                    async def mock_execute(reg, auth, submitted, generate=generate):
                        return await execute_model_test(
                            reg, auth, submitted, transport=httpx2.MockTransport(generate)
                        )

                    with patch("sigma.provider_model_test.execute_model_test", mock_execute):
                        api_result = await diagnostic_request("POST", "execute", json=api_body)
                        self.assertEqual(api_result.status_code, 200, api_result.text)
                        duplicate = await diagnostic_request("POST", "execute", json=api_body)
                        self.assertEqual(duplicate.status_code, 200, duplicate.text)
                        self.assertEqual(duplicate.json(), api_result.json())
                    api_status = await diagnostic_request("GET", "status/" + operation_id)
                    self.assertEqual(api_status.status_code, 200, api_status.text)
                    self.assertEqual(api_status.json(), api_result.json())
                    outcome = api_result.json()
                elif scenario == "cancel":
                    with self.assertRaises(asyncio.CancelledError):
                        await execute_model_test(
                            registration,
                            browser,
                            test_consent,
                            transport=httpx2.MockTransport(generate),
                        )
                    outcome = model_test_status(browser, operation_id)
                else:
                    outcome = await execute_model_test(
                        registration,
                        browser,
                        test_consent,
                        transport=httpx2.MockTransport(generate),
                    )
                self.assertEqual(len(sends), 1, (scenario, outcome))
                expected = (
                    "model_responded"
                    if scenario == "ok"
                    else "incomplete"
                    if scenario == "incomplete"
                    else "response_not_accepted"
                    if scenario == "wrong_text"
                    else "unknown_held"
                )
                self.assertEqual(outcome["status"], expected, (scenario, outcome))
                if scenario in ("403", "404", "429"):
                    self.assertEqual(outcome["http_status"], int(scenario))
                with cloud_research._transaction() as db:
                    before = tuple(db.iterdump())
                original = model_test_status(browser, operation_id)
                self.assertEqual(original, outcome)
                with cloud_research._transaction() as db:
                    self.assertEqual(tuple(db.iterdump()), before)
                    claim = db.execute(
                        "SELECT state,held_units,charged_units FROM provider_attempts_v1 "
                        "WHERE operation_id=?",
                        (operation_id,),
                    ).fetchone()
                    self.assertGreater(claim["held_units"], 0)
                    if expected == "unknown_held":
                        self.assertEqual(claim["state"], "unknown")
                        self.assertIsNone(claim["charged_units"])
                    else:
                        self.assertEqual(claim["state"], "settled")
                if expected == "unknown_held":
                    with self.assertRaises(projects.ProjectError):
                        await execute_model_test(
                            registration,
                            browser,
                            test_consent,
                            transport=httpx2.MockTransport(forbidden),
                        )
                else:
                    self.assertEqual(
                        await execute_model_test(
                            registration,
                            browser,
                            test_consent,
                            transport=httpx2.MockTransport(forbidden),
                        ),
                        outcome,
                    )
                self.assertEqual(len(sends), 1)
                if scenario == "ok":
                    with cloud_research._transaction() as db:
                        saved = db.execute(
                            "SELECT result,result_sha FROM admitted_workspace_operations_v1 "
                            "WHERE operation_id=?",
                            (operation_id,),
                        ).fetchone()
                        proof = json.loads(saved["result"])
                    for field, changed in (
                        ("claim_id", "other-claim"),
                        ("wire_sha", "0" * 64),
                        ("receipt_digest", "0" * 64),
                        ("binding_digest", "0" * 64),
                        ("terminal_reason", "MAX_TOKENS"),
                    ):
                        forged = json.loads(saved["result"])
                        forged["proof"][field] = changed
                        with cloud_research._transaction() as db:
                            db.execute(
                                "UPDATE admitted_workspace_operations_v1 SET result=?,result_sha=? "
                                "WHERE operation_id=?",
                                (json.dumps(forged), semantic_digest(forged), operation_id),
                            )
                        try:
                            with self.assertRaises(projects.ProjectError):
                                model_test_status(browser, operation_id)
                        finally:
                            with cloud_research._transaction() as db:
                                db.execute(
                                    "UPDATE admitted_workspace_operations_v1 SET result=?,result_sha=? "
                                    "WHERE operation_id=?",
                                    (saved["result"], saved["result_sha"], operation_id),
                                )
                    self.assertEqual(proof["proof"]["exact_ok"], True)
                    self.assertNotIn("proof", original)
                if scenario == "403":
                    for column, value in (("charged_units", 1), ("token_hold", 1)):
                        with cloud_research._transaction() as db:
                            original_value = db.execute(
                                f"SELECT {column} FROM provider_attempts_v1 WHERE operation_id=?",
                                (operation_id,),
                            ).fetchone()[0]
                            db.execute(
                                f"UPDATE provider_attempts_v1 SET {column}=? WHERE operation_id=?",
                                (value, operation_id),
                            )
                        try:
                            with self.assertRaises(projects.ProjectError):
                                model_test_status(browser, operation_id)
                        finally:
                            with cloud_research._transaction() as db:
                                db.execute(
                                    f"UPDATE provider_attempts_v1 SET {column}=? WHERE operation_id=?",
                                    (original_value, operation_id),
                                )
        self.assertEqual(
            tuple(
                (
                    store.selection(browser.owner, slot=slot),
                    store.preference(browser.owner, fixture.connection, slot=slot),
                )
                for slot in ("primary", "secondary")
            ),
            settings,
        )

        # The same ordinary bounded HTTP contract also applies to the saved
        # Primary, whose effort differs from Secondary. Never reuse Secondary's
        # receipt or PMT when dispatching Primary.
        with patch.dict(VERTEX_MODELS, {selected.model: cheap}):
            primary_id = str(uuid4())
            primary_preview = await diagnostic_request(
                "POST", "preview", params={"slot": "primary", "operation_id": primary_id}
            )
            self.assertEqual(primary_preview.status_code, 200, primary_preview.text)
            primary_data = primary_preview.json()
            self.assertEqual(primary_data["slot"], "primary")
            self.assertEqual(primary_data["effort"], "medium")
            self.assertIs(primary_data["one_shot"], False)
            self.assertIs(primary_data["execution_available"], False)
            self.assertEqual(primary_data["status"], "dispatch_disabled")
            self.assertEqual(primary_data["maximum_test_liability_usd"], "0.01")
            primary_body = execute_body(primary_data)
            primary_sends = []

            async def primary_generate(request):
                primary_sends.append(request)
                self.assertEqual(request.url.host, "aiplatform.googleapis.com")
                wire = json.loads(request.content)
                self.assertEqual(wire["generationConfig"]["maxOutputTokens"], 512)
                self.assertEqual(
                    wire["generationConfig"]["thinkingConfig"], {"thinkingLevel": "MEDIUM"}
                )
                return httpx2.Response(
                    200,
                    json={
                        "responseId": "primary-fixture",
                        "modelVersion": primary_data["model"],
                        "candidates": [
                            {
                                "content": {"role": "model", "parts": [{"text": "OK"}]},
                                "finishReason": "STOP",
                            }
                        ],
                        "usageMetadata": {
                            "promptTokenCount": 20,
                            "candidatesTokenCount": 2,
                            "thoughtsTokenCount": 8,
                            "cachedContentTokenCount": 0,
                            "totalTokenCount": 30,
                        },
                    },
                )

            async def primary_execute(reg, auth, submitted):
                return await execute_model_test(
                    reg, auth, submitted, transport=httpx2.MockTransport(primary_generate)
                )

            with patch("sigma.provider_model_test.execute_model_test", primary_execute):
                primary_result = await diagnostic_request("POST", "execute", json=primary_body)
                self.assertEqual(primary_result.status_code, 200, primary_result.text)
                self.assertEqual(primary_result.json()["slot"], "primary")
                self.assertEqual(primary_result.json()["status"], "model_responded")
                self.assertIs(primary_result.json()["physical_receipt_verified"], True)
                duplicate_primary = await diagnostic_request("POST", "execute", json=primary_body)
                self.assertEqual(duplicate_primary.json(), primary_result.json())
            primary_status = await diagnostic_request("GET", "status/" + primary_id)
            self.assertEqual(primary_status.json(), primary_result.json())
            self.assertEqual(len(primary_sends), 1)

        # The prior fixture uses a member, who cannot use the exceptional
        # local owner grant. Promote the same verified test identity to the
        # configured local administrator, without changing the saved PMT.
        with patch.dict(os.environ, {"SIGMA_CLOUD_ADMIN_CONTACT_EMAIL": fixture.email}):
            principal = cloud_auth.resolve_session(browser.proof)
            assert principal is not None
            self.assertEqual(principal.role, "admin")
            self.assertEqual(budget.cost_limit, Decimal("1.576704"))
            for amount in ("0.01", "1.58"):
                _require_test_cost(replace(budget, cost_limit=Decimal(amount)), one_shot=True)
            with self.assertRaises(projects.ProjectError):
                _require_test_cost(replace(budget, cost_limit=Decimal("1.580001")), one_shot=True)
            with self.assertRaises(projects.ProjectError):
                _require_test_cost(replace(budget, cost_limit=Decimal("0.010001")))

            async def one_preview(slot="secondary"):
                response = await diagnostic_request(
                    "POST", "preview", params={"slot": slot, "operation_id": str(uuid4())}
                )
                self.assertEqual(response.status_code, 200, response.text)
                return response.json()

            with patch(
                "sigma.provider_model_test.model_test_budget",
                return_value=replace(budget, cost_limit=Decimal("1.580001")),
            ):
                over = await one_preview()
                self.assertEqual(over["status"], "cost_bound_unavailable")
                self.assertFalse(over["execution_available"])

            first_preview = await one_preview()
            second = await one_preview("primary")
            for candidate in (first_preview, second):
                self.assertEqual(candidate["status"], "ready")
                self.assertTrue(candidate["execution_available"])
                self.assertTrue(candidate["one_shot"])
                self.assertEqual(candidate["maximum_test_liability_usd"], "1.58")

            first_body = {**execute_body(first_preview), "one_shot": True}
            second_body = {**execute_body(second), "one_shot": True}
            invalid = await diagnostic_request(
                "POST", "execute", json={**first_body, "scope_commitment": "0" * 64}
            )
            self.assertEqual(invalid.status_code, 409)
            entered = asyncio.Event()
            release = asyncio.Event()
            sends = []

            async def one_generate(request):
                sends.append(request)
                self.assertEqual(
                    json.loads(request.content)["contents"],
                    [{"role": "user", "parts": [{"text": "Reply with exactly OK."}]}],
                )
                with cloud_research._transaction() as db:
                    grant = db.execute("SELECT * FROM model_test_one_shot_v1").fetchone()
                    self.assertEqual(grant["operation_id"], first_preview["operation_id"])
                    self.assertEqual(grant["owner"], browser.owner)
                    self.assertEqual(
                        grant["cost_units"], int(Decimal("1.576704") * cloud_research.USD_UNITS)
                    )
                entered.set()
                await release.wait()
                return httpx2.Response(
                    200,
                    json={
                        "responseId": "one-shot-fixture",
                        "modelVersion": selected.model,
                        "candidates": [
                            {
                                "content": {"role": "model", "parts": [{"text": "OK"}]},
                                "finishReason": "STOP",
                            }
                        ],
                        "usageMetadata": {
                            "promptTokenCount": 20,
                            "candidatesTokenCount": 2,
                            "thoughtsTokenCount": 8,
                            "cachedContentTokenCount": 0,
                            "totalTokenCount": 30,
                        },
                    },
                )

            async def one_execute(reg, auth, submitted):
                return await execute_model_test(
                    reg, auth, submitted, transport=httpx2.MockTransport(one_generate)
                )

            with patch("sigma.provider_model_test.execute_model_test", one_execute):
                winner = asyncio.create_task(diagnostic_request("POST", "execute", json=first_body))
                try:
                    await asyncio.wait_for(entered.wait(), timeout=10)
                    losing = await diagnostic_request("POST", "execute", json=second_body)
                    self.assertEqual(losing.status_code, 409, losing.text)
                    self.assertEqual(losing.json()["status"], "one_shot_used")
                    pending = await diagnostic_request("POST", "execute", json=first_body)
                    self.assertEqual(pending.json()["status"], "unknown_held", pending.text)
                finally:
                    release.set()
                    result = await winner
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(result.json()["status"], "model_responded")
                self.assertTrue(result.json()["physical_receipt_verified"])
                # An original operation already reached the provider. A failed
                # status read cannot turn its retry into a proven no-send loser.
                with patch(
                    "sigma.provider_model_test.model_test_status",
                    side_effect=projects.ProjectError("Synthetic status read failure"),
                ):
                    unreadable = await diagnostic_request("POST", "execute", json=first_body)
                    self.assertEqual(unreadable.status_code, 409, unreadable.text)
                    self.assertEqual(unreadable.json(), {"status": "execution_unavailable"})
                    losing = await diagnostic_request("POST", "execute", json=second_body)
                    self.assertEqual(losing.status_code, 409, losing.text)
                    self.assertEqual(losing.json(), {"status": "one_shot_used"})
                    self.assertEqual(len(sends), 1)
                with patch.object(cloud_research, "_PROCESS_EPOCH", uuid4().hex):
                    used = await one_preview()
                    self.assertEqual(used["status"], "one_shot_used")
                    self.assertFalse(used["execution_available"])
                    rejected = await diagnostic_request("POST", "execute", json=second_body)
                    self.assertEqual(rejected.status_code, 409, rejected.text)
                    status = await diagnostic_request(
                        "GET", "status/" + first_preview["operation_id"]
                    )
                    self.assertEqual(status.json(), result.json())
                self.assertEqual(len(sends), 1)
                with cloud_research._transaction() as db:
                    self.assertEqual(
                        db.execute("SELECT COUNT(*) FROM model_test_one_shot_v1").fetchone()[0], 1
                    )

    async def _exercise_native_compiler(self, *, unknown: bool, second_failure=False):
        """Real signed-in mixed-PMT HTTP Start, with only provider I/O synthetic."""
        fixture = make_gemini_fixture()
        fixture.bounded_first_call = True
        if second_failure:
            fixture.selected_model = "gemini-3.6-flash"
            fixture.selected_effort = "high"
        await fixture.asyncSetUp()
        self.addCleanup(fixture.doCleanups)
        self.addCleanup(fixture.google.tmp.cleanup)
        self.addAsyncCleanup(fixture.google.client.aclose)
        workspace = cloud_workspaces.current()
        assert workspace is not None
        directory = ai_store.personal_directory_for_subject(fixture.owner)
        async with ai_store.transaction_at(directory) as state:
            state["mode"] = "chatgpt"
            state["active"] = "fixture-account"
            state["accounts"]["fixture-account"] = {
                "access_token": "fixture-personal-token",
                "expires_at": time.time() + 3600,
                "scopes": sorted(chatgpt_auth.PLAN_SCOPES),
                "email": "fixture@example.invalid",
            }
        context = await cloud_personal.auth_context(workspace.subject_hash)
        personal = context_scope(fixture.browser, "chatgpt", context).connection_id
        cache_key = hashlib.sha256(b"chatgptfixture-personal-token").hexdigest()
        cached = openai_connection._CredentialState(
            result={"status": "connected", "checked_at": "fixture", "ttl_seconds": 300},
            checked_at=time.monotonic(),
            known={"gpt-6.1-sol"},
            last_verified_at=time.monotonic(),
        )
        registration = ProviderRegistration(
            fixture.root, bounded_vertex_admission=True, managed_local_candidate=True
        )
        sponsored = opaque_connection_id(
            fixture.owner, "chatgpt_sponsored", f"cloud_service_api_key:{workspace.subject_hash}"
        )
        path, project_id = fixture.view.path, fixture.view.project.id
        strategy = projects.create_strategy(
            path, "Independent approach", "Check synthetic boundary conditions."
        ).project.strategies[0]
        rs = research_sessions
        rs.save_limits(path, {**rs.DEFAULT_LIMITS, "research_rounds": 2, "model_calls": 4})
        app = FastAPI()
        app.exception_handlers.update(api.app.exception_handlers)
        app.router.routes.extend(api.app.router.routes)
        app.include_router(registration.router())
        app.state.provider_registration = registration
        app.state.provider_registration_enabled = True
        app.state.local_provider_connector = True
        app.middleware("http")(api.local_browser_only)
        budget = ExecutionBudget(
            8, 20000000, Decimal(4), "metered", Limits(30, 500000, 1000000, 4000)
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
        guidance = "Check the recurrence against base cases and counterexamples."
        sends = []
        failures = []
        first_role = asyncio.Event()
        role_resolutions = []
        original_resolver = registration.research_resolver

        def resolver(browser, trusted_budget):
            resolve = original_resolver(browser, trusted_budget)

            async def gated(identity):
                role_resolutions.append(identity.role)
                if unknown:
                    self.fail("Unknown compiler must never enter role resolution")
                if identity.cycle != 1 or (
                    identity.role != "investigator"
                    and not (second_failure and identity.role == "skeptic")
                ):
                    # Do not dispatch a second role in this bounded fixture.
                    await asyncio.Event().wait()
                route = await resolve(identity)
                self.assertEqual(route.native_allowance, identity.role == "investigator")
                return route

            return gated

        def read(run_id):
            principal = cloud_auth.resolve_session(fixture.raw)
            assert principal is not None
            token = cloud_auth._CURRENT_PRINCIPAL.set(principal)
            try:
                return rs._read(path, run_id)
            finally:
                cloud_auth._CURRENT_PRINCIPAL.reset(token)

        def physical(run_id):
            with cloud_research._transaction() as db:
                native = [
                    dict(row)
                    for row in db.execute(
                        "SELECT * FROM native_session_attempts_v1 WHERE job_id=? ORDER BY rowid",
                        (run_id,),
                    )
                ]
                calls = [
                    dict(row)
                    for row in db.execute(
                        "SELECT * FROM calls WHERE session_id=? ORDER BY rowid", (run_id,)
                    )
                ]
                cap = tuple(
                    db.execute(
                        "SELECT cost_scope,cost_limit_units,call_limit,token_limit "
                        "FROM provider_job_caps_v1 WHERE job_id=?",
                        (run_id,),
                    ).fetchone()
                )
                registered = db.execute(
                    "SELECT COUNT(*) FROM provider_attempts_v1 WHERE job_id=?", (run_id,)
                ).fetchone()[0]
                slot = tuple(
                    db.execute(
                        "SELECT attempt_id,owner,project_id,purpose,closed "
                        "FROM admitted_research_auxiliary_intents_v1 WHERE session_id=?",
                        (run_id,),
                    ).fetchone()
                )
            self.assertLessEqual(registered, 1 if second_failure else 0)
            return native, calls, cap, slot

        async def adapter(prepared, **kwargs):
            binding = prepared.admission.binding
            self.assertTrue(prepared.native_allowance)

            async def handler(request):
                try:
                    self.assertEqual(str(request.url), "https://api.openai.com/v1/responses")
                    self.assertEqual(
                        request.headers["Authorization"], "Bearer fixture-personal-token"
                    )
                    self.assertEqual(
                        (
                            binding.owner,
                            binding.project,
                            binding.connection_id,
                            binding.kind,
                            binding.funding,
                            binding.model,
                            binding.effort,
                        ),
                        (
                            fixture.owner,
                            project_id,
                            personal,
                            "chatgpt",
                            "personal",
                            "gpt-6.1-sol",
                            "medium",
                        ),
                    )
                    body = json.loads(request.content)
                    self.assertTrue(body["stream"])
                    self.assertNotIn("max_output_tokens", body)
                    name = body["text"]["format"]["name"]
                    wire = hashlib.sha256(request.content).hexdigest()
                    state = read(binding.operation_id)
                    stage = state["reference_compilation"]
                    native, calls, cap, slot = physical(binding.operation_id)
                    self.assertEqual(cap, ("metered", 4000000000, 8, 20000000))
                    self.assertEqual(native[-1]["attempt_id"], binding.attempt_id)
                    self.assertEqual(native[-1]["wire_sha"], wire)
                    self.assertEqual(native[-1]["state"], "intent")
                    self.assertEqual(calls[-1]["status"], "reserved")
                    self.assertEqual(calls[-1]["amount_usd"], 0)
                    self.assertGreater(calls[-1]["token_reservation"], 0)
                    text = body["input"][0]["content"]
                    if not sends:
                        self.assertEqual(name, "research_reference_compilation")
                        self.assertEqual(stage["status"], "running")
                        self.assertEqual(
                            slot,
                            (
                                binding.attempt_id,
                                fixture.owner,
                                project_id,
                                "reference_compiler",
                                0,
                            ),
                        )
                        self.assertFalse(state["steps"])
                        self.assertIn(excerpt, text)
                        result = {
                            "guidance": guidance,
                            "selected_source_ids": ["proof"],
                            "omitted_source_ids": [],
                            "rationale": "Relevant independent method.",
                        }
                    else:
                        self.assertFalse(unknown)
                        self.assertEqual(len(sends), 1)
                        self.assertEqual(stage["status"], "completed")
                        self.assertEqual(stage["guidance"], guidance)
                        self.assertEqual(stage["attempts"][0]["usage_status"], "known")
                        self.assertEqual(native[0]["state"], "settled")
                        self.assertEqual(slot[-1], 1)
                        self.assertIn(guidance, text)
                        self.assertEqual(json.loads(text)["cycle"], 1)
                        result = investigation(1)
                        result["context_requests"] = []
                    sends.append((binding.attempt_id, name, wire))
                    if unknown:
                        # After durable claim, an incomplete response has no
                        # independent terminal evidence. Retain the original hold.
                        return httpx.Response(429, json={"error": {"code": "rate_limit_exceeded"}})
                    response = {
                        "id": "resp_" + binding.attempt_id,
                        "status": "completed",
                        "model": binding.model,
                        "output": [
                            {
                                "type": "message",
                                "content": [{"type": "output_text", "text": json.dumps(result)}],
                            }
                        ],
                        "usage": {
                            "input_tokens": 120,
                            "output_tokens": 80,
                            "input_tokens_details": {"cached_tokens": 0},
                            "output_tokens_details": {"reasoning_tokens": 0},
                        },
                    }
                    events = [
                        {
                            "type": "response.created",
                            "sequence_number": 0,
                            "response": {"id": response["id"]},
                        },
                        {"type": "response.completed", "sequence_number": 1, "response": response},
                    ]
                    return httpx.Response(
                        200,
                        headers={"Content-Type": "text/event-stream"},
                        content="".join("data: " + json.dumps(event) + "\n\n" for event in events),
                    )
                except Exception as exc:
                    failures.append(f"{type(exc).__name__}: {exc}")
                    raise

            result = await dispatch_openai(
                prepared, **kwargs, transport=httpx.MockTransport(handler)
            )
            if len(sends) == 2:
                first_role.set()
            return result

        async def vertex_failure(binding, **kwargs):
            self.assertTrue(second_failure)

            async def handler(request):
                try:
                    self.assertEqual(len(sends), 2)
                    self.assertEqual(role_resolutions, ["investigator", "skeptic"])
                    self.assertEqual(
                        (
                            binding.owner,
                            binding.project,
                            binding.connection_id,
                            binding.family,
                            binding.funding,
                            binding.model,
                            binding.effort,
                        ),
                        (
                            fixture.owner,
                            project_id,
                            fixture.connection,
                            "vertex",
                            "google_project",
                            fixture.selected_model,
                            fixture.selected_effort,
                        ),
                    )
                    self.assertEqual(request.url.host, "aiplatform.googleapis.com")
                    wire = hashlib.sha256(request.content).hexdigest()
                    native, calls, cap, slot = physical(binding.operation_id)
                    self.assertEqual(cap, ("metered", 4000000000, 8, 20000000))
                    self.assertEqual([row["state"] for row in native], ["settled", "settled"])
                    self.assertEqual(slot[-1], 1)
                    self.assertEqual(calls[-1]["call_id"], binding.attempt_id)
                    self.assertEqual(calls[-1]["status"], "reserved")
                    state = read(binding.operation_id)
                    self.assertEqual(state["reference_compilation"]["status"], "completed")
                    self.assertEqual(state["steps"][0]["role"], "investigator")
                    self.assertEqual(state["steps"][0]["status"], "completed")
                    with cloud_research._transaction() as db:
                        row = db.execute(
                            "SELECT state,claim_id,wire_sha,funding FROM provider_attempts_v1 "
                            "WHERE attempt_id=?",
                            (binding.attempt_id,),
                        ).fetchone()
                        self.assertEqual(
                            (row["state"], row["wire_sha"], row["funding"]),
                            ("intent", wire, "google_project"),
                        )
                        self.assertTrue(row["claim_id"])
                    sends.append((binding.attempt_id, "research_skeptic", wire))
                    return httpx2.Response(
                        404, json={"error": {"code": 404, "status": "NOT_FOUND"}}
                    )
                except Exception as exc:
                    failures.append(f"{type(exc).__name__}: {exc}")
                    raise

            return await dispatch_vertex_raw(
                binding, **kwargs, transport=httpx2.MockTransport(handler)
            )

        profile = {
            "SIGMA_REFERENCE_COMPILATION_ENABLED": "true",
            "SIGMA_RESEARCH_ITERATION_CONTRACT": "paired-v1",
            "SIGMA_RESEARCH_ITERATION_POLICY": "legacy-v1",
            "SIGMA_RESEARCH_SCHEDULE_POLICY": "legacy-v1",
            "SIGMA_RESEARCH_CONTEXT_POLICY": "targeted-v1",
            "SIGMA_OBLIGATION_MODEL_CURATION": "false",
        }
        run_id = None
        patches = (
            patch.dict(os.environ, profile),
            patch.dict(openai_connection._credential_states, {cache_key: cached}),
            patch.object(cloud_auth, "current_principal", fixture.real_principal),
            patch.object(cloud_workspaces, "workspace_for_subject", return_value=workspace),
            patch.object(api, "_PROVIDER_RELEASE_READY", True),
            patch.object(registration, "research_resolver", side_effect=resolver),
            patch.object(research_auxiliary_ingress, "dispatch_openai", side_effect=adapter),
            patch.object(research_role_ingress, "dispatch_openai", side_effect=adapter),
            patch.object(
                chat, "dispatch_openai", side_effect=AssertionError("Unexpected supervisor")
            ),
            patch.object(
                research_auxiliary_ingress, "dispatch_vertex_raw", side_effect=AssertionError
            ),
            patch.object(research_role_ingress, "dispatch_vertex_raw", side_effect=vertex_failure),
            patch.object(chat, "dispatch_vertex", side_effect=AssertionError),
            patch.object(rs, "select_method_sources", return_value=catalog),
            patch.object(OptimizationConfig, "for_new_session", return_value=OptimizationConfig()),
            patch.object(rs, "auth_context", side_effect=AssertionError("Legacy auth")),
            patch.object(rs, "configuration", side_effect=AssertionError("Legacy configuration")),
            patch.object(chat, "respond", side_effect=AssertionError("Legacy supervisor")),
        )
        with ExitStack() as stack:
            for manager in patches:
                stack.enter_context(manager)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://localhost:9999",
                cookies={"sigma_session": fixture.raw},
                headers={"Origin": "http://localhost:9999"},
            ) as client:
                prefix = "/api/ai/providers"
                secondary = fixture.connection if second_failure else sponsored
                for slot, connection in (("primary", personal), ("secondary", secondary)):
                    inventory = await client.get(prefix)
                    self.assertEqual(inventory.status_code, 200, inventory.text)
                    chosen = await client.post(
                        prefix + "/select",
                        json={
                            "operation_id": str(uuid4()),
                            "expected_revision": inventory.json()["revision"],
                            "connection_id": connection,
                            "slot": slot,
                        },
                    )
                    self.assertEqual(chosen.status_code, 200, chosen.text)
                    self.assertEqual(chosen.json()["status"], "applied")
                    models = await client.get(
                        f"{prefix}/{connection}/models", params={"slot": slot}
                    )
                    self.assertEqual(models.status_code, 200, models.text)
                    preference = await client.put(
                        f"{prefix}/{connection}/preferences",
                        json={
                            "operation_id": str(uuid4()),
                            "expected_revision": models.json()["revision"],
                            "model_id": (
                                fixture.selected_model
                                if second_failure and slot == "secondary"
                                else "gpt-6.1-sol"
                            ),
                            "thinking_id": (
                                fixture.selected_effort
                                if second_failure and slot == "secondary"
                                else "medium"
                            ),
                            "slot": slot,
                        },
                    )
                    self.assertEqual(preference.status_code, 200, preference.text)
                    self.assertEqual(preference.json()["status"], "applied")
                endpoint = "/api/projects/research-sessions"
                payload = {
                    "path": path,
                    "strategy_id": strategy.id,
                    "expected_project_id": project_id,
                    "expected_binding": personal,
                    "idempotency_key": str(uuid4()),
                    "session_settings": {"turn_limit": 2, "supervisor_mode": "none"},
                }
                try:
                    start = await client.post(endpoint + "/start", json=payload)
                    self.assertEqual(start.status_code, 200, start.text)
                    run_id = start.json()["id"]
                    async with asyncio.timeout(30):
                        while True:
                            worker = rs._tasks.get(run_id)
                            if (
                                worker is None
                                or worker.done()
                                or (first_role.is_set() and not second_failure)
                            ):
                                break
                            await asyncio.sleep(0.01)
                    saved = read(run_id)
                    stage = saved["reference_compilation"]
                    self.assertFalse(failures, failures)
                    expected_sends = 3 if second_failure else 1 if unknown else 2
                    self.assertEqual(len(sends), expected_sends, saved.get("message"))
                    self.assertEqual(len(stage["attempts"]), 1)
                    entry = stage["attempts"][0]
                    native, calls, cap, slot = physical(run_id)
                    self.assertEqual(cap, ("metered", 4000000000, 8, 20000000))
                    self.assertEqual(slot[-1], 1)
                    self.assertEqual(entry["attempt_id"], sends[0][0])
                    self.assertEqual(
                        entry["inference_observation"]["claim_id"], native[0]["claim_id"]
                    )
                    self.assertEqual(entry["inference_observation"]["wire_sha256"], sends[0][2])
                    self.assertEqual(len(native), len(sends) - int(second_failure))
                    self.assertEqual(len(calls), len(sends))
                    self.assertEqual(len({row["call_id"] for row in calls}), len(sends))
                    if unknown:
                        self.assertEqual(saved["status"], "paused")
                        self.assertEqual(stage["status"], "interrupted")
                        self.assertEqual(entry["usage_status"], "unknown")
                        self.assertEqual(entry["retry_decision"], "not_retryable")
                        self.assertEqual(native[0]["state"], "unknown")
                        self.assertIsNone(native[0]["receipt_sha"])
                        self.assertEqual(calls[0]["status"], "unknown")
                        self.assertGreater(calls[0]["token_reservation"], 0)
                        self.assertFalse(saved["steps"])
                        self.assertFalse(role_resolutions)
                        before = physical(run_id)
                        refused = await client.post(
                            f"{endpoint}/{run_id}/control",
                            json={"path": path, "action": "resume"},
                        )
                        self.assertEqual(refused.status_code, 400, refused.text)
                        self.assertIn("Do not retry", refused.json()["error"])
                        self.assertEqual(physical(run_id), before)
                        self.assertEqual(read(run_id)["reference_compilation"], stage)
                        self.assertEqual(len(sends), 1)
                    else:
                        self.assertTrue(first_role.is_set(), saved.get("message"))
                        self.assertEqual(role_resolutions[0], "investigator")
                        self.assertEqual(stage["status"], "completed")
                        self.assertEqual(entry["usage_status"], "known")
                        self.assertEqual(native[0]["state"], "settled")
                        self.assertEqual(calls[0]["status"], "usage_estimated")
                        self.assertEqual(calls[0]["token_reservation"], 200)
                        self.assertEqual(calls[0]["amount_usd"], 0)
                        self.assertTrue(native[0]["receipt_sha"])
                        self.assertEqual(native[1]["state"], "settled")
                        self.assertEqual(calls[1]["status"], "usage_estimated")
                        if second_failure:
                            self.assertEqual(role_resolutions, ["investigator", "skeptic"])
                            self.assertEqual(len(saved["steps"]), 2)
                            failed = saved["steps"][1]
                            self.assertEqual(failed["role"], "skeptic")
                            self.assertEqual(failed["status"], "interrupted")
                            self.assertEqual(
                                failed["failure_kind"], "admitted_attempt_not_accepted"
                            )
                            observed = failed["inference_observation"]
                            self.assertEqual(observed["provider"], "vertex")
                            self.assertEqual(observed["request_sha256"], sends[2][2])
                            self.assertEqual(observed["attempt_id"], sends[2][0])
                            self.assertEqual(observed["receipt_state"], "unknown")
                            with cloud_research._transaction() as db:
                                row = db.execute(
                                    "SELECT * FROM provider_attempts_v1 WHERE attempt_id=?",
                                    (sends[2][0],),
                                ).fetchone()
                            self.assertEqual(row["state"], "unknown")
                            self.assertEqual(row["claim_id"], observed["claim_id"])
                            self.assertEqual(row["wire_sha"], sends[2][2])
                            self.assertIsNone(row["charged_units"])
                            self.assertEqual(calls[2]["status"], "unknown")
                            self.assertEqual(calls[2]["token_reservation"], row["token_hold"])
                            self.assertGreater(row["held_units"], 0)
                            self.assertEqual(saved["status"], "paused")
                            self.assertEqual(saved["current_action"], "Paused · provider attempt")
                            event_kinds = [event["kind"] for event in saved["events"]]
                            self.assertIn("call.recovery_paused", event_kinds)
                            self.assertNotIn("research.context_blocked", event_kinds)
                            self.assertIn(
                                "The provider did not return a usable response", saved["message"]
                            )
                            await self._assert_original_interrupted_attempt(
                                client, endpoint, run_id, path, saved, row, read
                            )
                            self.assertEqual(len(sends), 3)
                finally:
                    worker = rs._tasks.get(run_id) if run_id is not None else None
                    if worker is not None and not worker.done():
                        worker.cancel()
                        await asyncio.gather(worker, return_exceptions=True)

    async def _assert_original_interrupted_attempt(
        self, client, endpoint, run_id, path, saved, physical, read
    ):
        attempt_id = physical["attempt_id"]
        params = {"path": path, "original_interrupted_attempt": "true"}
        url = f"{endpoint}/{run_id}/log"
        expected = {
            "saved_role": "skeptic",
            "semantic_role_ledger_verified": False,
            "physical_binding_matched": True,
            "provider": "vertex",
            "model": physical["model"],
            "reasoning_effort": physical["effort"],
            "funding": "google_project",
            "region": "global",
            "http_status": 404,
            "receipt_state": "unknown",
            "ledger_state": "unknown",
            "per_attempt_hold_recorded": True,
            "usage_known": False,
            "conflict": False,
        }

        def ledger_snapshot():
            with cloud_research._transaction() as db:
                return tuple(db.iterdump())

        async def check(status_code, expected_body=None):
            before = ledger_snapshot()
            response = await client.get(url, params=params)
            self.assertEqual(response.status_code, status_code, response.text)
            if expected_body is not None:
                self.assertEqual(response.json(), expected_body)
                # Authenticated middleware normalizes the response to no-store.
                self.assertEqual(response.headers["cache-control"], "no-store")
                self.assertEqual(response.headers["x-content-type-options"], "nosniff")
            else:
                self.assertEqual(
                    response.json(), {"detail": "Session log not found or access denied."}
                )
            self.assertEqual(ledger_snapshot(), before)
            for secret in (attempt_id, physical["claim_id"], physical["wire_sha"]):
                self.assertNotIn(secret, response.text)

        await check(200, expected)
        self.assertEqual(read(run_id), saved)
        # The interrupted claim fits this forged ceiling alone, but the original
        # mixed native/registered reservations no longer fit together.
        with cloud_research._transaction() as db:
            cap_args = (physical["workspace_id"], run_id)
            cap_token_limit = db.execute(
                "SELECT token_limit FROM provider_job_caps_v1 WHERE workspace_id=? AND job_id=?",
                cap_args,
            ).fetchone()[0]
            aggregate_tokens = db.execute(
                "SELECT SUM(token_reservation) FROM calls WHERE workspace_id=? AND session_id=?",
                cap_args,
            ).fetchone()[0]
            self.assertGreater(aggregate_tokens, physical["token_hold"])
            db.execute(
                "UPDATE provider_job_caps_v1 SET token_limit=? WHERE workspace_id=? AND job_id=?",
                (physical["token_hold"], *cap_args),
            )
        try:
            await check(404)
        finally:
            with cloud_research._transaction() as db:
                db.execute(
                    "UPDATE provider_job_caps_v1 SET token_limit=? "
                    "WHERE workspace_id=? AND job_id=?",
                    (cap_token_limit, *cap_args),
                )
        await check(200, expected)
        for field, forged in (("owner", "wrong-owner"), ("project_id", "wrong-project")):
            with cloud_research._transaction() as db:
                original = db.execute(
                    f"SELECT {field} FROM admitted_research_jobs_v1 WHERE session_id=?",
                    (run_id,),
                ).fetchone()[0]
                db.execute(
                    f"UPDATE admitted_research_jobs_v1 SET {field}=? WHERE session_id=?",
                    (forged, run_id),
                )
            try:
                await check(404)
            finally:
                with cloud_research._transaction() as db:
                    db.execute(
                        f"UPDATE admitted_research_jobs_v1 SET {field}=? WHERE session_id=?",
                        (original, run_id),
                    )

        for field, forged in (
            ("attempt_id", str(uuid4())),
            ("claim_id", uuid4().hex),
            ("request_sha256", "f" * 64),
            ("connection_id", "other-connection"),
        ):
            altered = deepcopy(saved)
            altered["steps"][1]["inference_observation"][field] = forged
            with patch.object(research_sessions, "_read", return_value=altered):
                await check(404)

        with cloud_research._transaction() as db:
            receipt_row = db.execute(
                "SELECT * FROM provider_receipt_evidence_v1 WHERE attempt_id=?",
                (attempt_id,),
            ).fetchone()
            self.assertIsNotNone(receipt_row)
            conflicting = replace(_receipt_from_row(receipt_row), http_status=429)
            conflicting_digest = _receipt_digest(conflicting)
            db.execute(
                "INSERT INTO provider_receipt_evidence_v1 "
                "(attempt_id,digest,state,http_status,input_tokens,output_tokens,"
                "cached_input_tokens,reasoning_output_tokens,invalid,observed_effective_mode) "
                "SELECT attempt_id,?,state,429,input_tokens,output_tokens,"
                "cached_input_tokens,reasoning_output_tokens,invalid,observed_effective_mode "
                "FROM provider_receipt_evidence_v1 WHERE attempt_id=?",
                (conflicting_digest, attempt_id),
            )
        try:
            await check(200, {**expected, "http_status": None, "conflict": True})
        finally:
            with cloud_research._transaction() as db:
                db.execute(
                    "DELETE FROM provider_receipt_evidence_v1 WHERE attempt_id=? AND digest=?",
                    (attempt_id, conflicting_digest),
                )

        with cloud_research._transaction() as db:
            db.execute("DELETE FROM provider_receipt_evidence_v1 WHERE attempt_id=?", (attempt_id,))
        try:
            await check(200, {**expected, "http_status": None})
        finally:
            with cloud_research._transaction() as db:
                db.execute(
                    "INSERT INTO provider_receipt_evidence_v1 VALUES (?,?,?,?,?,?,?,?,?,?)",
                    tuple(receipt_row),
                )

        with cloud_research._transaction() as db:
            db.execute(
                "INSERT INTO native_session_attempts_v1 "
                "(attempt_id,workspace_id,job_id,binding_json,claim_id,wire_sha,state) "
                "SELECT ?,workspace_id,job_id,binding_json,claim_id,wire_sha,state "
                "FROM native_session_attempts_v1 WHERE job_id=? LIMIT 1",
                (attempt_id, run_id),
            )
        try:
            await check(404)
        finally:
            with cloud_research._transaction() as db:
                db.execute(
                    "DELETE FROM native_session_attempts_v1 WHERE attempt_id=?", (attempt_id,)
                )

        with cloud_research._transaction() as db:
            db.execute("DELETE FROM provider_attempts_v1 WHERE attempt_id=?", (attempt_id,))
        try:
            await check(404)
        finally:
            with cloud_research._transaction() as db:
                db.execute(
                    "INSERT INTO provider_attempts_v1 VALUES ("
                    + ",".join("?" for _ in physical)
                    + ")",
                    tuple(physical),
                )
        await check(200, expected)
        self.assertEqual(read(run_id), saved)

    async def _assert_original_404_diagnostic(
        self, client, endpoint, run_id, path, entry, physical, model, owner, project_id
    ):
        diagnostic = await client.get(
            f"{endpoint}/{run_id}/log",
            params={"path": path, "original_compiler_attempt": "true"},
        )
        self.assertEqual(diagnostic.status_code, 200, diagnostic.text)
        self.assertEqual(diagnostic.headers["cache-control"], "private, no-store")
        self.assertEqual(diagnostic.headers["x-content-type-options"], "nosniff")
        safe = diagnostic.json()
        self.assertEqual(
            safe,
            {
                "attempt_id": entry["attempt_id"],
                "claim_id": physical["claim_id"],
                "wire_sha256": physical["wire_sha"],
                "model": model,
                "reasoning_effort": "high",
                "reasoning_mode": "standard",
                "location": "global",
                "funding": "google_project",
                "http_status": 404,
                "error_category": "provider_rejected",
                "receipt_state": "unknown",
                "ledger_state": "unknown",
                "original_allowance_retained": True,
                "held_token_bound": physical["token_hold"],
                "conflict": False,
                "original_binding_matched": True,
                "api_version": None,
                "quota_project_match": None,
                "provider_request_id": None,
                "provider_error_reason": None,
            },
        )
        with cloud_research._transaction() as db:
            db.execute(
                "UPDATE admitted_research_jobs_v1 SET owner='wrong-owner' WHERE session_id=?",
                (run_id,),
            )
        try:
            denied = await client.get(
                f"{endpoint}/{run_id}/log",
                params={"path": path, "original_compiler_attempt": "true"},
            )
            self.assertEqual(denied.status_code, 404, denied.text)
            self.assertNotIn(entry["attempt_id"], denied.text)
            self.assertNotIn(physical["claim_id"], denied.text)
            self.assertNotIn(physical["wire_sha"], denied.text)
        finally:
            with cloud_research._transaction() as db:
                db.execute(
                    "UPDATE admitted_research_jobs_v1 SET owner=? WHERE session_id=?",
                    (owner, run_id),
                )
        with cloud_research._transaction() as db:
            db.execute(
                "UPDATE admitted_research_jobs_v1 "
                "SET project_id='wrong-project' WHERE session_id=?",
                (run_id,),
            )
        try:
            denied = await client.get(
                f"{endpoint}/{run_id}/log",
                params={"path": path, "original_compiler_attempt": "true"},
            )
            self.assertEqual(denied.status_code, 404, denied.text)
            self.assertNotIn(entry["attempt_id"], denied.text)
            self.assertNotIn(physical["claim_id"], denied.text)
            self.assertNotIn(physical["wire_sha"], denied.text)
        finally:
            with cloud_research._transaction() as db:
                db.execute(
                    "UPDATE admitted_research_jobs_v1 SET project_id=? WHERE session_id=?",
                    (project_id, run_id),
                )
        # A preserved total does not authenticate individual bounds.
        with cloud_research._transaction() as db:
            db.execute(
                "UPDATE provider_attempts_v1 SET input_bound=-1,output_bound=? WHERE attempt_id=?",
                (physical["token_hold"] + 1, entry["attempt_id"]),
            )
        try:
            denied = await client.get(
                f"{endpoint}/{run_id}/log",
                params={"path": path, "original_compiler_attempt": "true"},
            )
            self.assertEqual(denied.status_code, 404, denied.text)
            with cloud_research._transaction() as db:
                bounds = db.execute(
                    "SELECT input_bound,output_bound,token_hold,claim_id "
                    "FROM provider_attempts_v1 WHERE attempt_id=?",
                    (entry["attempt_id"],),
                ).fetchone()
            self.assertEqual(
                tuple(bounds),
                (
                    -1,
                    physical["token_hold"] + 1,
                    physical["token_hold"],
                    physical["claim_id"],
                ),
            )
        finally:
            with cloud_research._transaction() as db:
                db.execute(
                    "UPDATE provider_attempts_v1 SET input_bound=?,"
                    "output_bound=? WHERE attempt_id=?",
                    (
                        physical["input_bound"],
                        physical["output_bound"],
                        entry["attempt_id"],
                    ),
                )
        # Install a consistent but smaller frozen input cap in the
        # synthetic ledger; the original physical bounds exceed it.
        identity = (physical["workspace_id"], run_id)
        small_cap = physical["input_bound"] - 1
        self.assertGreater(small_cap, 0)
        with cloud_research._transaction() as db:
            policy_row = db.execute(
                "SELECT input_limit FROM provider_job_input_policy_v1 "
                "WHERE workspace_id=? AND job_id=?",
                identity,
            ).fetchone()
            self.assertIsNotNone(policy_row)
            self.assertIsNone(policy_row[0])
            db.execute(
                "UPDATE provider_job_input_policy_v1 SET input_limit=? "
                "WHERE workspace_id=? AND job_id=?",
                (small_cap, *identity),
            )
            db.execute(
                "INSERT INTO provider_job_input_caps_v1 VALUES (?,?,?)",
                (*identity, small_cap),
            )
        try:
            denied = await client.get(
                f"{endpoint}/{run_id}/log",
                params={"path": path, "original_compiler_attempt": "true"},
            )
            self.assertEqual(denied.status_code, 404, denied.text)
            with cloud_research._transaction() as db:
                for table in (
                    "provider_job_input_caps_v1",
                    "provider_job_input_policy_v1",
                ):
                    saved = db.execute(
                        f"SELECT input_limit FROM {table} WHERE workspace_id=? AND job_id=?",
                        identity,
                    ).fetchone()
                    self.assertEqual(saved[0], small_cap)
        finally:
            with cloud_research._transaction() as db:
                db.execute(
                    "DELETE FROM provider_job_input_caps_v1 WHERE workspace_id=? AND job_id=?",
                    identity,
                )
                db.execute(
                    "UPDATE provider_job_input_policy_v1 SET input_limit=NULL "
                    "WHERE workspace_id=? AND job_id=?",
                    identity,
                )

    async def _exercise_compiler(self, *, compiler_failure=None, bounded=False, role_failure=False):
        fixture = make_gemini_fixture()
        if bounded:
            fixture.bounded_first_call = True
            fixture.selected_model = "gemini-3.6-flash"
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
        vertex = fixture.connection
        sponsored = opaque_connection_id(
            fixture.owner, "chatgpt_sponsored", f"cloud_service_api_key:{workspace.subject_hash}"
        )
        app = FastAPI()
        app.exception_handlers.update(api.app.exception_handlers)
        app.router.routes.extend(api.app.router.routes)
        app.include_router(registration.router())
        app.state.provider_registration = registration
        app.state.provider_registration_enabled = True
        # Exercise the production HTTP middleware stack: local_browser_only
        # wraps auth, then restores the sensitive diagnostic's private cache
        # header after auth's global no-store policy.
        app.middleware("http")(api.local_browser_only)
        budget = ExecutionBudget(
            8, 20000000, Decimal(100), "all_provider", Limits(30, 500000, 1000000, 4000)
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
        guidance = "Check the recurrence against base cases and counterexamples."
        sends = []
        transport_failures = []
        roles = {}
        reached_second_pair = asyncio.Event()
        original = registration.research_resolver
        resumed = False
        vertex_verifier = registration._vertex_scope_verifier
        if not bounded:
            assert vertex_verifier is not None

        def vertex_available(*args, **kwargs):
            return not resumed and vertex_verifier is not None and vertex_verifier(*args, **kwargs)

        def resolver(browser, trusted_budget):
            resolve = original(browser, trusted_budget)

            async def gated(identity):
                if (
                    identity.role == "investigator"
                    and identity.cycle == 2
                    and not resumed
                    and not role_failure
                ):
                    reached_second_pair.set()
                    await asyncio.Event().wait()
                route = await resolve(identity)
                self.assertEqual(
                    route.binding.family, "openai" if resumed and not role_failure else "vertex"
                )
                roles[identity.attempt_id] = identity
                return route

            return gated

        async def adapter(binding, **kwargs):
            async def handler(request):
                self.assertFalse(
                    resumed and not role_failure,
                    "Historical Vertex must not be contacted on Resume",
                )
                body = json.loads(request.content)
                self.assertEqual(request.url.host, "aiplatform.googleapis.com")
                self.assertNotIn("previous_response_id", request.content.decode())
                self.assertEqual(binding.family, "vertex")
                self.assertEqual(binding.model, fixture.selected_model)
                self.assertEqual(binding.effort, "high")
                self.assertEqual(binding.project, project_id)
                self.assertEqual(binding.owner, fixture.owner)
                self.assertEqual(binding.connection_id, vertex)
                self.assertEqual(binding.billing_project, fixture.access.project_id)
                self.assertEqual(binding.location, fixture.access.location)
                self.assertEqual(binding.inference_principal, fixture.access.account_subject)
                self.assertEqual(
                    binding.authorization_generation, fixture.access.credential_generation
                )
                self.assertTrue(
                    request.headers["authorization"] == "Bearer " + fixture.access.access_token
                )
                quota_project = request.headers.get("x-goog-user-project")
                self.assertIn(quota_project, (None, binding.billing_project))
                suffix = (
                    f"/projects/{binding.billing_project}/locations/global/publishers/google/"
                    f"models/{binding.model}:generateContent"
                )
                self.assertIn(request.url.path, ("/v1" + suffix, "/v1beta1" + suffix))
                identity = roles.get(binding.attempt_id)
                role = identity.role if identity is not None else None
                name = "research_reference_compilation" if role is None else "research_" + role
                input_text = body["contents"][0]["parts"][0]["text"]
                wire_sha = hashlib.sha256(request.content).hexdigest()
                with cloud_research._transaction() as db:
                    row = db.execute(
                        "SELECT state,funding,wire_sha FROM provider_attempts_v1 WHERE attempt_id=?",
                        (binding.attempt_id,),
                    ).fetchone()
                    self.assertEqual(tuple(row), ("intent", "google_project", wire_sha))
                saved = rs._read(path, binding.operation_id)
                stage = saved["reference_compilation"]
                if name == "research_reference_compilation":
                    self.assertEqual(sends, [])
                    self.assertEqual(stage["status"], "running")
                    self.assertEqual(saved["steps"], [])
                    self.assertIn(excerpt, input_text)
                    if compiler_failure == "provider_rejected":
                        sends.append((binding.attempt_id, name, wire_sha))
                        return httpx2.Response(
                            404,
                            json={"error": {"code": 404, "status": "NOT_FOUND"}},
                        )
                    if compiler_failure == "provider_rate_limited":
                        sends.append((binding.attempt_id, name, wire_sha))
                        return httpx2.Response(
                            429,
                            json={"error": {"code": 429, "status": "RESOURCE_EXHAUSTED"}},
                        )
                    result = {
                        "guidance": guidance,
                        "selected_source_ids": (
                            ["not-a-frozen-source"]
                            if compiler_failure == "invalid_guidance"
                            else ["proof"]
                        ),
                        "omitted_source_ids": [],
                        "rationale": "Relevant independent method.",
                    }
                else:
                    self.assertEqual(stage["status"], "completed")
                    self.assertEqual(stage["guidance"], guidance)
                    compiler_attempt = stage["admitted_attempt_id"]
                    with cloud_research._transaction() as db:
                        row = db.execute(
                            "SELECT state FROM provider_attempts_v1 WHERE attempt_id=?",
                            (compiler_attempt,),
                        ).fetchone()
                        self.assertEqual(tuple(row), ("settled",))
                    assert identity is not None
                    if role in ("investigator", "skeptic"):
                        self.assertIn(guidance, input_text)
                        cycle = json.loads(input_text)["cycle"]
                        self.assertEqual(cycle, identity.cycle)
                        if role_failure and not resumed and role == "investigator" and cycle == 2:
                            sends.append((binding.attempt_id, name, wire_sha))
                            return httpx2.Response(
                                503, json={"error": {"code": 503, "status": "UNAVAILABLE"}}
                            )
                        result = investigation(cycle) if role == "investigator" else skeptic(cycle)
                        result["context_requests"] = []
                    elif role == "supervisor":
                        self.assertIn(
                            investigation(identity.cycle)["claim"], request.content.decode()
                        )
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
                        self.fail(f"Unexpected schema: {name}")
                sends.append((binding.attempt_id, name, wire_sha))
                return httpx2.Response(
                    200,
                    json={
                        "responseId": binding.attempt_id,
                        "modelVersion": binding.model,
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [
                                        {
                                            "text": (
                                                "not-json"
                                                if compiler_failure == "response_not_accepted"
                                                else json.dumps(result)
                                            )
                                        }
                                    ],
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

            async def checked_handler(request):
                try:
                    return await handler(request)
                except Exception as exc:
                    transport_failures.append(f"{type(exc).__name__}: {exc}")
                    raise

            kwargs["transport"] = httpx2.MockTransport(checked_handler)
            identity = roles.get(binding.attempt_id)
            if identity is not None and identity.role == "supervisor":
                return await dispatch_vertex(binding, **kwargs)
            return await dispatch_vertex_raw(binding, **kwargs)

        async def openai_adapter(prepared, **kwargs):
            binding = prepared.admission.binding

            async def handler(request):
                self.assertTrue(resumed)
                self.assertEqual(binding.family, "openai")
                self.assertEqual(binding.model, "gpt-6.1-sol")
                identity = roles[binding.attempt_id]
                self.assertEqual(identity.cycle, 2)
                body = json.loads(request.content)
                wire = hashlib.sha256(request.content).hexdigest()
                with cloud_research._transaction() as db:
                    row = db.execute(
                        "SELECT state,funding,wire_sha FROM provider_attempts_v1 WHERE attempt_id=?",
                        (binding.attempt_id,),
                    ).fetchone()
                    self.assertEqual(tuple(row), ("intent", "sponsored", wire))
                if identity.role == "supervisor":
                    self.assertNotIn("text", body)
                    self.assertIn(investigation(2)["claim"], body["input"][0]["content"])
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
                    self.assertIn(identity.role, ("investigator", "skeptic"))
                    self.assertIn(guidance, body["input"])
                    self.assertEqual(json.loads(body["input"])["cycle"], 2)
                    result = investigation(2) if identity.role == "investigator" else skeptic(2)
                    result["context_requests"] = []
                sends.append((binding.attempt_id, "research_" + identity.role, wire))
                return httpx.Response(
                    200,
                    json={
                        "status": "completed",
                        "model": binding.model,
                        "usage": {
                            "input_tokens": 120,
                            "output_tokens": 80,
                            "input_tokens_details": {"cached_tokens": 20},
                        },
                        "output": [
                            {
                                "type": "message",
                                "content": [{"type": "output_text", "text": json.dumps(result)}],
                            }
                        ],
                    },
                )

            async def checked_handler(request):
                try:
                    return await handler(request)
                except Exception as exc:
                    transport_failures.append(f"{type(exc).__name__}: {exc}")
                    raise

            return await dispatch_openai(
                prepared, **kwargs, transport=httpx.MockTransport(checked_handler)
            )

        def cap(run_id):
            with cloud_research._transaction() as db:
                return tuple(
                    db.execute(
                        "SELECT cost_scope,cost_limit_units,call_limit,token_limit "
                        "FROM provider_job_caps_v1 WHERE job_id=?",
                        (run_id,),
                    ).fetchone()
                )

        def ledger():
            with cloud_research._transaction() as db:
                return [
                    tuple(row)
                    for row in db.execute(
                        "SELECT attempt_id,state,wire_sha,conflict FROM provider_attempts_v1 "
                        "ORDER BY rowid"
                    )
                ]

        def read(run_id):
            principal = cloud_auth.resolve_session(fixture.raw)
            assert principal is not None
            token = cloud_auth._CURRENT_PRINCIPAL.set(principal)
            try:
                return rs._read(path, run_id)
            finally:
                cloud_auth._CURRENT_PRINCIPAL.reset(token)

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
            patch.object(cloud_auth, "current_principal", fixture.real_principal),
            patch.object(cloud_workspaces, "workspace_for_subject", return_value=workspace),
            patch.object(api, "_PROVIDER_RELEASE_READY", True),
            patch.object(registration, "research_resolver", side_effect=resolver),
            (
                nullcontext()
                if bounded
                else patch.object(
                    registration, "_vertex_scope_verifier", side_effect=vertex_available
                )
            ),
            patch.object(research_role_ingress, "dispatch_openai", side_effect=openai_adapter),
            patch.object(chat, "dispatch_openai", side_effect=openai_adapter),
            patch.object(rs, "select_method_sources", return_value=catalog),
            patch.object(OptimizationConfig, "for_new_session", return_value=OptimizationConfig()),
            patch.object(rs, "auth_context", side_effect=AssertionError("Legacy auth")),
            patch.object(rs, "configuration", side_effect=AssertionError("Legacy configuration")),
            patch.object(chat, "respond", side_effect=AssertionError("Legacy supervisor")),
            patch.object(research_auxiliary_ingress, "dispatch_vertex_raw", side_effect=adapter),
            patch.object(research_role_ingress, "dispatch_vertex_raw", side_effect=adapter),
            patch.object(chat, "dispatch_vertex", side_effect=adapter),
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
                        "connection_id": vertex,
                    },
                )
                self.assertEqual(selected.status_code, 200, selected.text)
                models = await client.get(f"{prefix}/{vertex}/models")
                self.assertEqual(models.status_code, 200, models.text)
                preference = await client.put(
                    f"{prefix}/{vertex}/preferences",
                    json={
                        "operation_id": str(uuid4()),
                        "expected_revision": models.json()["revision"],
                        "model_id": fixture.selected_model,
                        "thinking_id": "high",
                    },
                )
                self.assertEqual(preference.status_code, 200, preference.text)
                endpoint = "/api/projects/research-sessions"
                payload = {
                    "path": path,
                    "strategy_id": strategy.id,
                    "expected_project_id": project_id,
                    "expected_binding": vertex,
                    "idempotency_key": str(uuid4()),
                    "session_settings": {"turn_limit": 2, "supervisor_mode": "none"},
                }
                try:
                    start = await client.post(endpoint + "/start", json=payload)
                    self.assertEqual(start.status_code, 200, start.text)
                    run_id = start.json()["id"]

                    async def await_closed_compiler():
                        async with asyncio.timeout(30):
                            while True:
                                worker = rs._tasks.get(run_id)
                                if worker is not None and not worker.done():
                                    await asyncio.shield(worker)
                                saved = read(run_id)
                                if saved["status"] == "paused" and (
                                    saved["reference_compilation"]["status"] == "interrupted"
                                ):
                                    return saved
                                await asyncio.sleep(0.01)

                    if compiler_failure is not None:
                        state = await await_closed_compiler()
                        stage = state["reference_compilation"]
                        self.assertEqual(state["status"], "paused", state.get("message"))
                        self.assertEqual(state.get("calls_used"), 0)
                        self.assertEqual(state["steps"], [])
                        self.assertFalse(roles)
                        self.assertFalse(transport_failures)
                        self.assertEqual(stage["status"], "interrupted")
                        self.assertEqual(len(stage["attempts"]), 1)
                        self.assertEqual(len(sends), 1)
                        entry = stage["attempts"][0]
                        self.assertEqual(entry["failure_type"], compiler_failure)
                        self.assertEqual(entry["attempt_id"], sends[0][0])
                        self.assertEqual(entry["retry_decision"], "not_retryable")
                        self.assertEqual(entry["inference_observation"]["connection_id"], vertex)
                        self.assertEqual(
                            entry["inference_observation"]["funding"], "google_project"
                        )
                        rows, gap = session_observability.attempts(state, include_auxiliary=True)
                        self.assertEqual(gap, 0)
                        self.assertEqual(len(rows), 1)
                        # Historical checkpoints lack attempt_number. They must
                        # still project exactly one row for this durable ID.
                        historical = {
                            **state,
                            "reference_compilation": {
                                k: v for k, v in stage.items() if k != "attempt_number"
                            },
                        }
                        self.assertEqual(len(session_observability.attempts(historical)[0]), 1)
                        known = compiler_failure in ("invalid_guidance", "response_not_accepted")
                        self.assertEqual(entry["usage_status"], "known" if known else "unknown")
                        self.assertEqual(
                            ledger(),
                            [(sends[0][0], "settled" if known else "unknown", sends[0][2], 0)],
                        )
                        self.assertIn(
                            "separately admitted budget" if known else "Do not retry",
                            state["message"],
                        )
                        if not known:
                            self.assertEqual(
                                entry["provider_http_status"],
                                404 if compiler_failure == "provider_rejected" else 429,
                            )
                            self.assertEqual(
                                entry["inference_observation"]["receipt_state"], "unknown"
                            )
                        original_cap = cap(run_id)
                        self.assertEqual(original_cap[2:], (budget.call_limit, budget.token_limit))
                        self.assertEqual(rows[0]["status"], "interrupted")
                        self.assertEqual(
                            rows[0]["attempt_status"], "settled" if known else "unknown"
                        )
                        with cloud_research._transaction() as db:
                            physical = db.execute(
                                "SELECT * FROM provider_attempts_v1 WHERE attempt_id=?",
                                (entry["attempt_id"],),
                            ).fetchone()
                        assert physical is not None
                        self.assertEqual(
                            physical["claim_id"], entry["inference_observation"]["claim_id"]
                        )
                        self.assertEqual(physical["funding"], "google_project")
                        self.assertEqual(physical["model"], fixture.selected_model)
                        self.assertEqual(physical["effort"], "high")
                        if not known:
                            self.assertIsNone(physical["charged_units"])
                            self.assertGreater(physical["held_units"], 0)
                        item = {
                            "call_id": entry["attempt_id"],
                            "purpose": "reference_compiler",
                            "status": physical["state"],
                            "input_tokens": physical["observed_input"],
                            "output_tokens": physical["observed_output"],
                            "input_token_bound": physical["input_bound"],
                            "output_token_reservation": physical["output_bound"],
                            "cost_bound_usd": (
                                physical["charged_units"] if known else physical["held_units"]
                            )
                            / 1_000_000,
                            "claim_id": physical["claim_id"],
                            "wire_sha256": physical["wire_sha"],
                        }
                        projection = {**state, "hard_budget_ledger": {"calls": [item]}}
                        report = session_observability.purpose_observation(projection, rows)
                        self.assertTrue(report["ledger_reconciled"], report)
                        bucket = report["by_purpose"]["reference_compiler"]
                        if known:
                            self.assertEqual(bucket["known_settled_input_tokens"], 120)
                            self.assertEqual(bucket["known_settled_output_tokens"], 80)
                        else:
                            self.assertEqual(
                                bucket["known_held_input_tokens"], physical["input_bound"]
                            )
                        original_ledger = ledger()
                        if compiler_failure == "provider_rejected":
                            await self._assert_original_404_diagnostic(
                                client,
                                endpoint,
                                run_id,
                                path,
                                entry,
                                physical,
                                fixture.selected_model,
                                fixture.owner,
                                project_id,
                            )
                            self.assertEqual(cap(run_id), original_cap)
                            self.assertEqual(ledger(), original_ledger)
                            self.assertEqual(read(run_id)["reference_compilation"], stage)
                            self.assertEqual(len(sends), 1)
                        control = f"{endpoint}/{run_id}/control"
                        response = await client.post(
                            control, json={"path": path, "action": "resume"}
                        )
                        self.assertEqual(response.status_code, 400, response.text)
                        advice = "separately admitted budget" if known else "Do not retry"
                        self.assertIn(advice, response.json()["error"])
                        self.assertEqual(read(run_id)["reference_compilation"], stage)
                        self.assertEqual(ledger(), original_ledger)
                        self.assertEqual(len(sends), 1)
                        inventory = await client.get(prefix)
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
                        self.assertEqual(preference.json()["status"], "applied")
                        resumed = True
                        response = await client.post(
                            control, json={"path": path, "action": "resume"}
                        )
                        self.assertEqual(response.status_code, 400, response.text)
                        self.assertIn(advice, response.json()["error"])
                        again = read(run_id)
                        self.assertEqual(again["reference_compilation"], stage)
                        self.assertEqual(ledger(), original_ledger)
                        self.assertEqual(cap(run_id), original_cap)
                        self.assertEqual(len(sends), 1)
                        self.assertFalse(roles)
                        self.assertFalse(transport_failures)
                        return
                    if role_failure:
                        task = rs._tasks.get(run_id)
                        if task is not None:
                            await asyncio.wait_for(task, timeout=30)
                        stopped = read(run_id)
                        self.assertIn(stopped["status"], ("paused", "stopped"))
                        self.assertEqual(len(stopped["artifacts"]), 1)
                        failed = stopped["steps"][-1]
                        self.assertEqual(failed["status"], "interrupted")
                        self.assertEqual((failed["role"], failed["cycle"]), ("investigator", 2))
                        before = ledger()
                        original_cap = cap(run_id)
                        self.assertEqual(before[-1][0:2], (failed["id"], "unknown"))
                        resumed = True
                        response = await client.post(
                            f"{endpoint}/{run_id}/control", json={"path": path, "action": "resume"}
                        )
                        self.assertEqual(response.status_code, 200, response.text)
                        task = rs._tasks.get(run_id)
                        if task is not None:
                            await asyncio.wait_for(task, timeout=30)
                        final = read(run_id)
                        self.assertFalse(transport_failures)
                        self.assertEqual(final["artifacts"][:1], stopped["artifacts"])
                        self.assertEqual(len(final["artifacts"]), 2, final.get("message"))
                        self.assertEqual(final["steps"][: len(stopped["steps"])], stopped["steps"])
                        self.assertEqual(cap(run_id), original_cap)
                        self.assertEqual(ledger()[: len(before)], before)
                        self.assertEqual(len({attempt for attempt, _, _ in sends}), len(sends))
                        replacements = final["steps"][len(stopped["steps"]) :]
                        self.assertEqual(
                            [(step["role"], step["status"]) for step in replacements],
                            [("investigator", "completed"), ("skeptic", "completed")],
                        )
                        self.assertTrue(
                            all(step["provenance"]["provider"] == "vertex" for step in replacements)
                        )
                        return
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
                                ledger(),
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
                    names = [name for _, name, _ in sends]
                    self.assertEqual(names[0], "research_reference_compilation")
                    self.assertEqual(names.count("research_reference_compilation"), 1)
                    self.assertEqual(names.count("research_investigator"), 1)
                    self.assertEqual(names.count("research_skeptic"), 1)
                    self.assertEqual(names.count("research_supervisor"), 1)
                    self.assertEqual(len(sends), 4)
                    principal = cloud_auth.resolve_session(fixture.raw)
                    assert principal is not None
                    token = cloud_auth._CURRENT_PRINCIPAL.set(principal)
                    try:
                        saved = rs._read(path, run_id)
                        stage = saved["reference_compilation"]
                        self.assertEqual(stage["status"], "completed")
                        self.assertEqual(len(saved["artifacts"]), 1)
                        self.assertEqual(saved["supervisor_reviews"][0]["status"], "completed")
                        self.assertEqual(len(stage["attempts"]), 1)
                        observation = stage["attempts"][0]["inference_observation"]
                        self.assertEqual(observation["wire_sha256"], sends[0][2])
                        self.assertEqual(observation["attempt_id"], sends[0][0])
                        self.assertEqual(observation["funding"], "google_project")
                        self.assertEqual(observation["connection_id"], vertex)
                    finally:
                        cloud_auth._CURRENT_PRINCIPAL.reset(token)
                    self.assertEqual(
                        ledger(),
                        [(attempt, "settled", wire, 0) for attempt, _, wire in sends],
                    )
                    before = ledger()
                    original_cap = cap(run_id)
                    self.assertEqual(original_cap[2:], (budget.call_limit, budget.token_limit))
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
                    self.assertEqual(selected.json()["status"], "applied")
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
                    self.assertEqual(preference.json()["status"], "applied")
                    resumed = True
                    response = await client.post(control, json={"path": path, "action": "resume"})
                    self.assertEqual(response.status_code, 200, response.text)
                    task = rs._tasks[run_id]
                    await asyncio.wait_for(task, timeout=30)
                    after = ledger()
                    self.assertFalse(transport_failures)
                    self.assertEqual(cap(run_id), original_cap)
                    self.assertEqual(after[: len(before)], before)
                    self.assertEqual(
                        after,
                        [(attempt, "settled", wire, 0) for attempt, _, wire in sends],
                    )
                    final_names = [name for _, name, _ in sends]
                    self.assertEqual(final_names.count("research_reference_compilation"), 1)
                    self.assertEqual(final_names.count("research_investigator"), 2)
                    self.assertEqual(final_names.count("research_skeptic"), 2)
                    self.assertEqual(final_names.count("research_supervisor"), 2)
                    self.assertEqual(len(sends), 7)
                    self.assertEqual(len({attempt for attempt, _, _ in sends}), len(sends))
                    token = cloud_auth._CURRENT_PRINCIPAL.set(principal)
                    try:
                        final = rs._read(path, run_id)
                        self.assertEqual(final["reference_compilation"], stage)
                        self.assertEqual(final["artifacts"][:1], saved["artifacts"])
                        self.assertEqual(len(final["artifacts"]), 2)
                        reviews = final["supervisor_reviews"]
                        self.assertEqual(len(reviews), 2)
                        self.assertEqual(reviews[:1], saved["supervisor_reviews"])
                        for review, family in zip(reviews, ("vertex", "openai"), strict=True):
                            self.assertEqual(review["status"], "completed", review.get("reason"))
                            self.assertEqual(review["attempt_status"], "settled")
                            self.assertEqual(review["inference_observation"]["provider"], family)
                            self.assertEqual(
                                review["inference_observation"]["receipt_state"], "terminal"
                            )
                        self.assertIn(final["status"], ("ended", "completed"))
                        self.assertEqual(observation["provider"], "vertex")
                        self.assertEqual(observation["model"], fixture.selected_model)
                    finally:
                        cloud_auth._CURRENT_PRINCIPAL.reset(token)
                    # A terminal receipt belongs to the original authored Start,
                    # not whichever provider happens to be selected today.
                    for binding in (payload["expected_binding"], sponsored, None):
                        replay = await client.post(
                            endpoint + "/start", json={**payload, "expected_binding": binding}
                        )
                        self.assertEqual(replay.status_code, 200, replay.text)
                        self.assertEqual(replay.json()["id"], run_id)
                        self.assertEqual(ledger(), after)
                        self.assertEqual(cap(run_id), original_cap)
                        self.assertEqual(len(sends), 7)
                    changed = await client.post(
                        endpoint + "/start",
                        json={**payload, "browser_presence_required": True},
                    )
                    self.assertEqual(changed.status_code, 400, changed.text)
                    for binding in (payload["expected_binding"], None):
                        fresh = await client.post(
                            endpoint + "/start",
                            json={
                                **payload,
                                "idempotency_key": str(uuid4()),
                                "expected_binding": binding,
                            },
                        )
                        self.assertEqual(fresh.status_code, 400, fresh.text)
                    self.assertEqual(ledger(), after)
                    self.assertEqual(cap(run_id), original_cap)
                    self.assertEqual(len(sends), 7)
                finally:
                    if task is not None and not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
