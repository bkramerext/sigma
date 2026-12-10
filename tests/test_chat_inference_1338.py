"""Network-isolated admitted chat integration through the actual respond entry."""

import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from sigma import chat
from sigma.inference_adapter import (
    CredentialLease,
    InferenceBinding,
    Limits,
    dispatch_openai,
)
from sigma.projects import ProjectError


class AdmittedChatTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_chat_uses_bound_route_not_legacy_credentials(self):
        binding = InferenceBinding(
            "owner",
            "project",
            "conversation",
            "attempt",
            "connection",
            "openai",
            "api_key",
            "api_key",
            "principal",
            None,
            None,
            "generation",
            "gpt-6.1-sol",
            "low",
        )
        authority = AsyncMock()
        authority.resolve.return_value = CredentialLease(
            binding, {"mode": "api_key", "status": "connected", "token": "fixture-only-token"}
        )
        route = chat.AdmittedChatRoute(binding, authority, Limits(5, 100000, 10000, 200))

        async def handler(request):
            payload = json.loads(request.content)
            self.assertEqual(payload["max_output_tokens"], 200)
            transcript = payload["input"][0]["content"]
            self.assertIn("Human:\nQuestion", transcript)
            self.assertIn("AI #2:\nPrior response", transcript)
            self.assertNotIn("Private assessment", transcript)
            self.assertNotIn("fixture-only-token", request.content.decode())
            return httpx.Response(
                200,
                json={
                    "status": "completed",
                    "model": binding.model,
                    "output": [
                        {"type": "message", "content": [{"type": "output_text", "text": "Reply"}]}
                    ],
                    "usage": {"input_tokens": 100, "output_tokens": 5},
                },
            )

        async def adapter(prepared, **kwargs):
            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handler))

        with (
            patch.object(chat, "dispatch_openai", side_effect=adapter),
            patch.object(chat, "auth_context", side_effect=AssertionError("Legacy auth")),
            patch.object(chat, "models", side_effect=AssertionError("Legacy discovery")),
            patch.object(
                chat.cloud_research,
                "start_provider_attempt",
                side_effect=AssertionError("Legacy billing"),
            ),
        ):
            result = await chat.respond(
                speaker="ai_1",
                messages=[
                    {"speaker": "human", "text": "Question"},
                    {"speaker": "ai_2", "text": "Prior response"},
                    {"speaker": "supervisor", "text": "Private assessment"},
                ],
                conversation_id="conversation",
                model=binding.model,
                reasoning_effort=binding.effort,
                admitted_route=route,
            )
        self.assertEqual(result, "Reply")
        authority.before_dispatch.assert_awaited_once()
        authority.finish.assert_awaited_once()
        self.assertEqual(authority.finish.await_args.args[1].state, "terminal")

        with self.assertRaisesRegex(ProjectError, "execution identity"):
            await chat.respond(
                speaker="ai_1",
                messages=[{"speaker": "human", "text": "Question"}],
                conversation_id="different",
                model=binding.model,
                reasoning_effort=binding.effort,
                admitted_route=route,
            )
        authority.before_dispatch.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
