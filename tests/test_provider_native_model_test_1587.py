"""Offline physical native Personal diagnostic, using M's signed-in HTTP fixture.

Integrate with tests/test_provider_model_test_http_1587.py before discovery.
No live network or operator credentials.
"""

import json
import unittest
from uuid import uuid4

import httpx
import test_provider_model_test_http_1587 as saved_fixture

from sigma import cloud_research
from sigma.projects import ProjectError
from sigma.provider_native_model_test import (
    execute_native_personal_offline,
    native_personal_preview,
    original_native_personal_status,
)


class NativePersonalTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = saved_fixture.SavedModelTestHTTP.asyncSetUp
    prepare_saved_slots = saved_fixture.SavedModelTestHTTP.prepare_saved_slots
    select_saved = saved_fixture.SavedModelTestHTTP.select_saved

    @staticmethod
    def response(text="OK"):
        raw = {
            "id": "resp_fixture",
            "status": "completed",
            "model": "gpt-6.1-sol",
            "output": [{
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": text, "annotations": []}],
            }],
            "usage": {
                "input_tokens": 20,
                "output_tokens": 600,
                "input_tokens_details": {"cached_tokens": 0},
                "output_tokens_details": {"reasoning_tokens": 598},
            },
        }
        events = [
            {"type": "response.created", "response": {"id": raw["id"]}},
            {"type": "response.completed", "response": raw},
        ]
        return httpx.Response(
            200, headers={"Content-Type": "text/event-stream"},
            content="".join("data: " + json.dumps(event) + "\n\n" for event in events),
        )

    async def preview(self, slot):
        return await native_personal_preview(
            self.registration, self.browser, slot, str(uuid4())
        )

    async def execute(self, preview, transport, **changes):
        arguments = {
            "consented": True,
            "scope_commitment": preview["scope_commitment"],
            "budget_commitment": preview["budget_commitment"],
            "transport": transport,
            **changes,
        }
        return await execute_native_personal_offline(
            self.registration, self.browser, preview["slot"], preview["operation_id"],
            **arguments,
        )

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
            self.assertEqual(len(raw["input"]), 1)
            return self.response()

        transport = httpx.MockTransport(respond)
        for slot in ("primary", "secondary"):
            preview = await self.preview(slot)
            self.assertFalse(preview["execution_available"])
            self.assertEqual(preview["status"], "approval_required")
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
                self.assertEqual(tuple(row)[:6], ("personal", "usage_reported", None, None, None, None))
                self.assertEqual(json.loads(row["usage_json"]), ["usage_reported", 20, 600, None, 0])
                self.assertIsNone(db.execute(
                    "SELECT 1 FROM jobs WHERE idempotency_key=?",
                    ("native:" + preview["operation_id"],),
                ).fetchone())
        self.assertEqual(len(sends), 2)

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

    async def test_sponsored_not_eligible_and_real_transport_denied(self):
        client, personal_id = await self.prepare_saved_slots()
        await self.select_saved(client, "primary", personal_id)
        await self.select_saved(client, "secondary", self.connection)
        with self.assertRaises(ProjectError):
            await self.preview("secondary")
        preview = await self.preview("primary")
        with self.assertRaises(ProjectError):
            await self.execute(preview, None)
