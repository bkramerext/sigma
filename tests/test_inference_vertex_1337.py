"""Actual Vertex SDK serialization and provider-neutral history replay."""

import json
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock

import httpx2
from pydantic import BaseModel

from sigma.inference_adapter import CredentialLease, InferenceBinding, Limits
from sigma.inference_vertex import (
    NativeContinuation,
    SemanticTurn,
    VertexCapability,
    dispatch_vertex,
    semantic_messages,
)


class Answer(BaseModel):
    result: str


BINDING = InferenceBinding(
    owner="owner",
    project="project",
    operation_id="session",
    attempt_id="vertex-attempt",
    connection_id="vertex-connection",
    family="vertex",
    kind="gemini",
    funding="google_project",
    inference_principal="google-account",
    billing_project="synthetic-project",
    location="global",
    authorization_generation="generation",
    model="gemini-3.5-flash",
    effort="high",
)
CAPABILITY = VertexCapability(
    BINDING.connection_id, BINDING.model, "global", "high", "HIGH", (BINDING.model,), True
)
LIMITS = Limits(10, 20000, 20000, 1000)
HISTORY = [
    SemanticTurn("user", "Original evidence"),
    SemanticTurn("model", "Accepted context"),
    SemanticTurn("user", "Continue investigation"),
]


class VertexTests(unittest.IsolatedAsyncioTestCase):
    async def test_wire_and_switch(self):
        authority = AsyncMock()
        authority.resolve.return_value = CredentialLease(BINDING, {"access_token": "synthetic"})
        old = replace(
            BINDING,
            family="openai",
            kind="chatgpt",
            funding="personal",
            connection_id="old-disconnected",
            inference_principal="old-account",
            billing_project=None,
            location=None,
            model="gpt-6.1-sol",
            attempt_id="old-attempt",
        )
        native = NativeContinuation(old.native_scope(), tuple(semantic_messages(HISTORY)))
        self.assertIsNone(native.for_attempt(BINDING))
        self.assertIsNotNone(native.for_attempt(replace(old, attempt_id="new-attempt")))

        async def handle(request):
            authority.before_dispatch.assert_awaited_once()
            wire, lease, claim_id = authority.before_dispatch.await_args.args
            self.assertTrue(claim_id)
            self.assertEqual(wire.body, request.content)
            self.assertEqual(lease.binding, BINDING)
            self.assertEqual(request.headers["authorization"], "Bearer synthetic")
            body = json.loads(request.content)
            self.assertEqual(body["generationConfig"]["thinkingConfig"]["thinkingLevel"], "HIGH")
            self.assertIn("Accepted context", request.content.decode())
            self.assertNotIn("old-disconnected", request.content.decode())
            return httpx2.Response(
                200,
                json={
                    "responseId": "synthetic-receipt",
                    "modelVersion": BINDING.model,
                    "candidates": [
                        {
                            "content": {"role": "model", "parts": [{"text": '{"result":"ok"}'}]},
                            "finishReason": "STOP",
                        }
                    ],
                    "usageMetadata": {
                        "promptTokenCount": 100,
                        "candidatesTokenCount": 30,
                        "thoughtsTokenCount": 10,
                        "cachedContentTokenCount": 20,
                        "totalTokenCount": 140,
                    },
                },
            )

        result = await dispatch_vertex(
            BINDING,
            capability=CAPABILITY,
            messages=semantic_messages(HISTORY),
            schema=Answer,
            limits=LIMITS,
            authority=authority,
            transport=httpx2.MockTransport(handle),
        )
        self.assertEqual(result.result, "ok")
        authority.finish.assert_awaited_once()
        binding, receipt, claim_id = authority.finish.await_args.args
        self.assertEqual(claim_id, authority.before_dispatch.await_args.args[2])
        self.assertEqual(binding, BINDING)
        self.assertEqual(receipt.state, "terminal")
        self.assertEqual(receipt.usage.output_tokens, 40)


if __name__ == "__main__":
    unittest.main()
