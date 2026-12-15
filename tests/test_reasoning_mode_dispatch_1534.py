"""Physical Standard/Pro dispatch contract; synthetic authority and HTTP only."""

import json
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

import httpx

from sigma.inference_adapter import (
    AttemptReceipt,
    CredentialLease,
    IncompleteInference,
    InferenceBinding,
    InferenceObservation,
    Limits,
    dispatch_openai,
    openai_reasoning_payload,
    openai_usage,
    prepare_openai,
)
from sigma.projects import ProjectError
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_openai_authority import OpenAIAttemptAuthority
from sigma.reasoning_modes import ReasoningMode

STANDARD = InferenceBinding(
    owner="owner",
    project="project",
    operation_id="operation",
    attempt_id="attempt",
    connection_id="connection",
    family="openai",
    kind="chatgpt_sponsored",
    funding="sponsored",
    inference_principal="principal",
    billing_project=None,
    location=None,
    authorization_generation="generation",
    model="gpt-6.1-sol",
    effort="high",
    openai_mode="api_key",
)
PRO = replace(STANDARD, reasoning_mode="pro")
LIMITS = Limits(5, 20_000, 20_000, 100)
CREDENTIAL = {"mode": "api_key", "status": "connected", "token": "synthetic-token"}
USAGE = {
    "input_tokens": 7,
    "output_tokens": 11,
    "input_tokens_details": {"cached_tokens": 0},
    "output_tokens_details": {"reasoning_tokens": 9},
}
PAYLOAD = {
    "model": STANDARD.model,
    "reasoning": {"effort": STANDARD.effort},
    "store": False,
    "max_output_tokens": 100,
    "input": "Synthetic evidence.",
}


def response(mode: ReasoningMode | None, *, incomplete: bool = False) -> dict:
    raw = {
        "id": "r1",
        "model": STANDARD.model,
        "status": "incomplete" if incomplete else "completed",
        "usage": USAGE,
        "output": [
            {"type": "message", "content": [{"type": "output_text", "text": "actual output"}]}
        ],
    }
    if mode is not None:
        raw["reasoning"] = {"effort": STANDARD.effort, "mode": mode}
    if incomplete:
        raw["incomplete_details"] = {"reason": "max_output_tokens"}
    return raw


class ReasoningModeDispatchTests(unittest.IsolatedAsyncioTestCase):
    def test_exact_constructor_preserves_standard_wire_and_rejects_mode_injection(self):
        legacy = httpx.Request("POST", "https://api.openai.com/v1/responses", json=PAYLOAD).content
        self.assertEqual(openai_reasoning_payload(STANDARD), PAYLOAD["reasoning"])
        self.assertEqual(prepare_openai(STANDARD, PAYLOAD, LIMITS).admission.body, legacy)
        self.assertEqual(openai_reasoning_payload(PRO), {"effort": "high", "mode": "pro"})
        for mode in ("standard", "pro", None):
            with self.assertRaisesRegex(ProjectError, "reasoning mode"):
                prepare_openai(
                    STANDARD, {**PAYLOAD, "reasoning": {"effort": "high", "mode": mode}}, LIMITS
                )
        with self.assertRaisesRegex(ProjectError, "reasoning mode"):
            prepare_openai(PRO, PAYLOAD, LIMITS)

    async def test_mode_mismatch_settles_once_without_success_or_partial_output(self):
        cases: tuple[tuple[InferenceBinding, ReasoningMode | None, bool], ...] = (
            (PRO, "standard", False),
            (PRO, None, False),
            (PRO, "standard", True),
            (PRO, None, True),
            (STANDARD, "pro", False),
            (STANDARD, "pro", True),
        )
        for selected, actual, incomplete in cases:
            with self.subTest(
                selected=selected.reasoning_mode, actual=actual, incomplete=incomplete
            ):
                authority = AsyncMock()
                authority.resolve.return_value = CredentialLease(selected, CREDENTIAL)
                wire = prepare_openai(
                    selected,
                    {**PAYLOAD, "reasoning": openai_reasoning_payload(selected)},
                    LIMITS,
                )
                raw = response(actual, incomplete=incomplete)
                observations: list[InferenceObservation] = []
                requests: list[httpx.Request] = []

                def handle(
                    request: httpx.Request, authority=authority, requests=requests, raw=raw
                ) -> httpx.Response:
                    authority.before_dispatch.assert_awaited_once()
                    requests.append(request)
                    return httpx.Response(200, json=raw)

                with self.assertRaisesRegex(ProjectError, "reasoning mode could not be confirmed"):
                    await dispatch_openai(
                        wire,
                        limits=LIMITS,
                        authority=authority,
                        transport=httpx.MockTransport(handle),
                        on_observation=observations.append,
                    )
                self.assertEqual(len(requests), 1)
                self.assertEqual(requests[0].content, wire.admission.body)
                self.assertEqual(requests[0].headers["Authorization"], "Bearer synthetic-token")
                receipt = AttemptReceipt("terminal", openai_usage(raw), 200)
                self.assertEqual(len(observations), 1)
                self.assertEqual(observations[0].binding, selected)
                self.assertEqual(observations[0].receipt, receipt)
                self.assertEqual(observations[0].request_sha256, wire.admission.body_sha256)
                authority.finish.assert_awaited_once_with(
                    selected, receipt, observations[0].claim_id
                )

    async def test_pro_stream_releases_text_only_after_matching_receipt(self):
        cases: tuple[tuple[ReasoningMode | None, bool], ...] = (
            ("pro", False),
            ("pro", True),
            ("standard", False),
            (None, True),
        )
        for actual, incomplete in cases:
            with self.subTest(actual=actual, incomplete=incomplete):
                authority = AsyncMock()
                authority.resolve.return_value = CredentialLease(PRO, CREDENTIAL)
                wire = prepare_openai(
                    PRO,
                    {**PAYLOAD, "stream": True, "reasoning": openai_reasoning_payload(PRO)},
                    LIMITS,
                )
                raw = response(actual, incomplete=incomplete)
                emitted: list[str] = []

                def delta(text: str, authority=authority, emitted=emitted) -> None:
                    authority.finish.assert_awaited_once()
                    emitted.append(text)

                events = [
                    {"type": "response.created", "sequence_number": 0, "response": {"id": "r1"}},
                    {"type": "response.output_text.delta", "sequence_number": 1, "delta": "delta"},
                    {
                        "type": "response.incomplete" if incomplete else "response.completed",
                        "sequence_number": 2,
                        "response": raw,
                    },
                ]
                body = "".join("data: " + json.dumps(event) + "\n\n" for event in events).encode()

                def handle(_request: httpx.Request, body=body) -> httpx.Response:
                    return httpx.Response(
                        200, headers={"content-type": "text/event-stream"}, content=body
                    )

                async def invoke(wire=wire, authority=authority):
                    return await dispatch_openai(
                        wire,
                        limits=LIMITS,
                        authority=authority,
                        transport=httpx.MockTransport(handle),
                        on_text_delta=delta,
                    )

                if actual != "pro":
                    with self.assertRaisesRegex(
                        ProjectError, "reasoning mode could not be confirmed"
                    ):
                        await invoke()
                    self.assertEqual(emitted, [])
                elif incomplete:
                    with self.assertRaises(IncompleteInference) as caught:
                        await invoke()
                    self.assertEqual(caught.exception.partial_text, "actual output")
                    self.assertEqual(emitted, [])
                else:
                    self.assertEqual(await invoke(), raw)
                    self.assertEqual(emitted, ["actual output"])
                authority.finish.assert_awaited_once()

    async def test_real_authority_requires_mode_selection_and_project_fences(self):
        policy = Mock(side_effect=AssertionError("Pro reached policy without verified selection."))
        authority = OpenAIAttemptAuthority(
            BrowserAuthority("owner", "generation", "synthetic-proof"), policy
        )
        wire = prepare_openai(PRO, {**PAYLOAD, "reasoning": openai_reasoning_payload(PRO)}, LIMITS)
        with self.assertRaisesRegex(
            ProjectError, "Pro reasoning requires current verified selection"
        ):
            await authority.before_dispatch(
                wire.admission, CredentialLease(PRO, CREDENTIAL), "claim"
            )
        policy.assert_not_called()

    async def test_authoritative_admission_rejection_precedes_network(self):
        authority = AsyncMock()
        authority.resolve.return_value = CredentialLease(PRO, CREDENTIAL)
        authority.before_dispatch.side_effect = ProjectError("Saved provider selection changed.")
        wire = prepare_openai(PRO, {**PAYLOAD, "reasoning": openai_reasoning_payload(PRO)}, LIMITS)

        def unexpected(_request: httpx.Request) -> httpx.Response:
            self.fail("A stale selected Mode reached provider I/O.")

        with self.assertRaisesRegex(ProjectError, "selection changed"):
            await dispatch_openai(
                wire,
                limits=LIMITS,
                authority=authority,
                transport=httpx.MockTransport(unexpected),
            )
        authority.finish.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
