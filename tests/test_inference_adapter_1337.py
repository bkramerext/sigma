"""B1 transport tests; synthetic inputs, no real credentials or network."""

import asyncio
import json
import unittest
from dataclasses import replace
from unittest.mock import ANY, AsyncMock, patch

import httpx

from sigma.inference_adapter import (
    AttemptReceipt,
    CredentialLease,
    IncompleteInference,
    InferenceBinding,
    Limits,
    UsageObservation,
    dispatch_openai,
    openai_usage,
    prepare_openai,
    vertex_usage,
)
from sigma.projects import ProjectError

BINDING = InferenceBinding(
    owner="owner",
    project="project",
    operation_id="operation",
    attempt_id="attempt",
    connection_id="connection",
    family="openai",
    kind="chatgpt_sponsored",
    funding="sponsored",
    inference_principal="inference-principal",
    billing_project=None,
    location=None,
    authorization_generation="generation",
    model="gpt-6.1-sol",
    effort="high",
)
LIMITS = Limits(5, 20000, 20000, 1000)
PAYLOAD = {
    "model": BINDING.model,
    "reasoning": {"effort": BINDING.effort},
    "store": False,
    "input": "Synthetic evidence.",
    "max_output_tokens": 1000,
}
RAW = {
    "model": BINDING.model,
    "status": "completed",
    "output": [],
    "usage": {
        "input_tokens": 10,
        "output_tokens": 5,
        "input_tokens_details": {"cached_tokens": 0},
        "output_tokens_details": {"reasoning_tokens": 2},
    },
}
CREDENTIAL = {"mode": "api_key", "status": "connected", "token": "synthetic-token"}


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    def test_usage_presence(self):
        self.assertEqual(openai_usage({}), UsageObservation(None, None, None, None))
        self.assertEqual(openai_usage(RAW), UsageObservation(10, 5, 0, 2))
        self.assertEqual(
            vertex_usage(
                {
                    "usageMetadata": {
                        "promptTokenCount": 10,
                        "candidatesTokenCount": 3,
                        "thoughtsTokenCount": 2,
                        "cachedContentTokenCount": 0,
                        "totalTokenCount": 15,
                    }
                }
            ),
            UsageObservation(10, 5, 0, 2),
        )

    def test_missing_vertex_cache_count_with_nonzero_details_is_invalid(self):
        metadata: dict[str, object] = {
            "promptTokenCount": 119,
            "candidatesTokenCount": 2,
            "thoughtsTokenCount": 28,
            "totalTokenCount": 149,
        }
        self.assertEqual(
            vertex_usage({"usageMetadata": metadata}), UsageObservation(119, 30, None, 28)
        )
        metadata["cacheTokensDetails"] = [{"modality": "TEXT", "tokenCount": 5}]
        usage = vertex_usage({"usageMetadata": metadata})
        self.assertIsNone(usage.cached_input_tokens)
        self.assertTrue(usage.invalid)

    def test_vertex_cache_breakdown_and_traffic_must_match_reviewed_tariff(self):
        metadata = {
            "promptTokenCount": 10000,
            "candidatesTokenCount": 30,
            "thoughtsTokenCount": 0,
            "totalTokenCount": 10030,
            "cachedContentTokenCount": 7000,
            "cacheTokensDetails": [{"modality": "TEXT", "tokenCount": 7000}],
            "trafficType": "ON_DEMAND",
        }
        self.assertFalse(vertex_usage({"usageMetadata": metadata}).invalid)
        for extra in (
            {"cachedContentTokenCount": 0},
            {"cacheTokensDetails": [{"modality": "TEXT", "tokenCount": 6000}]},
            {"cacheTokensDetails": [{"modality": "TEXT", "tokenCount": None}]},
            {"cacheTokensDetails": None},
            {"trafficType": "PROVISIONED_THROUGHPUT"},
            {"trafficType": "ON_DEMAND_PRIORITY"},
            {"trafficType": "ON_DEMAND_FLEX"},
        ):
            with self.subTest(extra=extra):
                self.assertTrue(vertex_usage({"usageMetadata": {**metadata, **extra}}).invalid)

    def test_vertex_inclusive_output_from_complete_tool_free_total(self):
        metadata = {
            "promptTokenCount": 119,
            "candidatesTokenCount": 30,
            "totalTokenCount": 149,
            "cachedContentTokenCount": 0,
        }
        self.assertEqual(
            vertex_usage({"usageMetadata": metadata}), UsageObservation(119, 30, 0, None)
        )
        for extra in (
            {"totalTokenCount": 120},
            {"totalTokenCount": 118},
            {"toolUsePromptTokenCount": 3},
            {"toolUsePromptTokenCount": None},
            {"toolUsePromptTokensDetails": [{"modality": "TEXT", "tokenCount": 3}]},
        ):
            with self.subTest(extra=extra):
                self.assertTrue(vertex_usage({"usageMetadata": {**metadata, **extra}}).invalid)
        del metadata["totalTokenCount"]
        self.assertIsNone(vertex_usage({"usageMetadata": metadata}).output_tokens)

    async def test_wrong_lease_and_forged_wire(self):
        prepared = prepare_openai(BINDING, PAYLOAD, LIMITS)
        authority = AsyncMock()
        authority.resolve.return_value = CredentialLease(
            replace(BINDING, owner="other"), CREDENTIAL
        )
        with self.assertRaisesRegex(ProjectError, "credential binding changed"):
            await dispatch_openai(prepared, limits=LIMITS, authority=authority)
        authority.before_dispatch.assert_not_awaited()
        with self.assertRaisesRegex(ProjectError, "policy changed"):
            await dispatch_openai(
                replace(prepared, stream=True), limits=LIMITS, authority=authority
            )
        authority.before_dispatch.assert_not_awaited()

    async def test_admission_cancellation(self):
        prepared = prepare_openai(BINDING, PAYLOAD, LIMITS)
        authority = AsyncMock()
        authority.resolve.return_value = CredentialLease(BINDING, CREDENTIAL)

        async def committed_then_cancel(*_args):
            raise asyncio.CancelledError

        authority.before_dispatch.side_effect = committed_then_cancel
        with self.assertRaises(asyncio.CancelledError):
            await dispatch_openai(prepared, limits=LIMITS, authority=authority)
        authority.finish.assert_awaited_once_with(BINDING, AttemptReceipt("unknown"), ANY)

    async def test_duplicate_claim_cannot_settle_first_attempt(self):
        prepared = prepare_openai(BINDING, PAYLOAD, LIMITS)
        authority = AsyncMock()
        authority.resolve.return_value = CredentialLease(BINDING, CREDENTIAL)
        claims = []
        receipts = []
        observed = []
        started = asyncio.Event()
        release = asyncio.Event()

        async def admit(_wire, _lease, claim_id):
            if claims:
                raise ProjectError("Duplicate attempt")
            claims.append(claim_id)

        async def finish(_binding, receipt, claim_id):
            if claim_id == claims[0]:
                receipts.append(receipt)

        async def handle(_request):
            started.set()
            await release.wait()
            return httpx.Response(200, json=RAW)

        authority.before_dispatch.side_effect = admit
        authority.finish.side_effect = finish
        first = asyncio.create_task(
            dispatch_openai(
                prepared,
                limits=LIMITS,
                authority=authority,
                transport=httpx.MockTransport(handle),
                on_observation=observed.append,
            )
        )
        await asyncio.wait_for(started.wait(), 2)
        with self.assertRaisesRegex(ProjectError, "Duplicate attempt"):
            await dispatch_openai(
                prepared, limits=LIMITS, authority=authority, on_observation=observed.append
            )
        self.assertEqual(receipts, [])
        self.assertEqual(observed, [])
        release.set()
        self.assertEqual(await first, RAW)
        self.assertEqual(receipts, [AttemptReceipt("terminal", openai_usage(RAW), 200)])
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0].claim_id, claims[0])
        self.assertEqual(observed[0].receipt, receipts[0])

    async def test_incomplete_observation_after_settlement(self):
        prepared = prepare_openai(BINDING, PAYLOAD, LIMITS)
        authority = AsyncMock()
        authority.resolve.return_value = CredentialLease(BINDING, CREDENTIAL)
        observed = []

        def observe(observation):
            authority.finish.assert_awaited_once()
            observed.append(observation)

        async def handle(_request):
            return httpx.Response(
                200,
                headers={"x-request-id": "req-synthetic"},
                json={
                    **RAW,
                    "status": "incomplete",
                    "incomplete_details": {"reason": "max_output_tokens"},
                    "output": [
                        {"type": "message", "content": [{"type": "output_text", "text": "partial"}]}
                    ],
                },
            )

        with self.assertRaises(IncompleteInference) as caught:
            await dispatch_openai(
                prepared,
                limits=LIMITS,
                authority=authority,
                transport=httpx.MockTransport(handle),
                on_observation=observe,
            )
        self.assertEqual(caught.exception.partial_text, "partial")
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0].receipt.state, "terminal")
        self.assertEqual(observed[0].request_sha256, prepared.admission.body_sha256)
        self.assertEqual(observed[0].provider_request_id, "req-synthetic")
        self.assertIsNone(observed[0].response_bytes)
        self.assertNotIn(CREDENTIAL["token"], repr(observed[0]))

    async def test_stream_incomplete_is_not_success(self):
        prepared = prepare_openai(BINDING, {**PAYLOAD, "stream": True}, LIMITS)
        authority = AsyncMock()
        authority.resolve.return_value = CredentialLease(BINDING, CREDENTIAL)
        observed = []
        events = [
            {"type": "response.created", "sequence_number": 0, "response": {"id": "r1"}},
            {"type": "response.output_text.delta", "sequence_number": 1, "delta": "partial"},
            {
                "type": "response.incomplete",
                "sequence_number": 2,
                "response": {
                    **RAW,
                    "id": "r1",
                    "status": "incomplete",
                    "incomplete_details": {"reason": "max_output_tokens"},
                },
            },
        ]
        body = "".join("data: " + json.dumps(event) + "\n\n" for event in events).encode()

        async def handle(_request):
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

        with self.assertRaises(IncompleteInference) as caught:
            await dispatch_openai(
                prepared,
                limits=LIMITS,
                authority=authority,
                transport=httpx.MockTransport(handle),
                on_observation=observed.append,
            )
        self.assertEqual(caught.exception.partial_text, "partial")
        self.assertEqual(observed[0].receipt.state, "terminal")
        self.assertEqual(observed[0].receipt.usage, openai_usage(RAW))

        # A terminal-like frame with corrupt JSON or conflicting trailing
        # bytes cannot establish a proven incomplete response.
        for invalid in (body[:-2], body[:-10], body + b"data: {bad}\n\n", body + b"data: {"):
            with self.subTest(invalid=invalid[-20:]):
                authority.reset_mock()
                observed.clear()

                async def corrupt(_request, invalid=invalid):
                    return httpx.Response(
                        200, headers={"content-type": "text/event-stream"}, content=invalid
                    )

                with self.assertRaises((ProjectError, ValueError)) as failure:
                    await dispatch_openai(
                        prepared,
                        limits=LIMITS,
                        authority=authority,
                        transport=httpx.MockTransport(corrupt),
                        on_observation=observed.append,
                    )
                self.assertNotIsInstance(failure.exception, IncompleteInference)
                self.assertEqual(observed[0].receipt.state, "unknown")

    async def test_stream_diagnostic_excludes_untrusted_event_fields(self):
        prepared = prepare_openai(BINDING, {**PAYLOAD, "stream": True}, LIMITS)
        authority = AsyncMock()
        authority.resolve.return_value = CredentialLease(BINDING, CREDENTIAL)
        secret = "fixture-private-diagnostic-text"
        events = [
            {"type": "response.created", "sequence_number": 0, "response": {"id": "r1"}},
            {"type": secret, "sequence_number": 0},
        ]
        body = "".join("data: " + json.dumps(event) + "\n\n" for event in events).encode()

        async def handle(_request):
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

        with self.assertRaises(ValueError) as caught:
            await dispatch_openai(
                prepared,
                limits=LIMITS,
                authority=authority,
                transport=httpx.MockTransport(handle),
            )
        self.assertNotIn(secret, str(caught.exception))
        authority.finish.assert_awaited_once_with(
            BINDING, AttemptReceipt("unknown", http_status=200), ANY
        )

    async def test_observer_only_after_confirmed_claim(self):
        prepared = prepare_openai(BINDING, PAYLOAD, LIMITS)
        authority = AsyncMock()
        authority.resolve.return_value = CredentialLease(BINDING, CREDENTIAL)
        observed = []

        async def handle(_request):
            return httpx.Response(200, json=RAW)

        transport = httpx.MockTransport(handle)
        authority.before_dispatch.side_effect = ProjectError("Duplicate attempt")
        with self.assertRaisesRegex(ProjectError, "Duplicate"):
            await dispatch_openai(
                prepared,
                limits=LIMITS,
                authority=authority,
                transport=transport,
                on_observation=observed.append,
            )
        self.assertEqual(observed, [])
        authority.finish.assert_awaited_once()
        authority.reset_mock()

        async def commit_then_cancel(*_args):
            raise asyncio.CancelledError

        authority.before_dispatch.side_effect = commit_then_cancel
        with self.assertRaises(asyncio.CancelledError):
            await dispatch_openai(
                prepared,
                limits=LIMITS,
                authority=authority,
                transport=transport,
                on_observation=observed.append,
            )
        self.assertEqual(observed, [])
        authority.finish.assert_awaited_once()
        self.assertEqual(
            authority.finish.await_args.args[2], authority.before_dispatch.await_args.args[2]
        )
        authority.reset_mock()
        authority.before_dispatch.side_effect = None
        await dispatch_openai(
            prepared,
            limits=LIMITS,
            authority=authority,
            transport=transport,
            on_observation=observed.append,
        )
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0].claim_id, authority.before_dispatch.await_args.args[2])

    async def test_selected_credential_excluded_from_exact_wire(self):
        for token in ("non-pattern-secret-942", 'escaped-"secret"-942'):
            with self.subTest(escaped='"' in token):
                authority = AsyncMock()
                authority.resolve.return_value = CredentialLease(
                    BINDING, {**CREDENTIAL, "token": token}
                )
                prepared = prepare_openai(
                    BINDING, {**PAYLOAD, "input": [{"content": f"Evidence {token}"}]}, LIMITS
                )
                sends = []
                observed = []

                async def handle(request, sends=sends):
                    sends.append(request)
                    return httpx.Response(200, json=RAW)

                with self.assertRaisesRegex(ProjectError, "credential is present") as caught:
                    await dispatch_openai(
                        prepared,
                        limits=LIMITS,
                        authority=authority,
                        transport=httpx.MockTransport(handle),
                        on_observation=observed.append,
                    )
                self.assertNotIn(token, str(caught.exception))
                authority.before_dispatch.assert_not_awaited()
                authority.finish.assert_not_awaited()
                self.assertEqual(sends, [])
                self.assertEqual(observed, [])

    async def test_observer_failure_preserves_provider_error(self):
        prepared = prepare_openai(BINDING, PAYLOAD, LIMITS)
        authority = AsyncMock()
        authority.resolve.return_value = CredentialLease(BINDING, CREDENTIAL)

        def broken(_observation):
            raise RuntimeError("private observer error")

        async def handle(request):
            raise httpx.ReadError("provider transport loss", request=request)

        with self.assertRaisesRegex(httpx.ReadError, "provider transport loss"):
            await dispatch_openai(
                prepared,
                limits=LIMITS,
                authority=authority,
                transport=httpx.MockTransport(handle),
                on_observation=broken,
            )
        authority.finish.assert_awaited_once()
        self.assertEqual(authority.finish.await_args.args[1].state, "unknown")

    async def test_exact_wire_and_settlement(self):
        prepared = prepare_openai(BINDING, PAYLOAD, LIMITS)
        authority = AsyncMock()
        authority.resolve.return_value = CredentialLease(BINDING, CREDENTIAL)

        async def handle(request):
            authority.before_dispatch.assert_awaited_once_with(
                prepared.admission, authority.resolve.return_value, ANY
            )
            self.assertEqual(request.content, prepared.admission.body)
            self.assertEqual(json.loads(request.content), PAYLOAD)
            return httpx.Response(200, json=RAW)

        result = await dispatch_openai(
            prepared,
            limits=LIMITS,
            authority=authority,
            transport=httpx.MockTransport(handle),
        )
        self.assertEqual(result, RAW)
        authority.finish.assert_awaited_once_with(
            BINDING, AttemptReceipt("terminal", openai_usage(RAW), 200), ANY
        )

    async def test_over_cap_terminal_settles_actual_usage_without_acceptance(self):
        payload = {**PAYLOAD, "max_output_tokens": 3}
        prepared = prepare_openai(BINDING, payload, LIMITS)
        authority = AsyncMock()
        authority.resolve.return_value = CredentialLease(BINDING, CREDENTIAL)
        observed = []

        async def handle(request):
            self.assertEqual(json.loads(request.content)["max_output_tokens"], 3)
            return httpx.Response(200, json=RAW)

        with self.assertRaisesRegex(ProjectError, "exceeded the requested output bound"):
            await dispatch_openai(
                prepared,
                limits=LIMITS,
                authority=authority,
                transport=httpx.MockTransport(handle),
                on_observation=observed.append,
            )
        authority.finish.assert_awaited_once_with(
            BINDING, AttemptReceipt("terminal", openai_usage(RAW), 200), ANY
        )
        self.assertEqual(observed[0].receipt.usage.output_tokens, 5)

    async def test_ambiguous_loss(self):
        prepared = prepare_openai(BINDING, PAYLOAD, LIMITS)
        authority = AsyncMock()
        authority.resolve.return_value = CredentialLease(BINDING, CREDENTIAL)

        async def handle(request):
            raise httpx.ReadError("synthetic", request=request)

        with self.assertRaises(httpx.ReadError):
            await dispatch_openai(
                prepared,
                limits=LIMITS,
                authority=authority,
                transport=httpx.MockTransport(handle),
            )
        authority.finish.assert_awaited_once_with(BINDING, AttemptReceipt("unknown"), ANY)

    async def test_cancel_after_dispatch(self):
        prepared = prepare_openai(BINDING, PAYLOAD, LIMITS)
        authority = AsyncMock()
        authority.resolve.return_value = CredentialLease(BINDING, CREDENTIAL)
        started = asyncio.Event()
        observed = []

        def broken(observation):
            observed.append(observation)
            raise RuntimeError("private observer error")

        async def handle(_request):
            started.set()
            await asyncio.Event().wait()
            raise AssertionError("Unexpected completion")

        task = asyncio.create_task(
            dispatch_openai(
                prepared,
                limits=LIMITS,
                authority=authority,
                transport=httpx.MockTransport(handle),
                on_observation=broken,
            )
        )
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        authority.finish.assert_awaited_once_with(BINDING, AttemptReceipt("unknown"), ANY)
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0].receipt.state, "unknown")

    async def test_sponsored_plan_exact_transport_and_no_billing_substitution(self):
        binding = replace(BINDING, openai_mode="chatgpt")
        payload = {**PAYLOAD, "stream": True}
        prepared = prepare_openai(binding, payload, LIMITS)
        authority = AsyncMock()
        token = "fixture-sponsor-plan-opaque"
        authority.resolve.return_value = CredentialLease(
            binding, {"mode": "chatgpt", "status": "connected", "token": token}
        )
        events = [
            {"type": "response.created", "sequence_number": 0, "response": {"id": "r1"}},
            {
                "type": "response.completed",
                "sequence_number": 1,
                "response": {**RAW, "id": "r1"},
            },
        ]
        body = "".join("data: " + json.dumps(event) + "\n\n" for event in events).encode()
        sent = []

        async def handle(request):
            sent.append(request)
            self.assertEqual(str(request.url), "https://api.openai.com/v1/responses")
            self.assertEqual(request.headers["authorization"], "Bearer " + token)
            self.assertEqual(request.headers["accept"], "text/event-stream")
            self.assertEqual(request.content, prepared.admission.body)
            self.assertEqual(json.loads(request.content), payload)
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

        self.assertEqual(
            await dispatch_openai(
                prepared,
                limits=LIMITS,
                authority=authority,
                transport=httpx.MockTransport(handle),
            ),
            {**RAW, "id": "r1"},
        )
        authority.before_dispatch.assert_awaited_once()
        authority.finish.assert_awaited_once_with(
            binding, AttemptReceipt("terminal", openai_usage(RAW), 200), ANY
        )
        self.assertEqual(len(sent), 1)
        authority.reset_mock()
        authority.resolve.return_value = CredentialLease(binding, CREDENTIAL)
        with self.assertRaisesRegex(ProjectError, "credential mode changed"):
            await dispatch_openai(
                prepared,
                limits=LIMITS,
                authority=authority,
                transport=httpx.MockTransport(handle),
            )
        authority.before_dispatch.assert_not_awaited()
        authority.finish.assert_not_awaited()
        self.assertEqual(len(sent), 1)

        # Legacy plan payloads lack a cap. Do not mutate them to admit.
        uncapped = dict(payload)
        del uncapped["max_output_tokens"]
        with self.assertRaisesRegex(ProjectError, "Missing provider output bound"):
            prepare_openai(binding, uncapped, LIMITS)
        with self.assertRaisesRegex(ProjectError, "bounded streaming"):
            prepare_openai(binding, PAYLOAD, LIMITS)
        with self.assertRaises(ValueError):
            replace(BINDING, kind="api_key", funding="api_key", openai_mode="chatgpt")
        self.assertNotEqual(binding.native_scope(), BINDING.native_scope())

    async def test_personal_worker_no_fallback(self):
        binding = replace(BINDING, kind="chatgpt", funding="personal")
        payload = {**PAYLOAD, "stream": True}
        prepared = prepare_openai(binding, payload, LIMITS, personal_worker=True)
        authority = AsyncMock()
        authority.resolve.return_value = CredentialLease(BINDING, CREDENTIAL)
        credential = {
            "mode": "chatgpt",
            "status": "connected",
            "transport": "personal_worker",
            "worker_binding": "a" * 64,
            "token": "",
        }
        authority.resolve.return_value = CredentialLease(binding, credential)
        with patch(
            "sigma.model_dispatch.private_response_if_selected", new_callable=AsyncMock
        ) as worker:
            worker.return_value = RAW
            self.assertEqual(
                await dispatch_openai(prepared, limits=LIMITS, authority=authority),
                RAW,
            )
            worker.assert_awaited_once()
            assert worker.await_args is not None
            args, kwargs = worker.await_args
            self.assertEqual(args, (credential, payload))
            self.assertGreaterEqual(kwargs["timeout_seconds"], 1)
            self.assertLessEqual(kwargs["timeout_seconds"], LIMITS.timeout_seconds)
            self.assertEqual(kwargs["request_id"], authority.before_dispatch.await_args.args[2])
            self.assertRegex(kwargs["request_id"], r"^[0-9a-f]{32}$")

    async def test_personal_rpc_reply_bound_stops_reading_and_closes(self):
        from sigma import cloud_auth, personal_inference

        principal = cloud_auth.Principal("fixture", "fixture@example.test", "member")
        chunks = []

        class OversizedReply(httpx.AsyncByteStream):
            async def __aiter__(self):
                for chunk in (b"{" * 8, b"x" * 9, b"unread"):
                    chunks.append(chunk)
                    yield chunk

            async def aclose(self):
                chunks.append(b"closed")

        async def handle(request):
            self.assertEqual(request.url.path, "/v1/response")
            return httpx.Response(200, stream=OversizedReply())

        with (
            patch.object(personal_inference, "_socket", new=AsyncMock(return_value="unused.sock")),
            patch.object(
                personal_inference.personal_browser, "sign_in_preview_enabled", return_value=False
            ),
            patch.object(personal_inference, "_MAX_REPLY", 16),
            patch.object(httpx, "AsyncHTTPTransport", return_value=httpx.MockTransport(handle)),
            self.assertRaisesRegex(
                personal_inference.PersonalInferenceUnavailable, "reply is too large"
            ),
        ):
            await personal_inference._request(principal, "POST", "/v1/response", {})
        self.assertEqual(chunks, [b"{" * 8, b"x" * 9, b"closed"])

    async def test_direct_provider_compressed_reply_denied_before_read(self):
        import gzip

        class CompressedReply(httpx.AsyncByteStream):
            def __init__(self):
                self.events = []
                self.compressed = gzip.compress(b"x" * 100_000)

            async def __aiter__(self):
                self.events.append("read")
                yield self.compressed

            async def aclose(self):
                self.events.append("closed")

        for stream in (False, True):
            prepared = prepare_openai(BINDING, {**PAYLOAD, "stream": stream}, LIMITS)
            authority = AsyncMock()
            authority.resolve.return_value = CredentialLease(BINDING, CREDENTIAL)
            reply = CompressedReply()

            async def handle(request, reply=reply):
                self.assertEqual(request.headers["accept-encoding"], "identity")
                return httpx.Response(200, headers={"content-encoding": "gzip"}, stream=reply)

            with self.assertRaisesRegex(ProjectError, "Unexpected inference response encoding"):
                await dispatch_openai(
                    prepared,
                    limits=LIMITS,
                    authority=authority,
                    transport=httpx.MockTransport(handle),
                )
            self.assertEqual(reply.events, ["closed"])
            authority.finish.assert_awaited_once_with(
                BINDING, AttemptReceipt("unknown", http_status=200), ANY
            )

    async def test_personal_rpc_compressed_reply_denied_before_read(self):
        import gzip

        from sigma import cloud_auth, personal_inference

        principal = cloud_auth.Principal("fixture", "fixture@example.test", "member")
        events = []
        compressed = gzip.compress(b"x" * 100_000)

        class CompressedReply(httpx.AsyncByteStream):
            async def __aiter__(self):
                events.append("read")
                yield compressed

            async def aclose(self):
                events.append("closed")

        async def handle(request):
            self.assertEqual(request.headers["accept-encoding"], "identity")
            return httpx.Response(
                200, headers={"content-encoding": "gzip"}, stream=CompressedReply()
            )

        with (
            patch.object(personal_inference, "_socket", new=AsyncMock(return_value="unused.sock")),
            patch.object(
                personal_inference.personal_browser, "sign_in_preview_enabled", return_value=False
            ),
            patch.object(personal_inference, "_MAX_REPLY", 1024),
            patch.object(httpx, "AsyncHTTPTransport", return_value=httpx.MockTransport(handle)),
            self.assertRaisesRegex(
                personal_inference.PersonalInferenceUnavailable, "Unexpected worker reply encoding"
            ),
        ):
            await personal_inference._request(principal, "POST", "/v1/response", {})
        self.assertEqual(events, ["closed"])

    async def test_personal_worker_actual_rpc_validation(self):
        from sigma import personal_inference

        binding = replace(BINDING, kind="chatgpt", funding="personal")
        payload = {**PAYLOAD, "stream": True}
        prepared = prepare_openai(binding, payload, LIMITS, personal_worker=True)
        authority = AsyncMock()
        worker_binding = "a" * 64
        credential = {
            "mode": "chatgpt",
            "status": "connected",
            "transport": "personal_worker",
            "worker_binding": worker_binding,
            "token": "",
        }
        authority.resolve.return_value = CredentialLease(binding, credential)
        principal = object()
        with (
            patch("sigma.login_activity.require_execution_access"),
            patch.object(personal_inference, "_current_principal", return_value=principal),
            patch.object(personal_inference, "account", new_callable=AsyncMock) as account,
            patch.object(personal_inference, "_request", new_callable=AsyncMock) as rpc,
        ):
            account.return_value = {
                "status": "verified",
                "binding": worker_binding,
                "models": [binding.model],
            }
            rpc.return_value = {"binding": worker_binding, "response": RAW}
            self.assertEqual(
                await dispatch_openai(prepared, limits=LIMITS, authority=authority), RAW
            )
            rpc.assert_awaited_once()
            assert rpc.await_args is not None
            args = rpc.await_args.args
            self.assertEqual(args[:3], (principal, "POST", "/v1/response"))
            self.assertEqual(args[3]["expected_binding"], worker_binding)
            self.assertEqual(args[3]["payload"], payload)
            self.assertEqual(args[3]["request_id"], authority.before_dispatch.await_args.args[2])
            self.assertNotIn("token", args[3])
            authority.finish.assert_awaited_once()
            authority.reset_mock()
            rpc.reset_mock()
            rpc.return_value = {
                "binding": worker_binding,
                "response": {
                    **RAW,
                    "status": "incomplete",
                    "incomplete_details": {"reason": "max_output_tokens"},
                    "output": [
                        {"type": "message", "content": [{"type": "output_text", "text": "partial"}]}
                    ],
                },
            }
            with self.assertRaises(IncompleteInference) as incomplete:
                await dispatch_openai(prepared, limits=LIMITS, authority=authority)
            self.assertEqual(incomplete.exception.partial_text, "partial")
            finish = authority.finish.await_args
            assert finish is not None
            self.assertEqual(finish.args[1].state, "terminal")
            authority.reset_mock()
            rpc.reset_mock()
            account.return_value = {
                "status": "verified",
                "binding": "b" * 64,
                "models": [binding.model],
            }
            with self.assertRaisesRegex(ProjectError, "account changed"):
                await dispatch_openai(prepared, limits=LIMITS, authority=authority)
            rpc.assert_not_awaited()
            authority.finish.assert_awaited_once()
            self.assertEqual(authority.finish.await_args.args[1].state, "unknown")

        uncapped = dict(payload)
        del uncapped["max_output_tokens"]
        with self.assertRaisesRegex(ProjectError, "Missing provider output bound"):
            prepare_openai(binding, uncapped, LIMITS, personal_worker=True)
        with self.assertRaisesRegex(ProjectError, "bounded streaming"):
            prepare_openai(binding, PAYLOAD, LIMITS, personal_worker=True)

    async def test_personal_direct_exact_sse_transport(self):
        binding = replace(BINDING, kind="chatgpt", funding="personal")
        payload = {**PAYLOAD, "stream": True}
        prepared = prepare_openai(binding, payload, LIMITS)
        authority = AsyncMock()
        credential = {"mode": "chatgpt", "status": "connected", "token": "direct-plan-fixture"}
        authority.resolve.return_value = CredentialLease(binding, credential)
        events = [
            {"type": "response.created", "sequence_number": 0, "response": {"id": "r1"}},
            {
                "type": "response.completed",
                "sequence_number": 1,
                "response": {**RAW, "id": "r1"},
            },
        ]
        body = "".join("data: " + json.dumps(event) + "\n\n" for event in events).encode()

        async def handle(request):
            self.assertEqual(str(request.url), "https://api.openai.com/v1/responses")
            self.assertEqual(request.headers["authorization"], "Bearer direct-plan-fixture")
            self.assertEqual(request.headers["accept"], "text/event-stream")
            self.assertEqual(request.content, prepared.admission.body)
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

        self.assertEqual(
            await dispatch_openai(
                prepared,
                limits=LIMITS,
                authority=authority,
                transport=httpx.MockTransport(handle),
            ),
            {**RAW, "id": "r1"},
        )
        authority.finish.assert_awaited_once_with(
            binding, AttemptReceipt("terminal", openai_usage(RAW), 200), ANY
        )
        self.assertEqual(len(binding.native_scope()), 12)
        self.assertNotEqual(
            binding.native_scope(),
            replace(binding, authorization_generation="rotated").native_scope(),
        )

    async def test_slow_resolution_and_dispatch_share_deadline(self):
        limits = replace(LIMITS, timeout_seconds=0.3)
        prepared = prepare_openai(BINDING, PAYLOAD, limits)
        authority = AsyncMock()
        sent = asyncio.Event()

        async def resolve(binding):
            await asyncio.sleep(0.15)
            return CredentialLease(binding, CREDENTIAL)

        async def handle(_request):
            sent.set()
            await asyncio.sleep(0.25)
            return httpx.Response(200, json=RAW)

        authority.resolve.side_effect = resolve
        with self.assertRaises(TimeoutError):
            await dispatch_openai(
                prepared,
                limits=limits,
                authority=authority,
                transport=httpx.MockTransport(handle),
            )
        self.assertTrue(sent.is_set())
        authority.finish.assert_awaited_once_with(BINDING, AttemptReceipt("unknown"), ANY)

    async def test_double_cancel_preserves_claim_settlement(self):
        prepared = prepare_openai(BINDING, PAYLOAD, LIMITS)
        authority = AsyncMock()
        authority.resolve.return_value = CredentialLease(BINDING, CREDENTIAL)
        admitted = asyncio.Event()
        settling = asyncio.Event()
        release = asyncio.Event()
        settled = asyncio.Event()
        claims = []

        async def admit(_wire, _lease, claim):
            claims.append(claim)
            admitted.set()
            await asyncio.Event().wait()

        async def finish(binding, receipt, claim):
            self.assertEqual(binding, BINDING)
            self.assertEqual(claim, claims[0])
            self.assertEqual(receipt, AttemptReceipt("unknown"))
            settling.set()
            await release.wait()
            settled.set()

        authority.before_dispatch.side_effect = admit
        authority.finish.side_effect = finish
        task = asyncio.create_task(dispatch_openai(prepared, limits=LIMITS, authority=authority))
        await asyncio.wait_for(admitted.wait(), 2)
        task.cancel()
        await asyncio.wait_for(settling.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        release.set()
        await asyncio.wait_for(settled.wait(), 2)
        authority.finish.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
