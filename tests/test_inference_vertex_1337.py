"""Actual Vertex SDK serialization and provider-neutral history replay."""

import asyncio
import json
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock

import httpx2
from pydantic import BaseModel, ValidationError

from sigma.inference_adapter import CredentialLease, InferenceBinding, Limits
from sigma.inference_vertex import (
    NativeContinuation,
    SemanticTurn,
    VertexCapability,
    dispatch_vertex,
    semantic_messages,
)
from sigma.projects import ProjectError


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


    async def _stream(self, frames, *, finish=None, limits=LIMITS):
        authority = AsyncMock()
        authority.resolve.return_value = CredentialLease(BINDING, {"access_token": "synthetic"})
        if finish is not None:
            authority.finish.side_effect = finish
        deltas = []
        sends = []

        async def handle(request):
            sends.append(request)
            self.assertTrue(request.url.path.endswith(":streamGenerateContent"))
            self.assertEqual(request.url.params.get("alt"), "sse")
            wire, lease, _claim = authority.before_dispatch.await_args.args
            self.assertEqual(wire.body, request.content)
            self.assertEqual(lease.binding, BINDING)
            return httpx2.Response(
                200, headers={"content-type": "text/event-stream"}, content=frames
            )

        try:
            result = await dispatch_vertex(
                BINDING,
                capability=CAPABILITY,
                messages=semantic_messages(HISTORY),
                schema=Answer,
                limits=limits,
                authority=authority,
                stream=True,
                on_text_delta=deltas.append,
                transport=httpx2.MockTransport(handle),
            )
        finally:
            self.assertEqual(len(sends), 1)
            authority.finish.assert_awaited_once()
            self.last_receipt = authority.finish.await_args.args[1]
            self.assertEqual(
                authority.finish.await_args.args[2], authority.before_dispatch.await_args.args[2]
            )
        return result, deltas

    @staticmethod
    def _frames(*, reason="STOP", final_text='ok"}', delimiter=True, usage=True):
        first = {
            "responseId": "stream-receipt",
            "modelVersion": BINDING.model,
            "candidates": [
                {
                    "index": 0,
                    "content": {
                        "role": "model",
                        "parts": [{"text": '{"result":"'}],
                    },
                }
            ],
        }
        last = {
            "responseId": "stream-receipt",
            "modelVersion": BINDING.model,
            "candidates": [
                {
                    "index": 0,
                    "content": {"role": "model", "parts": [{"text": final_text}]},
                    **({"finishReason": reason} if reason else {}),
                }
            ],
        }
        if usage:
            last["usageMetadata"] = {
                "promptTokenCount": 100,
                "candidatesTokenCount": 30,
                "thoughtsTokenCount": 10,
                "cachedContentTokenCount": 0,
                "totalTokenCount": 140,
            }
        return (
            "data: " + json.dumps(first) + "\n\n"
            + "data: " + json.dumps(last) + ("\n\n" if delimiter else "")
        ).encode()

    async def test_actual_stream_usage_and_progress(self):
        result, deltas = await self._stream(self._frames())
        self.assertEqual(result.result, "ok")
        self.assertEqual("".join(deltas), '{"result":"ok"}')
        self.assertEqual(self.last_receipt.state, "terminal")
        self.assertEqual(self.last_receipt.usage.input_tokens, 100)
        self.assertEqual(self.last_receipt.usage.output_tokens, 40)
        self.assertEqual(self.last_receipt.usage.cached_input_tokens, 0)
        self.assertEqual(self.last_receipt.usage.reasoning_output_tokens, 10)

    async def test_stream_missing_terminal(self):
        with self.assertRaises(ProjectError):
            await self._stream(self._frames(reason=None))
        self.assertEqual(self.last_receipt.state, "unknown")
        self.assertEqual(self.last_receipt.usage.output_tokens, 40)

    async def test_stream_incomplete_frame(self):
        with self.assertRaises(ProjectError):
            await self._stream(self._frames(delimiter=False))
        self.assertEqual(self.last_receipt.state, "unknown")

    async def test_stream_non_stop_terminal(self):
        with self.assertRaises(ProjectError):
            await self._stream(self._frames(reason="MAX_TOKENS"))
        self.assertEqual(self.last_receipt.state, "terminal")
        self.assertEqual(self.last_receipt.usage.output_tokens, 40)

    async def test_stream_schema_rejection_after_settlement(self):
        with self.assertRaises(ValidationError):
            await self._stream(self._frames(final_text='bad"'))
        self.assertEqual(self.last_receipt.state, "terminal")
        self.assertEqual(self.last_receipt.usage.output_tokens, 40)

    async def test_stream_missing_usage_not_zero(self):
        result, _ = await self._stream(self._frames(usage=False))
        self.assertEqual(result.result, "ok")
        self.assertIsNone(self.last_receipt.usage.input_tokens)
        self.assertIsNone(self.last_receipt.usage.output_tokens)

    async def test_vertex_single_deadline(self):
        authority = AsyncMock()
        limits = replace(LIMITS, timeout_seconds=0.3)
        sent = asyncio.Event()

        async def resolve(binding):
            await asyncio.sleep(0.15)
            return CredentialLease(binding, {"access_token": "synthetic"})

        async def handle(_request):
            sent.set()
            await asyncio.sleep(0.25)
            return httpx2.Response(200, json={})

        authority.resolve.side_effect = resolve
        with self.assertRaises(TimeoutError):
            await dispatch_vertex(
                BINDING,
                capability=CAPABILITY,
                messages=semantic_messages(HISTORY),
                schema=Answer,
                limits=limits,
                authority=authority,
                transport=httpx2.MockTransport(handle),
            )
        self.assertTrue(sent.is_set())
        authority.finish.assert_awaited_once()
        self.assertEqual(authority.finish.await_args.args[1].state, "unknown")


if __name__ == "__main__":
    unittest.main()
