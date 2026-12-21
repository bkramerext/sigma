"""Signed-in saved-PMT model-test route regression, isolated upstream fixtures."""

import asyncio
import hashlib
import json
import os
import time
import unittest
from contextlib import asynccontextmanager, nullcontext
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import httpx2
import test_provider_sponsored_route_1340 as sponsored_fixture
from fastapi import FastAPI
from pydantic_ai.messages import ModelRequest, UserPromptPart

from sigma import (
    ai_store,
    chatgpt_auth,
    cloud_auth,
    cloud_personal,
    cloud_research,
    cloud_sponsor,
    cloud_workspaces,
    login_sessions,
    openai_connection,
)
from sigma.inference_adapter import (
    AttemptAuthority,
    CredentialLease,
    InferenceBinding,
    dispatch_openai,
)
from sigma.inference_vertex import dispatch_vertex
from sigma.projects import ProjectError
from sigma.provider_inventory import reviewed_vertex_capability
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_model_test import (
    ROUTINE_LIMITS,
    ROUTINE_PROMPT,
    DiagnosticResponse,
    _explicit_selection,
    _routine_schema,
)
from sigma.provider_native_claims import _schema as native_schema
from sigma.provider_openai_authority import context_scope
from sigma.provider_registration import ProviderRegistration
from sigma.provider_settings import PMTSlot, ProviderSettings
from sigma.provider_workspace_operations import WorkspaceOperation, _require_no_native_claim
from sigma.provider_workspace_operations import _schema as registered_schema


class SavedModelTestHTTP(unittest.IsolatedAsyncioTestCase):
    owner: str
    raw: str
    connection: str
    browser: BrowserAuthority
    registration: ProviderRegistration
    store: ProviderSettings

    asyncSetUp = sponsored_fixture.SponsoredRouteTests.asyncSetUp

    async def prepare_saved_slots(self):
        workspace = cloud_workspaces.current()
        assert workspace is not None
        async with ai_store.transaction_at(
            ai_store.personal_directory_for_subject(self.owner)
        ) as state:
            state["mode"] = "chatgpt"
            state["active"] = "fixture-account"
            state["accounts"]["fixture-account"] = {
                "access_token": "fixture-personal-token",
                "expires_at": time.time() + 3600,
                "scopes": sorted(chatgpt_auth.PLAN_SCOPES),
                "email": "fixture@example.invalid",
            }
        context = await cloud_personal.auth_context(workspace.subject_hash)
        personal = context_scope(self.browser, "chatgpt", context)
        cache_key = hashlib.sha256(b"chatgptfixture-personal-token").hexdigest()
        cache = patch.dict(
            openai_connection._credential_states,
            {
                cache_key: openai_connection._CredentialState(
                    result={"status": "connected", "checked_at": "fixture", "ttl_seconds": 300},
                    checked_at=time.monotonic(),
                    known={"gpt-6.1-sol"},
                    last_verified_at=time.monotonic(),
                )
            },
        )
        cache.start()
        self.addCleanup(cache.stop)
        self.registration = ProviderRegistration(
            self.store._path.parent,
            bounded_vertex_admission=True,
            managed_local_candidate=True,
        )
        self.store = self.registration.store
        app = FastAPI()
        app.include_router(self.registration.router())
        raw = patch.object(cloud_auth, "_raw_session", return_value=self.raw)
        raw.start()
        self.addCleanup(raw.stop)
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://localhost:9999",
            headers={"Origin": "http://localhost:9999"},
        )
        self.addAsyncCleanup(client.aclose)
        return client, personal.connection_id

    async def select_saved(self, client, slot: PMTSlot, connection_id: str):
        prefix = "/api/ai/providers"
        inventory = await client.get(prefix)
        self.assertEqual(inventory.status_code, 200, inventory.text)
        chosen = await client.post(
            prefix + "/select",
            json={
                "operation_id": str(uuid4()),
                "expected_revision": inventory.json()["revision"],
                "connection_id": connection_id,
                "slot": slot,
            },
        )
        self.assertEqual(chosen.json()["status"], "applied", chosen.text)
        catalog = await client.get(f"{prefix}/{connection_id}/models", params={"slot": slot})
        self.assertEqual(catalog.status_code, 200, catalog.text)
        preference = await client.put(
            f"{prefix}/{connection_id}/preferences",
            json={
                "operation_id": str(uuid4()),
                "expected_revision": catalog.json()["revision"],
                "model_id": "gpt-6.1-sol",
                "thinking_id": "medium",
                "slot": slot,
            },
        )
        self.assertEqual(preference.json()["status"], "applied", preference.text)
        selected = await _explicit_selection(self.registration, self.browser, slot)
        self.assertEqual(selected.connection_id, connection_id)
        self.assertEqual((selected.model, selected.effort), ("gpt-6.1-sol", "medium"))
        self.assertEqual(selected.reasoning_mode, "standard")
        return selected

    async def test_repeatable_gemini_metadata_check_does_not_reserve_or_execute(self):
        client, personal_id = await self.prepare_saved_slots()
        await self.select_saved(client, "primary", personal_id)
        path = "/api/ai/providers/model-test/check"
        params = {"slot": "primary", "operation_id": str(uuid4())}
        # The real route must reject a different provider before Google access.
        self.assertEqual((await client.post(path, params=params)).status_code, 404)
        self.assertEqual(
            (await client.post(path, params={**params, "slot": "invalid"})).status_code, 404
        )
        scope = SimpleNamespace(
            inference_principal="fixture-google-subject",
            billing_project="fixture-project",
            location="global",
            authorization_generation="fixture-generation",
        )
        selected = SimpleNamespace(
            connection_id="fixture-gemini",
            slot="primary",
            kind="gemini",
            family="vertex",
            transport_mode="gemini",
            scope=scope,
            model="gemini-3.6-flash",
            effort="low",
            reasoning_mode="standard",
            selection_revision="r1",
            preference_revision="p1",
            catalog_current=lambda: True,
            dispatch_fence=lambda *_args: nullcontext(),
        )
        access = SimpleNamespace(
            connection_id=selected.connection_id,
            account_subject=scope.inference_principal,
            project_id=scope.billing_project,
            location=scope.location,
            credential_generation=scope.authorization_generation,
            access_token="fixture-access-token",
        )
        validation = {
            "iam": "verified",
            "vertex_api": "enabled",
            "billing": "unknown",
        }
        service = SimpleNamespace(
            access=AsyncMock(return_value=access),
            _validate_project=AsyncMock(return_value=validation),
            dispatch_fence=lambda *_args: nullcontext(),
        )

        @asynccontextmanager
        async def service_for_principal(*_args, **_kwargs):
            yield service

        with (
            patch("sigma.provider_model_test._logged_explicit_selection", return_value=selected),
            patch(
                "sigma.provider_model_test.gemini_connection.service_for_verified_principal",
                service_for_principal,
            ),
            patch("sigma.provider_model_test.role_fence", return_value=nullcontext()),
            patch("sigma.provider_model_test.reserve_model_test") as reserve,
            patch("sigma.provider_model_test.execute_model_test") as execute,
        ):
            for _ in range(2):
                params["operation_id"] = str(uuid4())
                response = await client.post(path, params=params)
                self.assertEqual(response.status_code, 200, response.text)
                result = response.json()
                self.assertEqual(result["operation_id"], params["operation_id"])
                self.assertEqual(result["project_access"], validation)
                self.assertFalse(result["generation_verified"])
                self.assertEqual(result["preference_revision"], "p1")
                self.assertNotIn(access.access_token, response.text)
            self.assertEqual(service.access.await_count, 2)
            self.assertEqual(service._validate_project.await_count, 2)
            access.project_id = "wrong-project"
            self.assertEqual((await client.post(path, params=params)).status_code, 404)
            reserve.assert_not_called()
            execute.assert_not_called()

    async def test_routine_probe_uses_real_structured_vertex_adapter(self):
        binding = InferenceBinding(
            owner=self.browser.owner,
            project="fixture",
            operation_id=str(uuid4()),
            attempt_id=str(uuid4()),
            connection_id="fixture-gemini",
            family="vertex",
            kind="gemini",
            funding="google_project",
            inference_principal="fixture-subject",
            billing_project="fixture-project",
            location="global",
            authorization_generation="fixture-generation",
            model="gemini-3.6-flash",
            effort="low",
        )
        sends = []

        async def admit(wire, _lease, _claim):
            body = json.loads(wire.body)
            self.assertEqual(
                body["contents"], [{"role": "user", "parts": [{"text": ROUTINE_PROMPT}]}]
            )
            self.assertTrue(_routine_schema(body["generationConfig"]), body)
            self.assertEqual(wire.output_limit, ROUTINE_LIMITS.output_tokens)

        authority = SimpleNamespace(
            resolve=AsyncMock(return_value=CredentialLease(binding, {"access_token": "fixture"})),
            before_dispatch=AsyncMock(side_effect=admit),
            finish=AsyncMock(),
        )

        def upstream(request):
            sends.append(request.url.path)
            return httpx2.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [{"text": '{"answer":"OK"}'}],
                            },
                            "finishReason": "STOP",
                            "index": 0,
                        }
                    ],
                    "modelVersion": binding.model,
                    "responseId": "fixture-response",
                    "usageMetadata": {
                        "promptTokenCount": 12,
                        "candidatesTokenCount": 6,
                        "thoughtsTokenCount": 0,
                        "cachedContentTokenCount": 0,
                        "totalTokenCount": 18,
                    },
                },
            )

        observations = []
        answer = await dispatch_vertex(
            binding,
            capability=reviewed_vertex_capability(binding),
            messages=[ModelRequest(parts=[UserPromptPart(ROUTINE_PROMPT)])],
            schema=DiagnosticResponse,
            limits=ROUTINE_LIMITS,
            authority=cast(AttemptAuthority, authority),
            transport=httpx2.MockTransport(upstream),
            on_observation=observations.append,
        )
        self.assertEqual(answer.answer, "OK")
        self.assertEqual(
            sends,
            [
                "/v1/projects/fixture-project/locations/global/publishers/google/models/"
                "gemini-3.6-flash:generateContent"
            ],
        )
        self.assertEqual(authority.before_dispatch.await_count, 1)
        self.assertEqual(authority.finish.await_count, 1)
        self.assertEqual(len(observations), 1)
        self.assertEqual(observations[0].receipt.state, "terminal")
        self.assertEqual(observations[0].terminal_reason, "STOP")

    async def test_explicit_routine_gemini_uses_reviewed_budget_without_grant(self):
        client, _ = await self.prepare_saved_slots()
        selected = SimpleNamespace(
            slot="primary",
            connection_id="fixture-gemini",
            kind="gemini",
            family="vertex",
            transport_mode="gemini",
            model="gemini-3.6-flash",
            effort="low",
            reasoning_mode="standard",
            selection_revision="r1",
            preference_revision="p1",
            scope=SimpleNamespace(
                location="global",
                owner=self.browser.owner,
                capability_revision="cap",
                authorization_generation="auth",
                inference_principal="subject",
                billing_project="fixture-project",
            ),
        )
        path = "/api/ai/providers/model-test"
        fields = (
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
            "one_shot",
            "routine",
        )
        with (
            patch("sigma.provider_model_test._logged_explicit_selection", return_value=selected),
            patch("sigma.provider_model_test._one_shot_used", side_effect=AssertionError),
            patch(
                "sigma.provider_model_test.execute_model_test",
                return_value={"status": "fixture"},
            ) as execute,
        ):
            for _ in range(2):
                params = {"slot": "primary", "operation_id": str(uuid4()), "routine": "true"}
                response = await client.post(path + "/preview", params=params)
                self.assertEqual(response.status_code, 200, response.text)
                preview = response.json()
                self.assertEqual(preview["status"], "ready")
                self.assertTrue(preview["execution_available"])
                self.assertFalse(preview["one_shot"])
                self.assertTrue(preview["routine"])
                self.assertEqual(
                    preview["maximum_reviewed_liability_usd"],
                    preview["maximum_test_liability_usd"],
                )
                body = {key: preview[key] for key in fields} | {"consented": True}
                # The legacy grant or policy must not be substituted after preview.
                for changed in ({"one_shot": True}, {"routine": False}):
                    rejected = await client.post(path + "/execute", json=body | changed)
                    self.assertEqual(rejected.status_code, 409, rejected.text)
                response = await client.post(path + "/execute", json=body)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertTrue(execute.call_args.args[2].routine)
            self.assertEqual(execute.await_count, 2)

    async def test_exact_saved_personal_and_sponsored_slots(self):
        client, personal_id = await self.prepare_saved_slots()
        prefix = "/api/ai/providers/model-test"
        absent = await client.post(
            prefix + "/preview", params={"slot": "secondary", "operation_id": str(uuid4())}
        )
        self.assertEqual(absent.status_code, 404)
        primary = await self.select_saved(client, "primary", personal_id)
        secondary = await self.select_saved(client, "secondary", self.connection)
        self.assertEqual((primary.kind, primary.transport_mode), ("chatgpt", "chatgpt"))
        self.assertEqual(
            (secondary.kind, secondary.transport_mode), ("chatgpt_sponsored", "api_key")
        )
        self.assertNotEqual(primary.scope.inference_principal, secondary.scope.inference_principal)
        self.assertEqual(self.store.selection(self.owner).requested, personal_id)
        self.assertEqual(
            self.store.selection(self.owner, slot="secondary").requested, self.connection
        )
        missing = await client.get(prefix + "/status/" + str(uuid4()))
        self.assertEqual(missing.status_code, 404)
        invalid = await client.post(prefix + "/execute", json={"consented": False})
        self.assertEqual(invalid.status_code, 422)
        self.assertEqual(invalid.json()["status"], "invalid_consent")
        self.assertNotIn("fixture-personal-token", missing.text + invalid.text)

    async def preview_native(self, client, slot, funding="personal"):
        prefix = "/api/ai/providers/model-test"
        operation = str(uuid4())
        response = await client.post(
            prefix + "/preview", params={"slot": slot, "operation_id": operation}
        )
        self.assertEqual(response.status_code, 200, response.text)
        preview = response.json()
        self.assertEqual(preview["operation_id"], operation)
        self.assertEqual(preview["slot"], slot)
        self.assertEqual(
            (preview["model"], preview["effort"], preview["mode"]),
            ("gpt-6.1-sol", "medium", "standard"),
        )
        self.assertEqual(
            (preview["transport"], preview["funding"], preview["budget_kind"]),
            ("chatgpt", funding, "native_subscription_allowance"),
        )
        self.assertEqual(preview["status"], "ready")
        self.assertIs(preview["execution_available"], True)
        self.assertIs(preview["one_shot"], False)
        self.assertEqual(preview["call_limit"], 1)
        for field in (
            "region",
            "maximum_reviewed_liability_usd",
            "maximum_test_liability_usd",
            "total_token_bound",
            "output_token_bound",
        ):
            self.assertIsNone(preview[field], field)
        return {
            key: preview[key]
            for key in (
                "operation_id",
                "slot",
                "model",
                "effort",
                "mode",
                "transport",
                "funding",
                "budget_kind",
                "region",
                "selection_revision",
                "preference_revision",
                "budget_commitment",
                "scope_commitment",
                "one_shot",
            )
        } | {"consented": True}

    @staticmethod
    def native_response(text="OK", *, partial=False):
        raw = {
            "id": "resp_fixture",
            "status": "completed",
            "model": "gpt-6.1-sol",
            "output": [
                {
                    "type": "message",
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": text, "annotations": []}],
                }
            ],
            "usage": {
                "input_tokens": 20,
                "output_tokens": 600,
                "input_tokens_details": {"cached_tokens": 0},
                "output_tokens_details": {"reasoning_tokens": 598},
            },
        }
        events = [{"type": "response.created", "response": {"id": raw["id"]}}]
        if partial:
            events.append({"type": "response.output_text.delta", "delta": text})
        else:
            events.append({"type": "response.completed", "response": raw})
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content="".join(
                "data: " + json.dumps(event | {"sequence_number": index}) + "\n\n"
                for index, event in enumerate(events)
            ),
        )

    def native_transport(self, handler):
        # Inject only below the real registered route/authority/ledger. An
        # unexpected Vertex call fails even if code incorrectly attempts fallback.
        transport = httpx.MockTransport(handler)

        async def dispatch(*args, **kwargs):
            kwargs["transport"] = transport
            return await dispatch_openai(*args, **kwargs)

        native = patch("sigma.provider_native_model_test.dispatch_openai", side_effect=dispatch)
        vertex = patch(
            "sigma.inference_vertex.dispatch_vertex",
            side_effect=AssertionError("Unexpected provider fallback"),
        )
        self.addCleanup(native.stop)
        self.addCleanup(vertex.stop)
        native.start()
        vertex.start()

    async def original(self, client, body):
        response = await client.get("/api/ai/providers/model-test/status/" + body["operation_id"])
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["operation_id"], body["operation_id"])
        self.assertEqual(result["slot"], body["slot"])
        self.assertEqual(result["funding"], body["funding"])
        self.assertEqual(result["budget_kind"], "native_subscription_allowance")
        return result

    async def test_sponsored_plan_exact_slots_once_and_original_accounting(self):
        client, personal_id = await self.prepare_saved_slots()
        await self.select_saved(client, "primary", personal_id)
        sponsor_email = "designated@example.invalid"
        token = "fixture-sponsor-plan-token"
        account = {
            "email": sponsor_email,
            "access_token": token,
            "expires_at": time.time() + 3600,
            "scopes": sorted(chatgpt_auth.PLAN_SCOPES),
        }
        with patch.dict(
            os.environ,
            {
                "SIGMA_CLOUD_INFERENCE_PROVIDER": "chatgpt",
                "SIGMA_CLOUD_SPONSOR_EMAIL": sponsor_email,
            },
        ):
            async with ai_store.sponsor_transaction() as state:
                state["mode"] = "chatgpt"
                state["accounts"] = {
                    "designated": account,
                    "other": dict(account, email="other@example.invalid", access_token="other"),
                }
                state["active"] = "other"
            sponsor_context = {
                "status": "connected",
                "account_id": "designated",
                "account": account,
            }
            cache_key = hashlib.sha256(("chatgpt" + token).encode()).hexdigest()
            with (
                patch.object(cloud_sponsor, "sponsor_session", return_value=sponsor_context),
                patch.dict(
                    openai_connection._credential_states,
                    {
                        cache_key: openai_connection._CredentialState(
                            result={
                                "status": "connected",
                                "checked_at": "fixture",
                                "ttl_seconds": 300,
                            },
                            checked_at=time.monotonic(),
                            known={"gpt-6.1-sol"},
                            last_verified_at=time.monotonic(),
                        )
                    },
                ),
            ):
                context = await openai_connection.sponsored_auth_context()
                scope = context_scope(self.browser, "chatgpt_sponsored", context)
                sends = []

                def respond(request):
                    sends.append(request)
                    self.assertEqual(request.headers["Authorization"], "Bearer " + token)
                    wire = json.loads(request.content)
                    self.assertEqual(wire["model"], "gpt-6.1-sol")
                    self.assertEqual(wire["reasoning"], {"effort": "medium"})
                    self.assertEqual(wire["instructions"], "Reply with exactly OK.")
                    self.assertNotIn("max_output_tokens", wire)
                    return self.native_response()

                self.native_transport(respond)
                prefix = "/api/ai/providers/model-test"
                for count, slot in enumerate(("secondary", "primary"), 1):
                    await self.select_saved(client, slot, scope.connection_id)
                    body = await self.preview_native(client, slot, "sponsored")
                    wrong = await client.post(
                        prefix + "/execute", json=body | {"funding": "personal"}
                    )
                    self.assertEqual(wrong.status_code, 409, wrong.text)
                    self.assertEqual(len(sends), count - 1)
                    executed = await client.post(prefix + "/execute", json=body)
                    self.assertEqual(executed.status_code, 200, executed.text)
                    result = executed.json()
                    self.assertEqual(result["status"], "model_responded")
                    self.assertEqual(result["funding"], "sponsored")
                    self.assertTrue(result["physical_receipt_verified"])
                    await client.post(prefix + "/execute", json=body)
                    self.assertEqual(await self.original(client, body), result)
                    self.assertEqual(len(sends), count)
                    with cloud_research._transaction() as db:
                        row = db.execute(
                            "SELECT funding,state,job_id,call_id,reserved_units "
                            "FROM native_workspace_claims_v1 WHERE operation_id=?",
                            (body["operation_id"],),
                        ).fetchone()
                        self.assertEqual(tuple(row)[:2], ("sponsored", "usage_estimated"))
                        self.assertTrue(row["job_id"] and row["call_id"])
                        self.assertLessEqual(row["reserved_units"], cloud_research._usd_units(0.01))
                    if slot == "primary":
                        await self.select_saved(client, "primary", personal_id)
                        self.assertEqual(await self.original(client, body), result)
                        self.assertEqual(len(sends), 2)

    async def test_registered_native_exact_both_slots_and_diagnostics(self):
        client, personal_id = await self.prepare_saved_slots()
        await self.select_saved(client, "primary", personal_id)
        await self.select_saved(client, "secondary", personal_id)
        prefix = "/api/ai/providers/model-test"
        sends = []

        def respond(request):
            sends.append(request)
            self.assertEqual(request.headers["Authorization"], "Bearer fixture-personal-token")
            wire = json.loads(request.content)
            self.assertEqual(wire["model"], "gpt-6.1-sol")
            self.assertEqual(wire["reasoning"], {"effort": "medium"})
            self.assertIs(wire["stream"], True)
            self.assertIs(wire["store"], False)
            self.assertNotIn("max_output_tokens", wire)
            self.assertEqual(wire["instructions"], "Reply with exactly OK.")
            self.assertEqual(len(wire["input"]), 1)
            return self.native_response()

        self.native_transport(respond)
        last_body = last_result = None
        with self.assertLogs("sigma.lifecycle.model_test", level="INFO") as captured:
            for count, slot in enumerate(("primary", "secondary"), 1):
                body = await self.preview_native(client, slot)
                invalid = await client.post(
                    prefix + "/execute", json=body | {"scope_commitment": "a" * 64}
                )
                self.assertEqual(invalid.status_code, 409, invalid.text)
                self.assertEqual(len(sends), count - 1)
                operation_id = body["operation_id"]
                assert isinstance(operation_id, str)
                missing = await client.get(prefix + "/status/" + operation_id)
                self.assertEqual(missing.status_code, 404)
                executed = await client.post(prefix + "/execute", json=body)
                self.assertEqual(executed.status_code, 200, executed.text)
                result = await self.original(client, body)
                self.assertEqual(executed.json(), result)
                self.assertEqual(result["status"], "model_responded")
                self.assertEqual(result["http_status"], 200)
                self.assertIs(result["physical_receipt_verified"], True)
                await client.post(prefix + "/execute", json=body)
                self.assertEqual(await self.original(client, body), result)
                self.assertEqual(len(sends), count)
                with cloud_research._transaction() as db:
                    row = db.execute(
                        "SELECT funding,state,job_id,call_id,reserved_units,reserved_tokens "
                        "FROM native_workspace_claims_v1 WHERE operation_id=?",
                        (body["operation_id"],),
                    ).fetchone()
                    self.assertEqual(
                        tuple(row), ("personal", "usage_reported", None, None, None, None)
                    )
                last_body, last_result = body, result
            assert last_body is not None and last_result is not None
            await self.select_saved(client, "secondary", self.connection)
            sponsored_operation = str(uuid4())
            denied = await client.post(
                prefix + "/preview",
                params={"slot": "secondary", "operation_id": sponsored_operation},
            )
            self.assertEqual(denied.status_code, 409)
            self.assertEqual(denied.json(), {"status": "sponsored_test_unavailable"})
            # Previously settled Personal receipt remains bound to its original
            # slot and payer, regardless of current saved provider.
            self.assertEqual(await self.original(client, last_body), last_result)
            malformed = await client.post(
                prefix + "/preview",
                params={"slot": "fixture-secret-slot", "operation_id": "fixture-secret-id"},
            )
            self.assertEqual(malformed.status_code, 404)
        self.assertEqual(len(sends), 2)
        events = [
            json.loads(record.getMessage().removeprefix("model_test "))
            for record in captured.records
        ]
        unsupported = next(
            event for event in events if event["reason"] == "model_test_transport_unavailable"
        )
        self.assertEqual(unsupported["operation_id"], sponsored_operation)
        self.assertEqual(unsupported["funding"], "sponsored")
        self.assertEqual(unsupported["transport"], "api_key")
        self.assertIsNone(events[-1]["operation_id"])
        self.assertIsNone(events[-1]["slot"])
        logs = "\n".join(captured.output)
        for forbidden in (
            "fixture-personal-token",
            "fixture@example.invalid",
            personal_id,
            self.connection,
            "fixture-secret-slot",
            "fixture-secret-id",
            "a" * 64,
            last_body["scope_commitment"],
            last_body["budget_commitment"],
        ):
            self.assertNotIn(forbidden, logs)

    async def test_registered_native_negative_receipts_never_resend(self):
        client, personal_id = await self.prepare_saved_slots()
        await self.select_saved(client, "primary", personal_id)
        prefix = "/api/ai/providers/model-test"
        sends = []
        scenario = "wrong"

        def respond(request):
            sends.append(request)
            if scenario == "wrong":
                return self.native_response("NOT OK")
            if scenario == "partial":
                return self.native_response(partial=True)
            if scenario == "quota":
                return httpx.Response(429, json={"error": {"code": "fixture_quota"}})
            raise httpx.ReadTimeout("fixture", request=request)

        self.native_transport(respond)
        for count, scenario in enumerate(("wrong", "partial", "timeout", "quota"), 1):
            body = await self.preview_native(client, "primary")
            await client.post(prefix + "/execute", json=body)
            result = await self.original(client, body)
            self.assertIn(result["status"], ("unknown", "response_not_verified"))
            self.assertIs(result["physical_receipt_verified"], False)
            await client.post(prefix + "/execute", json=body)
            self.assertEqual(await self.original(client, body), result)
            self.assertEqual(len(sends), count)

    async def test_registered_native_http_200_stream_rejection_is_classified_without_resend(self):
        client, personal_id = await self.prepare_saved_slots()
        await self.select_saved(client, "primary", personal_id)
        prefix = "/api/ai/providers/model-test"
        body = await self.preview_native(client, "primary")
        sends = []

        def respond(request):
            sends.append(request)
            event = {
                "type": "error",
                "sequence_number": 0,
                "error": {
                    "code": "subscription_sharing_unsupported_capability",
                    "message": "private-fixture-provider-message",
                },
            }
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content="data: " + json.dumps(event) + "\n\n",
            )

        self.native_transport(respond)
        with self.assertLogs("sigma.lifecycle.model_test", level="INFO") as captured:
            executed = await client.post(prefix + "/execute", json=body)
            self.assertEqual(executed.status_code, 200, executed.text)
            result = await self.original(client, body)
            self.assertEqual(result["status"], "unknown")
            self.assertFalse(result["physical_receipt_verified"])
            await client.post(prefix + "/execute", json=body)
            self.assertEqual(await self.original(client, body), result)
        self.assertEqual(len(sends), 1)
        events = [
            json.loads(record.getMessage().removeprefix("model_test "))
            for record in captured.records
        ]
        rejection = next(event for event in events if event["reason"] == "native_execution_failed")
        self.assertEqual(rejection["provider_http_status"], 200)
        self.assertEqual(rejection["physical_send"], "confirmed")
        self.assertEqual(rejection["exception_class"], "ChatGPTProviderRejection")
        self.assertEqual(
            rejection["provider_error_code"], "subscription_sharing_unsupported_capability"
        )
        self.assertEqual(rejection["provider_error_state"], "forbidden")
        self.assertEqual(rejection["provider_stream_event"], "error")
        self.assertNotIn("private-fixture-provider-message", "\n".join(captured.output))

    async def test_registered_native_usage_limit_is_reported_without_resend(self):
        client, personal_id = await self.prepare_saved_slots()
        await self.select_saved(client, "primary", personal_id)
        prefix = "/api/ai/providers/model-test"
        body = await self.preview_native(client, "primary")
        sends = []

        def respond(request):
            sends.append(request)
            event = {
                "type": "error",
                "sequence_number": 0,
                "error": {
                    "code": "subscription_sharing_usage_limit_exceeded",
                    "message": "private-fixture-provider-message",
                },
            }
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content="data: " + json.dumps(event) + "\n\n",
            )

        self.native_transport(respond)
        with self.assertLogs("sigma.lifecycle.model_test", level="INFO") as captured:
            executed = await client.post(prefix + "/execute", json=body)
            self.assertEqual(executed.status_code, 200, executed.text)
            result = await self.original(client, body)
            self.assertEqual(executed.json(), result)
            self.assertEqual(result["status"], "unknown")
            self.assertEqual(
                result["provider_error_code"], "subscription_sharing_usage_limit_exceeded"
            )
            self.assertIsNone(result["http_status"])
            self.assertFalse(result["physical_receipt_verified"])
            await client.post(prefix + "/execute", json=body)
            self.assertEqual(await self.original(client, body), result)
        self.assertEqual(len(sends), 1)
        events = [
            json.loads(record.getMessage().removeprefix("model_test "))
            for record in captured.records
        ]
        rejection = next(event for event in events if event["reason"] == "native_execution_failed")
        self.assertEqual(rejection["provider_http_status"], 200)
        self.assertEqual(rejection["physical_send"], "confirmed")
        self.assertEqual(rejection["exception_class"], "ChatGPTProviderRejection")
        self.assertEqual(
            rejection["provider_error_code"], "subscription_sharing_usage_limit_exceeded"
        )
        self.assertEqual(rejection["provider_error_state"], "limited")
        self.assertEqual(rejection["provider_stream_event"], "error")
        self.assertNotIn("private-fixture-provider-message", "\n".join(captured.output))
        self.assertNotIn("private-fixture-provider-message", json.dumps(result))
        with cloud_research._transaction() as db:
            db.execute(
                "UPDATE native_workspace_claims_v1 SET diagnostic_error_sha=? WHERE operation_id=?",
                ("0" * 64, body["operation_id"]),
            )
        tampered = await client.get(f"{prefix}/status/{body['operation_id']}")
        self.assertEqual(tampered.status_code, 404)
        self.assertEqual(len(sends), 1)

    async def test_registered_native_stale_consent_settles_original_without_send(self):
        client, personal_id = await self.prepare_saved_slots()
        await self.select_saved(client, "primary", personal_id)
        prefix = "/api/ai/providers/model-test"
        body = await self.preview_native(client, "primary")
        operation_id = body["operation_id"]
        assert isinstance(operation_id, str)
        sends = []

        def respond(request):
            sends.append(request)
            return self.native_response()

        self.native_transport(respond)
        await self.select_saved(client, "primary", self.connection)
        rejected = await client.post(prefix + "/execute", json=body)
        self.assertEqual(rejected.status_code, 409, rejected.text)
        original = await self.original(client, body)
        self.assertEqual(original["status"], "not_dispatched")
        self.assertIs(original["physical_receipt_verified"], False)
        self.assertIsNone(original["http_status"])
        self.assertEqual(sends, [])
        workspace = cloud_workspaces.current()
        assert workspace is not None
        with cloud_research._transaction() as db:
            marker = db.execute(
                "SELECT * FROM native_workspace_claims_v1 WHERE operation_id=?", (operation_id,)
            ).fetchone()
            self.assertEqual(marker["owner"], self.owner)
            self.assertEqual(marker["workspace_id"], workspace.workspace_id)
            self.assertTrue(
                all(
                    marker[key] is None
                    for key in (
                        "job_id",
                        "call_id",
                        "reserved_units",
                        "reserved_tokens",
                        "result_text",
                    )
                )
            )
            with self.assertRaises(ProjectError):
                _require_no_native_claim(
                    db,
                    WorkspaceOperation(
                        workspace.workspace_id, "test_model", operation_id, "primary", "0" * 64
                    ),
                )
        # A genuine later preview using the *same* UUID still cannot dispatch.
        await self.select_saved(client, "primary", personal_id)
        fresh = await self.preview_native(client, "primary")
        stale_preview = await client.post(
            prefix + "/preview", params={"slot": "primary", "operation_id": operation_id}
        )
        self.assertEqual(stale_preview.status_code, 200, stale_preview.text)
        reused = {key: stale_preview.json()[key] for key in fresh if key != "consented"}
        reused["consented"] = True
        await client.post(prefix + "/execute", json=reused)
        self.assertEqual(await self.original(client, body), original)
        self.assertEqual(sends, [])
        # A different, explicit operation can proceed on the current PMT.
        executed = await client.post(prefix + "/execute", json=fresh)
        self.assertEqual(executed.status_code, 200, executed.text)
        self.assertEqual((await self.original(client, fresh))["status"], "model_responded")
        self.assertEqual(len(sends), 1)

        other_raw = uuid4().hex
        other_owner, other_email = "other-owner", "other@example.invalid"
        with cloud_auth._db(cloud_auth.config()) as db:
            db.execute(
                "INSERT INTO grants(kind,value,role,active,updated_at) VALUES ('email',?,'member',1,?)",
                (other_email, cloud_auth._now()),
            )
            login_sessions.issue(
                db, other_raw, other_owner, other_email, cloud_auth._now(), persistent=True
            )
        # A signed-in other owner must never see this receipt.
        other_principal = cloud_auth.resolve_session(other_raw)
        assert other_principal is not None
        other_workspace = cloud_workspaces.Workspace(
            "other-workspace", "other-hash", workspace.path, other_email, other_owner
        )
        token = cloud_workspaces.bind_workspace(other_workspace)
        try:
            with (
                patch.object(cloud_auth, "_raw_session", return_value=other_raw),
                patch.object(cloud_auth, "current_principal", return_value=other_principal),
            ):
                denied = await client.get(prefix + "/status/" + operation_id)
                self.assertEqual(denied.status_code, 404, denied.text)
                # Even an unexpected same-ID workspace mapping must not
                # reveal another owner's original receipt.
                alias = cloud_workspaces.Workspace(
                    workspace.workspace_id, "other-hash", workspace.path, other_email, other_owner
                )
                alias_token = cloud_workspaces.bind_workspace(alias)
                try:
                    denied = await client.get(prefix + "/status/" + operation_id)
                    self.assertEqual(denied.status_code, 404, denied.text)
                finally:
                    cloud_workspaces.reset(alias_token)
        finally:
            cloud_workspaces.reset(token)

    async def test_stale_preference_revision_settles_without_selection_change(self):
        client, personal_id = await self.prepare_saved_slots()
        await self.select_saved(client, "secondary", personal_id)
        prefix = "/api/ai/providers/model-test"
        body = await self.preview_native(client, "secondary")
        saved = self.store.selection(self.owner, slot="secondary")
        changed = await client.put(
            f"/api/ai/providers/{personal_id}/preferences",
            json={
                "operation_id": str(uuid4()),
                "expected_revision": body["preference_revision"],
                "model_id": "gpt-6.1-sol",
                "thinking_id": "high",
                "slot": "secondary",
            },
        )
        self.assertEqual(changed.json()["status"], "applied", changed.text)
        self.assertEqual(
            self.store.selection(self.owner, slot="secondary").revision, saved.revision
        )
        self.native_transport(lambda _request: self.fail("Stale preference reached transport"))
        rejected = await client.post(prefix + "/execute", json=body)
        self.assertEqual(rejected.status_code, 409, rejected.text)
        self.assertEqual((await self.original(client, body))["status"], "not_dispatched")

    async def test_stale_rejection_cannot_replace_concurrent_original_claim(self):
        client, personal_id = await self.prepare_saved_slots()
        await self.select_saved(client, "primary", personal_id)
        prefix = "/api/ai/providers/model-test"
        body = await self.preview_native(client, "primary")
        entered, release = asyncio.Event(), asyncio.Event()
        sends = []

        async def respond(request):
            sends.append(request)
            entered.set()
            await release.wait()
            return self.native_response()

        self.native_transport(respond)
        winner = asyncio.create_task(client.post(prefix + "/execute", json=body))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            # Real saved mutation while the original's physical mock is held.
            await self.select_saved(client, "primary", self.connection)
            rejected = await client.post(prefix + "/execute", json=body)
            self.assertEqual(rejected.status_code, 409, rejected.text)
            original = await self.original(client, body)
            self.assertEqual(original["status"], "unknown")
            self.assertIs(original["physical_receipt_verified"], False)
        finally:
            release.set()
            accepted = await winner
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertEqual((await self.original(client, body))["status"], "model_responded")
        self.assertEqual(len(sends), 1)

    async def test_stale_rejection_does_not_overwrite_registered_collision(self):
        client, personal_id = await self.prepare_saved_slots()
        await self.select_saved(client, "primary", personal_id)
        prefix = "/api/ai/providers/model-test"
        body = await self.preview_native(client, "primary")
        workspace = cloud_workspaces.current()
        assert workspace is not None
        # An existing registered reservation is opaque to the native writer:
        # any matching durable UUID must block creation of a tombstone.
        with cloud_research._transaction() as db:
            registered_schema(db)
            native_schema(db)
            db.execute(
                "INSERT INTO admitted_workspace_operations_v1("
                "workspace_id,operation_id,owner,job_id,attempt_id,marker,call_limit,"
                "token_limit,cost_scope,cost_limit_units) VALUES(?,?,?,?,?,?,1,1,'metered',1)",
                (
                    workspace.workspace_id,
                    body["operation_id"],
                    self.owner,
                    str(uuid4()),
                    str(uuid4()),
                    "{}",
                ),
            )
        self.native_transport(lambda _request: self.fail("Stale consent reached transport"))
        await self.select_saved(client, "primary", self.connection)
        rejected = await client.post(prefix + "/execute", json=body)
        self.assertEqual(rejected.status_code, 409, rejected.text)
        with cloud_research._transaction() as db:
            self.assertIsNone(
                db.execute(
                    "SELECT 1 FROM native_workspace_claims_v1 WHERE operation_id=?",
                    (body["operation_id"],),
                ).fetchone()
            )
            self.assertEqual(
                db.execute(
                    "SELECT marker FROM admitted_workspace_operations_v1 WHERE operation_id=?",
                    (body["operation_id"],),
                ).fetchone()[0],
                "{}",
            )
