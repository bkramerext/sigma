"""Offline physical native Personal diagnostic, using M's signed-in HTTP fixture.

Integrate with tests/test_provider_model_test_http_1587.py before discovery.
No live network or operator credentials.
"""

import asyncio
import json
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
import test_provider_model_test_http_1587 as saved_fixture
from pydantic import ValidationError

from sigma import ai_store, cloud_auth, cloud_research
from sigma.projects import ProjectError
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_model_test import NativeModelTestExecuteBody
from sigma.provider_native_model_test import (
    execute_native_personal_offline,
    native_personal_preview,
    original_native_personal_status,
)
from sigma.provider_registration import ProviderRegistration
from sigma.provider_settings import ProviderSettings


class NativePersonalTests(unittest.IsolatedAsyncioTestCase):
    owner: str
    email: str
    raw: str
    connection: str
    browser: BrowserAuthority
    registration: ProviderRegistration
    store: ProviderSettings

    asyncSetUp = saved_fixture.SavedModelTestHTTP.asyncSetUp
    prepare_saved_slots = saved_fixture.SavedModelTestHTTP.prepare_saved_slots
    select_saved = saved_fixture.SavedModelTestHTTP.select_saved

    @staticmethod
    def response(text="OK"):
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
        events = [
            {"type": "response.created", "sequence_number": 0, "response": {"id": raw["id"]}},
            {"type": "response.completed", "sequence_number": 1, "response": raw},
        ]
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content="".join("data: " + json.dumps(event) + "\n\n" for event in events),
        )

    async def preview(self, slot):
        return await native_personal_preview(self.registration, self.browser, slot, str(uuid4()))

    async def execute(self, preview, transport, **changes):
        arguments = {
            "consented": True,
            "scope_commitment": preview["scope_commitment"],
            "budget_commitment": preview["budget_commitment"],
            "transport": transport,
            **changes,
        }
        return await execute_native_personal_offline(
            self.registration,
            self.browser,
            preview["slot"],
            preview["operation_id"],
            **arguments,
        )

    async def test_native_consent_strict_discriminants_and_unbounded_policy(self):
        client, personal_id = await self.prepare_saved_slots()
        await self.select_saved(client, "primary", personal_id)
        preview = await self.preview("primary")
        body = {
            name: preview[name]
            for name in NativeModelTestExecuteBody.model_fields
            if name != "consented"
        }
        body["consented"] = True
        self.assertEqual(NativeModelTestExecuteBody.model_validate(body).model_dump(), body)
        for change in (
            {"consented": 1},
            {"one_shot": 0},
            {"region": "global"},
            {"funding": "sponsored"},
            {"transport": "api_key"},
            {"mode": "pro"},
            {"output_token_bound": 512},
        ):
            with self.assertRaises(ValidationError):
                NativeModelTestExecuteBody.model_validate({**body, **change})

    async def test_both_saved_slots_single_claim_no_metered_rows(self):
        client, personal_id = await self.prepare_saved_slots()
        await self.select_saved(client, "primary", personal_id)
        await self.select_saved(client, "secondary", personal_id)
        sends = []

        def respond(request):
            sends.append(request)
            self.assertEqual(request.headers["Authorization"], "Bearer fixture-personal-token")
            self.assertEqual(str(request.url), "https://api.openai.com/v1/responses")
            raw = json.loads(request.content)
            self.assertEqual(raw["model"], "gpt-6.1-sol")
            self.assertEqual(raw["reasoning"], {"effort": "medium"})
            self.assertTrue(raw["stream"])
            self.assertFalse(raw["store"])
            self.assertNotIn("max_output_tokens", raw)
            self.assertEqual(raw["instructions"], "Reply with exactly OK.")
            self.assertEqual(len(raw["input"]), 1)
            return self.response()

        transport = httpx.MockTransport(respond)
        for slot in ("primary", "secondary"):
            preview = await self.preview(slot)
            self.assertTrue(preview["execution_available"])
            self.assertEqual(preview["status"], "ready")
            self.assertIsNone(preview["maximum_reviewed_liability_usd"])
            self.assertIsNone(preview["output_token_bound"])
            with self.assertRaises(ProjectError):
                await self.execute(preview, transport, consented=False)
            with self.assertRaises(ProjectError):
                await self.execute(preview, transport, scope_commitment="invalid")
            result = await self.execute(preview, transport)
            self.assertEqual(result["status"], "model_responded")
            self.assertTrue(result["physical_receipt_verified"])
            self.assertEqual(result["slot"], slot)
            with self.assertRaises((ProjectError, cloud_research.CloudResearchUnavailable)):
                await self.execute(preview, transport)
            self.assertEqual(
                result, original_native_personal_status(self.browser, preview["operation_id"])
            )
            with cloud_research._transaction() as db:
                row = db.execute(
                    "SELECT funding,state,job_id,call_id,reserved_units,reserved_tokens,usage_json "
                    "FROM native_workspace_claims_v1 WHERE operation_id=?",
                    (preview["operation_id"],),
                ).fetchone()
                self.assertEqual(
                    tuple(row)[:6], ("personal", "usage_reported", None, None, None, None)
                )
                self.assertEqual(
                    json.loads(row["usage_json"]), ["usage_reported", 20, 600, None, 0]
                )
                self.assertIsNone(
                    db.execute(
                        "SELECT 1 FROM jobs WHERE idempotency_key=?",
                        ("native:" + preview["operation_id"],),
                    ).fetchone()
                )
        self.assertEqual(len(sends), 2)

    async def test_original_v1_receipt_remains_readable_after_request_format_upgrade(self):
        client, personal_id = await self.prepare_saved_slots()
        await self.select_saved(client, "primary", personal_id)

        def respond(request):
            self.assertNotIn("instructions", json.loads(request.content))
            return self.response()

        # Create an authentic v1 result with the old wire, then read it under v2.
        with patch("sigma.provider_native_model_test._POLICY", "personal_native_one_call_v1"):
            preview = await self.preview("primary")
            original = await self.execute(preview, httpx.MockTransport(respond))
        self.assertEqual(original["status"], "model_responded")
        self.assertEqual(
            original_native_personal_status(self.browser, preview["operation_id"]), original
        )
        # Simulate the original schema, before diagnostic rejection metadata existed.
        with cloud_research._transaction() as db:
            db.execute("ALTER TABLE native_workspace_claims_v1 DROP COLUMN diagnostic_error_code")
            db.execute("ALTER TABLE native_workspace_claims_v1 DROP COLUMN diagnostic_error_sha")
        self.assertEqual(
            original_native_personal_status(self.browser, preview["operation_id"]), original
        )

    async def test_wrong_output_settles_but_is_not_success(self):
        client, personal_id = await self.prepare_saved_slots()
        await self.select_saved(client, "primary", personal_id)
        preview = await self.preview("primary")
        with self.assertRaises(ProjectError):
            await self.execute(preview, httpx.MockTransport(lambda _: self.response("NOT OK")))
        result = original_native_personal_status(self.browser, preview["operation_id"])
        self.assertEqual(result["status"], "response_not_verified")
        self.assertFalse(result["physical_receipt_verified"])

    async def test_unknown_response_no_retry(self):
        client, personal_id = await self.prepare_saved_slots()
        await self.select_saved(client, "primary", personal_id)
        preview = await self.preview("primary")
        sends = []

        def timeout(request):
            sends.append(request)
            raise httpx.ReadTimeout("fixture", request=request)

        transport = httpx.MockTransport(timeout)
        with self.assertRaises(httpx.ReadTimeout):
            await self.execute(preview, transport)
        result = original_native_personal_status(self.browser, preview["operation_id"])
        self.assertEqual(result["status"], "unknown")
        self.assertFalse(result["physical_receipt_verified"])
        with self.assertRaises((ProjectError, cloud_research.CloudResearchUnavailable)):
            await self.execute(preview, transport)
        self.assertEqual(len(sends), 1)

    async def test_sponsored_not_eligible_and_offline_harness_requires_mock(self):
        client, personal_id = await self.prepare_saved_slots()
        await self.select_saved(client, "primary", personal_id)
        await self.select_saved(client, "secondary", self.connection)
        with self.assertRaises(ProjectError):
            await self.preview("secondary")
        preview = await self.preview("primary")
        with self.assertRaises(ProjectError):
            await self.execute(preview, None)

    async def _assert_unclaimed(self, preview):
        with self.assertRaises(ProjectError):
            original_native_personal_status(self.browser, preview["operation_id"])
        with cloud_research._transaction() as db:
            table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='native_workspace_claims_v1'"
            ).fetchone()
            if table:
                self.assertIsNone(
                    db.execute(
                        "SELECT 1 FROM native_workspace_claims_v1 WHERE operation_id=?",
                        (preview["operation_id"],),
                    ).fetchone()
                )

    @staticmethod
    def _forbidden_transport(_request):
        raise AssertionError("Stale diagnostic must never reach physical transport.")

    async def test_stale_saved_thinking_before_claim(self):
        client, personal_id = await self.prepare_saved_slots()
        await self.select_saved(client, "primary", personal_id)
        preview = await self.preview("primary")
        catalog = await client.get(
            f"/api/ai/providers/{personal_id}/models", params={"slot": "primary"}
        )
        changed = await client.put(
            f"/api/ai/providers/{personal_id}/preferences",
            json={
                "operation_id": str(uuid4()),
                "expected_revision": catalog.json()["revision"],
                "model_id": "gpt-6.1-sol",
                "thinking_id": "high",
                "slot": "primary",
            },
        )
        self.assertEqual(changed.json()["status"], "applied", changed.text)
        with self.assertRaises(ProjectError):
            await self.execute(preview, httpx.MockTransport(self._forbidden_transport))
        await self._assert_unclaimed(preview)

    async def test_stale_account_before_claim(self):
        client, personal_id = await self.prepare_saved_slots()
        await self.select_saved(client, "primary", personal_id)
        preview = await self.preview("primary")
        async with ai_store.transaction_at(
            ai_store.personal_directory_for_subject(self.owner)
        ) as state:
            # Real account removal, not a forged authorization snapshot.
            state["accounts"].pop(state["active"])
            state.pop("active")
        with self.assertRaises(ProjectError):
            await self.execute(preview, httpx.MockTransport(self._forbidden_transport))
        await self._assert_unclaimed(preview)

    async def test_revoked_role_before_claim(self):
        client, personal_id = await self.prepare_saved_slots()
        await self.select_saved(client, "primary", personal_id)
        preview = await self.preview("primary")
        with cloud_auth._db(cloud_auth.config()) as db:
            db.execute(
                "UPDATE grants SET active=0 WHERE kind='email' AND value=?",
                (self.email,),
            )
        with self.assertRaises(ProjectError):
            await self.execute(preview, httpx.MockTransport(self._forbidden_transport))
        await self._assert_unclaimed(preview)

    async def _denied_response(self, http_status):
        client, personal_id = await self.prepare_saved_slots()
        await self.select_saved(client, "primary", personal_id)
        preview = await self.preview("primary")
        sends = []

        def denied(request):
            sends.append(request)
            return httpx.Response(http_status, json={"error": {"code": "fixture_denied"}})

        with self.assertRaises(ProjectError):
            await self.execute(preview, httpx.MockTransport(denied))
        original = original_native_personal_status(self.browser, preview["operation_id"])
        self.assertFalse(original["physical_receipt_verified"])
        self.assertEqual(original["status"], "unknown")
        self.assertEqual(len(sends), 1)
        # Original status must remain available even if provider rejection
        # invalidated the live credential catalog.
        self.assertEqual(
            original, original_native_personal_status(self.browser, preview["operation_id"])
        )
        with cloud_research._transaction() as db:
            row = db.execute(
                "SELECT funding,state,job_id,call_id,result_text FROM native_workspace_claims_v1 "
                "WHERE operation_id=?",
                (preview["operation_id"],),
            ).fetchone()
            self.assertEqual(tuple(row), ("personal", "unknown", None, None, None))

    async def test_provider_401(self):
        await self._denied_response(401)

    async def test_provider_403(self):
        await self._denied_response(403)

    async def test_provider_429(self):
        await self._denied_response(429)

    async def test_partial_stream_never_proves_generation(self):
        client, personal_id = await self.prepare_saved_slots()
        await self.select_saved(client, "primary", personal_id)
        preview = await self.preview("primary")
        sends = []

        def incomplete(request):
            sends.append(request)
            # Even apparent OK text is insufficient without terminal receipt.
            events = [
                {
                    "type": "response.created",
                    "sequence_number": 0,
                    "response": {"id": "partial_fixture"},
                },
                {"type": "response.output_text.delta", "sequence_number": 1, "delta": "OK"},
            ]
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content="".join("data: " + json.dumps(event) + "\n\n" for event in events),
            )

        transport = httpx.MockTransport(incomplete)
        with self.assertRaises(ProjectError):
            await self.execute(preview, transport)
        original = original_native_personal_status(self.browser, preview["operation_id"])
        self.assertEqual(original["status"], "unknown")
        self.assertFalse(original["physical_receipt_verified"])
        with self.assertRaises((ProjectError, cloud_research.CloudResearchUnavailable)):
            await self.execute(preview, transport)
        self.assertEqual(len(sends), 1)

    async def test_concurrent_original_uuid_has_only_one_winner(self):
        client, personal_id = await self.prepare_saved_slots()
        await self.select_saved(client, "primary", personal_id)
        preview = await self.preview("primary")
        entered, release = asyncio.Event(), asyncio.Event()
        sends = []

        async def respond(request):
            sends.append(request)
            entered.set()
            await release.wait()
            return self.response()

        transport = httpx.MockTransport(respond)
        winner = asyncio.create_task(self.execute(preview, transport))
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            with self.assertRaises((ProjectError, cloud_research.CloudResearchUnavailable)):
                await asyncio.wait_for(self.execute(preview, transport), timeout=5)
            original = original_native_personal_status(self.browser, preview["operation_id"])
            self.assertEqual(original["status"], "unknown")
            self.assertFalse(original["physical_receipt_verified"])
        finally:
            release.set()
            result = await winner
        self.assertEqual(result["status"], "model_responded")
        self.assertTrue(result["physical_receipt_verified"])
        self.assertEqual(len(sends), 1)
        self.assertEqual(
            result, original_native_personal_status(self.browser, preview["operation_id"])
        )
