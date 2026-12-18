"""Signed-in saved-PMT model-test route regression, isolated upstream fixtures."""

import hashlib
import json
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
import test_provider_sponsored_route_1340 as sponsored_fixture
from fastapi import FastAPI

from sigma import (
    ai_store,
    chatgpt_auth,
    cloud_auth,
    cloud_personal,
    cloud_research,
    cloud_workspaces,
    openai_connection,
)
from sigma.inference_adapter import dispatch_openai
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_model_test import _explicit_selection
from sigma.provider_openai_authority import context_scope
from sigma.provider_registration import ProviderRegistration
from sigma.provider_settings import PMTSlot, ProviderSettings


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

    async def preview_native(self, client, slot):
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
            ("chatgpt", "personal", "native_subscription_allowance"),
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
                "operation_id", "slot", "model", "effort", "mode", "transport", "funding",
                "budget_kind", "region", "selection_revision", "preference_revision",
                "budget_commitment", "scope_commitment", "one_shot",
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
        response = await client.get(
            "/api/ai/providers/model-test/status/" + body["operation_id"]
        )
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["operation_id"], body["operation_id"])
        self.assertEqual(result["slot"], body["slot"])
        self.assertEqual(result["funding"], "personal")
        self.assertEqual(result["budget_kind"], "native_subscription_allowance")
        return result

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
            self.assertEqual(len(wire["input"]), 1)
            return self.native_response()

        self.native_transport(respond)
        with self.assertLogs("sigma.lifecycle.model_test", level="INFO") as captured:
            for count, slot in enumerate(("primary", "secondary"), 1):
                body = await self.preview_native(client, slot)
                invalid = await client.post(
                    prefix + "/execute", json=body | {"scope_commitment": "a" * 64}
                )
                self.assertEqual(invalid.status_code, 409, invalid.text)
                self.assertEqual(len(sends), count - 1)
                missing = await client.get(prefix + "/status/" + body["operation_id"])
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
            await self.select_saved(client, "secondary", self.connection)
            sponsored_operation = str(uuid4())
            denied = await client.post(
                prefix + "/preview",
                params={"slot": "secondary", "operation_id": sponsored_operation},
            )
            self.assertEqual(denied.status_code, 404)
            # Previously settled Personal receipt remains bound to its original
            # slot and payer, regardless of current saved provider.
            self.assertEqual(await self.original(client, body), result)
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
            body["scope_commitment"],
            body["budget_commitment"],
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

    async def test_registered_native_stale_consent_has_no_claim(self):
        client, personal_id = await self.prepare_saved_slots()
        await self.select_saved(client, "primary", personal_id)
        prefix = "/api/ai/providers/model-test"
        body = await self.preview_native(client, "primary")

        def forbid(_request):
            raise AssertionError("Stale consent reached physical transport")

        self.native_transport(forbid)
        await self.select_saved(client, "primary", self.connection)
        rejected = await client.post(prefix + "/execute", json=body)
        self.assertEqual(rejected.status_code, 409, rejected.text)
        original = await client.get(prefix + "/status/" + body["operation_id"])
        self.assertEqual(original.status_code, 404)
