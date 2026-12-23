"""Actual Vertex SDK serialization and provider-neutral history replay."""

import asyncio
import json
import unittest
from collections.abc import AsyncIterator
from dataclasses import replace
from unittest.mock import AsyncMock, patch

import httpx
import httpx2
from pydantic import BaseModel, ValidationError
from pydantic_ai import ModelRequest
from pydantic_ai.exceptions import ModelConnectionError
from pydantic_ai.messages import SystemPromptPart

from sigma import inference_vertex
from sigma.inference_adapter import (
    CredentialLease,
    IncompleteInference,
    InferenceBinding,
    Limits,
    dispatch_openai,
    prepare_openai,
)
from sigma.inference_vertex import (
    NativeContinuation,
    SemanticTurn,
    VertexCapability,
    _GuardedTransport,
    dispatch_vertex,
    dispatch_vertex_raw,
    semantic_messages,
)
from sigma.projects import ProjectError
from sigma.provider_vertex_json import VertexDomainJSON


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


class ChunkedSSE(httpx2.AsyncByteStream):
    def __init__(self, body: bytes, *, interrupted: bool = False) -> None:
        self.body = body
        self.interrupted = interrupted

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for offset in range(0, len(self.body), 29):
            await asyncio.sleep(0)
            yield self.body[offset : offset + 29]
        if self.interrupted:
            raise httpx2.ReadError("synthetic interrupted stream")

    async def aclose(self) -> None:
        pass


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

    async def test_actual_openai_to_vertex_and_account_replay(self):
        old = replace(
            BINDING,
            family="openai",
            kind="api_key",
            funding="api_key",
            connection_id="old-openai-connection",
            inference_principal="old-openai-account",
            billing_project=None,
            location=None,
            model="gpt-6.1-sol",
            attempt_id="old-attempt",
        )
        old_authority = AsyncMock()
        old_authority.resolve.return_value = CredentialLease(
            old, {"mode": "api_key", "status": "connected", "token": "old-fixture-secret"}
        )
        payload = {
            "model": old.model,
            "reasoning": {"effort": old.effort},
            "store": False,
            "max_output_tokens": LIMITS.output_tokens,
            "input": "Original evidence",
        }
        prepared = prepare_openai(old, payload, LIMITS)
        accepted = "Previously accepted semantic finding."

        async def openai_reply(request):
            self.assertEqual(request.content, prepared.admission.body)
            return httpx.Response(
                200,
                json={
                    "model": old.model,
                    "status": "completed",
                    "output": [
                        {
                            "type": "message",
                            "content": [{"type": "output_text", "text": accepted}],
                        }
                    ],
                    "usage": {"input_tokens": 17, "output_tokens": 9},
                },
            )

        raw = await dispatch_openai(
            prepared,
            limits=LIMITS,
            authority=old_authority,
            transport=httpx.MockTransport(openai_reply),
        )
        public_text = raw["output"][0]["content"][0]["text"]
        self.assertEqual(public_text, accepted)
        old_receipt = old_authority.finish.await_args.args[1]
        self.assertEqual(old_receipt.state, "terminal")
        old_authority.resolve.side_effect = ProjectError("Old account disconnected")
        turns = [
            SemanticTurn("user", payload["input"]),
            SemanticTurn("model", public_text),
            SemanticTurn("user", "Investigate the accepted result."),
        ]
        native = NativeContinuation(old.native_scope(), tuple(semantic_messages(turns)))

        concurrently_entered = set()
        both_entered = asyncio.Event()

        async def replay(binding, capability, token):
            self.assertIsNone(native.for_attempt(binding))
            authority = AsyncMock()
            authority.resolve.return_value = CredentialLease(binding, {"access_token": token})

            async def reply(request):
                self.assertEqual(request.headers["authorization"], "Bearer " + token)
                self.assertIn(str(binding.billing_project), request.url.path)
                self.assertIn(accepted, request.content.decode())
                self.assertNotIn("old-fixture-secret", request.content.decode())
                self.assertNotIn("old-openai-account", request.content.decode())
                self.assertEqual(request.content, authority.before_dispatch.await_args.args[0].body)
                concurrently_entered.add(binding.connection_id)
                if len(concurrently_entered) == 2:
                    both_entered.set()
                await asyncio.wait_for(both_entered.wait(), 2)
                return httpx2.Response(
                    200,
                    json={
                        "responseId": binding.attempt_id,
                        "modelVersion": binding.model,
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [{"text": '{"result":"ok"}'}],
                                },
                                "finishReason": "STOP",
                            }
                        ],
                        "usageMetadata": {
                            "promptTokenCount": 19,
                            "candidatesTokenCount": 5,
                            "thoughtsTokenCount": 0,
                            "totalTokenCount": 24,
                        },
                    },
                )

            result = await dispatch_vertex(
                binding,
                capability=capability,
                messages=semantic_messages(turns),
                schema=Answer,
                limits=LIMITS,
                authority=authority,
                transport=httpx2.MockTransport(reply),
            )
            self.assertEqual(result.result, "ok")
            authority.resolve.assert_awaited_once_with(binding)
            authority.finish.assert_awaited_once()
            self.assertEqual(authority.finish.await_args.args[0], binding)
            self.assertEqual(authority.finish.await_args.args[1].state, "terminal")
            return authority.finish.await_args.args[1]

        second_binding = replace(
            BINDING,
            connection_id="another-connection",
            inference_principal="another-account",
            billing_project="another-billing-project",
            authorization_generation="new-generation",
            attempt_id="another-attempt",
        )
        vertex_native = NativeContinuation(BINDING.native_scope(), tuple(semantic_messages(turns)))
        self.assertIsNone(vertex_native.for_attempt(second_binding))
        self.assertIsNotNone(vertex_native.for_attempt(replace(BINDING, attempt_id="next-attempt")))
        first, second = await asyncio.gather(
            replay(BINDING, CAPABILITY, "first-vertex-fixture-secret"),
            replay(
                second_binding,
                replace(CAPABILITY, connection_id=second_binding.connection_id),
                "second-vertex-fixture-secret",
            ),
        )
        self.assertEqual(
            concurrently_entered, {BINDING.connection_id, second_binding.connection_id}
        )
        self.assertEqual(first.usage.output_tokens, 5)
        self.assertEqual(second.usage.output_tokens, 5)
        self.assertEqual(old_receipt.usage.output_tokens, 9)
        old_authority.resolve.assert_awaited_once_with(old)
        old_authority.finish.assert_awaited_once()

    async def _stream(self, frames, *, interrupted=False, limits=LIMITS):
        authority = AsyncMock()
        authority.resolve.return_value = CredentialLease(BINDING, {"access_token": "synthetic"})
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
                200,
                headers={"content-type": "text/event-stream"},
                stream=ChunkedSSE(frames, interrupted=interrupted),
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
    def _frames(*, reason: str | None = "STOP", final_text='ok"}', delimiter=True, usage=True):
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
            "data: "
            + json.dumps(first)
            + "\n\n"
            + "data: "
            + json.dumps(last)
            + ("\n\n" if delimiter else "")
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

    async def test_provider_compressed_reply_denied_before_read(self):
        import gzip

        authority = AsyncMock()
        authority.resolve.return_value = CredentialLease(BINDING, {"access_token": "synthetic"})
        events = []
        compressed = gzip.compress(b"x" * 100_000)

        class CompressedReply(httpx2.AsyncByteStream):
            async def __aiter__(self):
                events.append("read")
                yield compressed

            async def aclose(self):
                events.append("closed")

        async def handle(request):
            self.assertEqual(request.headers["accept-encoding"], "identity")
            return httpx2.Response(
                200, headers={"content-encoding": "gzip"}, stream=CompressedReply()
            )

        with self.assertRaisesRegex(ProjectError, "Unexpected Vertex response encoding"):
            await dispatch_vertex(
                BINDING,
                capability=CAPABILITY,
                messages=semantic_messages(HISTORY),
                schema=Answer,
                limits=LIMITS,
                authority=authority,
                stream=True,
                transport=httpx2.MockTransport(handle),
            )
        self.assertEqual(events, ["closed"])
        authority.finish.assert_awaited_once()
        self.assertEqual(authority.finish.await_args.args[1].state, "unknown")

    async def test_stream_missing_terminal(self):
        with self.assertRaises(ProjectError):
            await self._stream(self._frames(reason=None))
        self.assertEqual(self.last_receipt.state, "unknown")
        self.assertEqual(self.last_receipt.usage.output_tokens, 40)

    async def test_stream_incomplete_frame(self):
        with self.assertRaises(ProjectError):
            await self._stream(self._frames(delimiter=False))
        self.assertEqual(self.last_receipt.state, "unknown")

    async def test_stream_disconnect_after_terminal_frame(self):
        # A terminal frame followed by a transport error is not a clean EOF.
        with self.assertRaises(ModelConnectionError) as caught:
            await self._stream(self._frames(), interrupted=True)
        self.assertIsInstance(caught.exception.__cause__, httpx2.ReadError)
        self.assertEqual(self.last_receipt.state, "unknown")
        self.assertEqual(self.last_receipt.usage.output_tokens, 40)

    async def test_stream_conflicting_model_is_unknown(self):
        frames = self._frames().replace(
            b'"modelVersion": "gemini-3.5-flash"', b'"modelVersion": "other-model"'
        )
        with self.assertRaises(ProjectError):
            await self._stream(frames)
        self.assertEqual(self.last_receipt.state, "unknown")

    async def test_stream_non_stop_terminal(self):
        with self.assertRaises(IncompleteInference) as caught:
            await self._stream(self._frames(reason="MAX_TOKENS"))
        self.assertEqual(caught.exception.reason, "MAX_TOKENS")
        self.assertEqual(caught.exception.partial_text, '{"result":"ok"}')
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

    async def test_stream_invalid_usage_is_sticky(self):
        frames = self._frames()
        first, last = frames.split(b"\n\n", 1)
        event = json.loads(first[6:])
        event["usageMetadata"] = {"promptTokenCount": -1}
        malformed = b"data: " + json.dumps(event).encode() + b"\n\n" + last
        result, _ = await self._stream(malformed)
        self.assertEqual(result.result, "ok")
        self.assertEqual(self.last_receipt.state, "terminal")
        self.assertTrue(self.last_receipt.usage.invalid)
        self.assertEqual(self.last_receipt.usage.output_tokens, 40)

    def test_wire_receipt_rejects_invalid_candidate_identity_and_finish(self):
        authority = AsyncMock()
        token = "fixture-secret"
        capture = _GuardedTransport(
            BINDING,
            CredentialLease(BINDING, {"access_token": token}),
            authority,
            LIMITS,
            CAPABILITY,
            True,
            token,
            httpx2.MockTransport(lambda _: httpx2.Response(200)),
            "fixture-claim",
            True,
            None,
        )
        capture.status = 200
        capture.eof = True
        first, final = self._frames().split(b"\n\n", 1)
        for field, value in (
            ("index", 1),
            ("index", True),
            ("index", None),
            ("finishReason", ""),
            ("finishReason", None),
            ("finishReason", False),
        ):
            with self.subTest(field=field, value=value):
                event = json.loads(final[6:])
                event["candidates"][0][field] = value
                capture.body = bytearray(
                    first + b"\n\ndata: " + json.dumps(event).encode() + b"\n\n"
                )
                receipt, _, _ = capture.observed()
                self.assertEqual(receipt.state, "unknown")
                self.assertEqual(receipt.usage.output_tokens, 40)
        capture.body = bytearray(self._frames())
        receipt, reason, model = capture.observed()
        self.assertEqual((receipt.state, reason, model), ("terminal", "STOP", BINDING.model))
        error = b'data: {"error":{"code":503,"message":"synthetic"}}\n\n'
        for body in (error + self._frames(), self._frames() + error):
            capture.body = bytearray(body)
            receipt, _, _ = capture.observed()
            self.assertEqual(receipt.state, "unknown")
            self.assertEqual(receipt.usage.output_tokens, 40)

    def test_short_gemini_cache_omission_does_not_erase_stream_evidence(self):
        binding = replace(BINDING, model="gemini-3.7-flash")
        capability = replace(CAPABILITY, model=binding.model, response_models=(binding.model,))
        token = "fixture-secret"
        capture = _GuardedTransport(
            binding,
            CredentialLease(binding, {"access_token": token}),
            AsyncMock(),
            LIMITS,
            capability,
            True,
            token,
            httpx2.MockTransport(lambda _: httpx2.Response(200)),
            "fixture-claim",
            True,
            None,
        )
        capture.status = 200
        capture.eof = True
        first, final = self._frames().split(b"\n\n", 1)
        first_event, final_event = json.loads(first[6:]), json.loads(final[6:])
        first_event["modelVersion"] = final_event["modelVersion"] = binding.model
        del final_event["usageMetadata"]["cachedContentTokenCount"]
        capture.body = bytearray(
            b"data: "
            + json.dumps(first_event).encode()
            + b"\n\ndata: "
            + json.dumps(final_event).encode()
            + b"\n\n"
        )
        receipt, _, _ = capture.observed()
        self.assertEqual(receipt.state, "terminal")
        self.assertIsNone(receipt.usage.cached_input_tokens)
        self.assertFalse(receipt.usage.invalid)
        # A duplicate aggregate must invalidate the terminal proof rather than
        # accepting whichever value the JSON parser happens to retain.
        ambiguous = json.dumps(final_event).replace(
            '"promptTokenCount": 100', '"promptTokenCount": 9999, "promptTokenCount": 100'
        )
        capture.body = bytearray(
            b"data: "
            + json.dumps(first_event).encode()
            + b"\n\ndata: "
            + ambiguous.encode()
            + b"\n\n"
        )
        receipt, _, _ = capture.observed()
        self.assertEqual(receipt.state, "unknown")
        first_event["usageMetadata"] = {
            "promptTokenCount": 100,
            "candidatesTokenCount": 1,
            "thoughtsTokenCount": 1,
            "cachedContentTokenCount": 5,
            "totalTokenCount": 102,
        }
        capture.body = bytearray(
            b"data: "
            + json.dumps(first_event).encode()
            + b"\n\ndata: "
            + json.dumps(final_event).encode()
            + b"\n\n"
        )
        receipt, _, _ = capture.observed()
        self.assertEqual(receipt.state, "terminal")
        self.assertIsNone(receipt.usage.cached_input_tokens)
        self.assertTrue(receipt.usage.invalid)

    async def test_stream_decreasing_usage_is_invalid(self):
        first, last = self._frames().split(b"\n\n", 1)
        event = json.loads(first[6:])
        event["usageMetadata"] = {
            "promptTokenCount": 100,
            "candidatesTokenCount": 50,
            "thoughtsTokenCount": 10,
            "totalTokenCount": 160,
        }
        body = b"data: " + json.dumps(event).encode() + b"\n\n" + last
        result, _ = await self._stream(body)
        self.assertEqual(result.result, "ok")
        self.assertEqual(self.last_receipt.state, "terminal")
        self.assertTrue(self.last_receipt.usage.invalid)

    async def test_stream_missing_intermediate_usage_cannot_hide_decrease(self):
        first, last = self._frames().split(b"\n\n", 1)
        event = json.loads(first[6:])
        event["usageMetadata"] = {
            "promptTokenCount": 100,
            "candidatesTokenCount": 50,
            "thoughtsTokenCount": 10,
            "totalTokenCount": 160,
        }
        intermediate = {"usageMetadata": {"promptTokenCount": 100}}
        body = (
            b"data: "
            + json.dumps(event).encode()
            + b"\n\n"
            + b"data: "
            + json.dumps(intermediate).encode()
            + b"\n\n"
            + last
        )
        result, _ = await self._stream(body)
        self.assertEqual(result.result, "ok")
        self.assertEqual(self.last_receipt.state, "terminal")
        self.assertEqual(self.last_receipt.usage.output_tokens, 40)
        self.assertTrue(self.last_receipt.usage.invalid)

    async def test_plain_text_and_system_instruction(self):
        authority = AsyncMock()
        authority.resolve.return_value = CredentialLease(BINDING, {"access_token": "synthetic"})
        capability = replace(CAPABILITY, supports_text=True)
        instruction = "Return only the public conclusion."

        async def handle(request):
            body = json.loads(request.content)
            config = body["generationConfig"]
            self.assertNotIn("responseSchema", config)
            self.assertNotIn("responseJsonSchema", config)
            self.assertIn(config.get("responseMimeType"), (None, "text/plain"))
            self.assertEqual(body["systemInstruction"]["parts"], [{"text": instruction}])
            self.assertNotIn(instruction, json.dumps(body["contents"]))
            self.assertEqual(authority.before_dispatch.await_args.args[0].body, request.content)
            return httpx2.Response(
                200,
                json={
                    "responseId": "plain-receipt",
                    "modelVersion": BINDING.model,
                    "candidates": [
                        {
                            "content": {"role": "model", "parts": [{"text": "Public conclusion."}]},
                            "finishReason": "STOP",
                        }
                    ],
                },
            )

        for embedded in (False, True):
            with self.subTest(embedded=embedded):
                authority.reset_mock()
                messages = semantic_messages(HISTORY)
                if embedded:
                    messages.insert(0, ModelRequest(parts=[SystemPromptPart(instruction)]))
                result = await dispatch_vertex(
                    BINDING,
                    capability=capability,
                    messages=messages,
                    schema=None,
                    limits=LIMITS,
                    authority=authority,
                    system_instruction=None if embedded else instruction,
                    transport=httpx2.MockTransport(handle),
                )
                self.assertEqual(result, "Public conclusion.")
                authority.finish.assert_awaited_once()
        authority.reset_mock()
        with self.assertRaisesRegex(ProjectError, "Ambiguous"):
            await dispatch_vertex(
                BINDING,
                capability=capability,
                messages=messages,
                schema=None,
                limits=LIMITS,
                authority=authority,
                system_instruction=instruction,
            )
        authority.resolve.assert_not_awaited()

    async def test_plain_text_capability_denied_before_resolution(self):
        authority = AsyncMock()
        with self.assertRaises(ProjectError):
            await dispatch_vertex(
                BINDING,
                capability=CAPABILITY,
                messages=semantic_messages(HISTORY),
                schema=None,
                limits=LIMITS,
                authority=authority,
            )
        authority.resolve.assert_not_awaited()
        authority.before_dispatch.assert_not_awaited()

    async def test_raw_schema_preserves_domain_normalization(self):
        authority = AsyncMock()
        authority.resolve.return_value = CredentialLease(BINDING, {"access_token": "synthetic"})
        observed = []
        schema = Answer.model_json_schema()

        def observe(observation):
            authority.finish.assert_awaited_once()
            observed.append(observation)

        async def handle(request):
            body = json.loads(request.content)
            config = body["generationConfig"]
            self.assertNotIn("responseJsonSchema", config)
            self.assertNotIn("responseSchema", config)
            self.assertEqual(config["responseMimeType"], "application/json")
            self.assertEqual(
                body["systemInstruction"]["parts"],
                [{"text": VertexDomainJSON(schema).instructions(None)}],
            )
            self.assertEqual(request.content, authority.before_dispatch.await_args.args[0].body)
            authority.before_dispatch.assert_awaited_once()
            return httpx2.Response(
                200,
                headers={"x-request-id": "req-vertex"},
                json={
                    "responseId": "raw-receipt",
                    "modelVersion": BINDING.model,
                    "candidates": [
                        {
                            "content": {"role": "model", "parts": [{"text": '{"result":42}'}]},
                            "finishReason": "STOP",
                        }
                    ],
                },
            )

        with patch.object(
            inference_vertex, "model_request", wraps=inference_vertex.model_request
        ) as sdk_request:
            raw = await dispatch_vertex_raw(
                BINDING,
                capability=CAPABILITY,
                messages=semantic_messages(HISTORY),
                json_schema=schema,
                schema_name="Answer",
                limits=LIMITS,
                authority=authority,
                transport=httpx2.MockTransport(handle),
                on_observation=observe,
            )
        call = sdk_request.await_args
        assert call is not None
        parameters = call.kwargs["model_request_parameters"]
        self.assertIsNone(parameters.output_object)
        self.assertNotEqual(parameters.output_mode, "native")
        with self.assertRaises(ValidationError):
            Answer.model_validate_json(raw)
        normalized = Answer.model_validate({"result": str(json.loads(raw)["result"])})
        self.assertEqual(normalized.result, "42")
        self.assertEqual(observed[0].receipt.state, "terminal")
        self.assertEqual(
            observed[0].request_sha256, authority.before_dispatch.await_args.args[0].body_sha256
        )
        self.assertIsNone(observed[0].response_bytes)

    async def test_domain_json_large_schema_uses_one_copy_and_selected_thinking(self):
        binding = replace(BINDING, model="gemini-3.8-flash", effort="medium")
        capability = replace(
            CAPABILITY,
            model=binding.model,
            effort=binding.effort,
            thinking_level="MEDIUM",
            response_models=(binding.model,),
        )
        authority = AsyncMock()
        authority.resolve.return_value = CredentialLease(binding, {"access_token": "synthetic"})
        marker = "contract description " * 300
        schema = {
            "type": "object",
            "properties": {"result": {"type": "string", "description": marker}},
            "required": ["result"],
            "additionalProperties": False,
        }
        # The final request fits, but two copies of the schema description
        # alone would exceed this guard before the old adapter could strip one.
        limits = replace(LIMITS, max_request_bytes=10_000)
        self.assertGreater(2 * len(marker), limits.max_request_bytes)

        async def handle(request):
            body = json.loads(request.content)
            config = body["generationConfig"]
            self.assertEqual(config["thinkingConfig"]["thinkingLevel"], "MEDIUM")
            self.assertEqual(config["responseMimeType"], "application/json")
            self.assertEqual(config["maxOutputTokens"], limits.output_tokens)
            self.assertNotIn("responseSchema", config)
            self.assertNotIn("responseJsonSchema", config)
            self.assertEqual(request.content.count(marker.encode()), 1)
            self.assertLessEqual(len(request.content), limits.max_request_bytes)
            self.assertEqual(request.content, authority.before_dispatch.await_args.args[0].body)
            return httpx2.Response(
                200,
                json={
                    "responseId": "domain-json-receipt",
                    "modelVersion": binding.model,
                    "candidates": [
                        {
                            "content": {"role": "model", "parts": [{"text": '{"result":"ok"}'}]},
                            "finishReason": "STOP",
                        }
                    ],
                    "usageMetadata": {
                        "promptTokenCount": 1800,
                        "candidatesTokenCount": 10,
                        "thoughtsTokenCount": 20,
                        "totalTokenCount": 1830,
                    },
                },
            )

        result = await dispatch_vertex_raw(
            binding,
            capability=capability,
            messages=[ModelRequest.user_text_prompt("Research question")],
            json_schema=schema,
            schema_name="research_fixture",
            limits=limits,
            authority=authority,
            transport=httpx2.MockTransport(handle),
        )
        self.assertEqual(Answer.model_validate_json(result).result, "ok")
        authority.before_dispatch.assert_awaited_once()
        authority.finish.assert_awaited_once()
        self.assertEqual(authority.finish.await_args.args[1].state, "terminal")

    async def test_vertex_denied_claim_has_no_observation(self):
        authority = AsyncMock()
        authority.resolve.return_value = CredentialLease(BINDING, {"access_token": "synthetic"})
        authority.before_dispatch.side_effect = ProjectError("Duplicate attempt")
        observed = []
        sends = []

        async def handle(request):
            sends.append(request)
            return httpx2.Response(200, json={})

        with self.assertRaises(ProjectError):
            await dispatch_vertex(
                BINDING,
                capability=CAPABILITY,
                messages=semantic_messages(HISTORY),
                schema=Answer,
                limits=LIMITS,
                authority=authority,
                transport=httpx2.MockTransport(handle),
                on_observation=observed.append,
            )
        self.assertEqual(observed, [])
        self.assertEqual(sends, [])
        authority.finish.assert_awaited_once()
        self.assertEqual(
            authority.finish.await_args.args[2], authority.before_dispatch.await_args.args[2]
        )

    async def test_vertex_selected_credential_excluded_before_claim(self):
        for token in ("non-pattern-secret-942", 'escaped-"secret"-942'):
            with self.subTest(escaped='"' in token):
                authority = AsyncMock()
                authority.resolve.return_value = CredentialLease(BINDING, {"access_token": token})
                sends = []
                observed = []

                async def handle(request, sends=sends):
                    sends.append(request)
                    return httpx2.Response(200, json={})

                with self.assertRaisesRegex(ProjectError, "credential is present") as caught:
                    await dispatch_vertex(
                        BINDING,
                        capability=CAPABILITY,
                        messages=semantic_messages([SemanticTurn("user", f"Evidence {token}")]),
                        schema=Answer,
                        limits=LIMITS,
                        authority=authority,
                        transport=httpx2.MockTransport(handle),
                        on_observation=observed.append,
                    )
                self.assertNotIn(token, str(caught.exception))
                authority.before_dispatch.assert_not_awaited()
                authority.finish.assert_not_awaited()
                self.assertEqual(sends, [])
                self.assertEqual(observed, [])

    async def test_vertex_single_deadline(self):
        authority = AsyncMock()
        limits = replace(LIMITS, timeout_seconds=1.5)
        sent = asyncio.Event()

        async def resolve(binding):
            await asyncio.sleep(0.7)
            return CredentialLease(binding, {"access_token": "synthetic"})

        async def handle(_request):
            sent.set()
            await asyncio.sleep(1.1)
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
