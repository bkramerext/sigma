"""Offline physical reasoning-mode wire, terminal attestation and settlement."""

import asyncio
import hashlib
import json
from dataclasses import replace

import httpx
import pytest
from pydantic import BaseModel

from sigma import paper_inference
from sigma.inference_adapter import (
    AttemptReceipt,
    CredentialLease,
    InferenceBinding,
    Limits,
    WireAdmission,
    dispatch_openai,
    openai_reasoning_payload,
    prepare_openai,
)
from sigma.projects import ProjectError
from sigma.reasoning_modes import ReasoningMode


def _binding(mode: ReasoningMode) -> InferenceBinding:
    return InferenceBinding(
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
        effort="medium",
        openai_mode="api_key",
        reasoning_mode=mode,
    )


class _Authority:
    def __init__(self) -> None:
        self.claims: list[tuple[WireAdmission, str]] = []
        self.receipts: list[tuple[InferenceBinding, AttemptReceipt, str]] = []

    async def resolve(self, binding: InferenceBinding) -> CredentialLease:
        return CredentialLease(
            binding, {"mode": "api_key", "status": "connected", "token": "fixture-token"}
        )

    async def before_dispatch(
        self, wire: WireAdmission, lease: CredentialLease, claim_id: str
    ) -> None:
        assert wire.binding == lease.binding
        self.claims.append((wire, claim_id))

    async def finish(
        self, binding: InferenceBinding, receipt: AttemptReceipt, claim_id: str
    ) -> None:
        self.receipts.append((binding, receipt, claim_id))


@pytest.mark.parametrize(
    ("effective", "accepted"),
    [("pro", True), ("standard", False), (None, False)],
)
def test_pro_dispatch_settles_before_accepting_only_attested_output(
    effective: str | None, accepted: bool
) -> None:
    binding = _binding("pro")
    limits = Limits(30, 4096, 4096, 16)
    payload = {
        "model": binding.model,
        "store": False,
        "reasoning": openai_reasoning_payload(binding),
        "max_output_tokens": 16,
        "input": [{"role": "user", "content": "fixture"}],
    }
    prepared = prepare_openai(binding, payload, limits)
    authority = _Authority()
    sends: list[bytes] = []

    def send(request: httpx.Request) -> httpx.Response:
        assert len(authority.claims) == 1
        assert request.url == httpx.URL("https://api.openai.com/v1/responses")
        assert request.content == prepared.admission.body
        assert json.loads(request.content)["reasoning"] == {"effort": "medium", "mode": "pro"}
        sends.append(request.content)
        response = {
            "status": "completed",
            "model": binding.model,
            "output": [],
            "usage": {"input_tokens": 5, "output_tokens": 3},
            "reasoning": {} if effective is None else {"mode": effective},
        }
        return httpx.Response(200, json=response)

    async def run() -> None:
        if accepted:
            result = await dispatch_openai(
                prepared, limits=limits, authority=authority, transport=httpx.MockTransport(send)
            )
            assert result["reasoning"]["mode"] == "pro"
        else:
            with pytest.raises(ProjectError, match="reasoning mode could not be confirmed"):
                await dispatch_openai(
                    prepared,
                    limits=limits,
                    authority=authority,
                    transport=httpx.MockTransport(send),
                )

    asyncio.run(run())
    assert len(sends) == len(authority.claims) == len(authority.receipts) == 1
    wire, claim = authority.claims[0]
    settled_binding, receipt, settled_claim = authority.receipts[0]
    assert wire.body_sha256 == hashlib.sha256(sends[0]).hexdigest()
    assert settled_binding == binding and settled_claim == claim
    assert receipt.state == "terminal"
    assert receipt.usage.output_tokens == 3
    assert receipt.observed_effective_mode == ("pro" if accepted else None)


def test_bound_standard_payload_is_legacy_and_pro_cannot_use_implicit_sponsor() -> None:
    standard = _binding("standard")
    assert openai_reasoning_payload(standard) == {"effort": "medium"}
    with pytest.raises(ValueError, match="Pro reasoning requires"):
        replace(standard, reasoning_mode="pro", openai_mode=None)


@pytest.mark.parametrize("status", ["completed", "incomplete"])
def test_unattested_pro_stream_never_releases_delta_or_partial_output(status: str) -> None:
    binding = _binding("pro")
    limits = Limits(30, 4096, 4096, 16)
    prepared = prepare_openai(
        binding,
        {
            "model": binding.model,
            "store": False,
            "reasoning": openai_reasoning_payload(binding),
            "max_output_tokens": 16,
            "stream": True,
            "input": [{"role": "user", "content": "fixture"}],
        },
        limits,
    )
    authority = _Authority()
    deltas: list[str] = []
    terminal = {
        "id": "response-fixture",
        "status": status,
        "model": binding.model,
        "output": [],
        "usage": {"input_tokens": 5, "output_tokens": 3},
        "reasoning": {"mode": "standard"},
        "incomplete_details": {"reason": "max_output_tokens"},
    }
    events = [
        {
            "type": "response.created",
            "sequence_number": 0,
            "response": {"id": terminal["id"]},
        },
        {
            "type": "response.output_text.delta",
            "sequence_number": 1,
            "delta": "unattested fixture text",
        },
        {
            "type": f"response.{status}",
            "sequence_number": 2,
            "response": terminal,
        },
    ]

    def send(request: httpx.Request) -> httpx.Response:
        assert len(authority.claims) == 1
        assert request.content == prepared.admission.body
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            text="".join(f"data: {json.dumps(event)}\n\n" for event in events),
        )

    async def run() -> None:
        with pytest.raises(ProjectError, match="reasoning mode could not be confirmed"):
            await dispatch_openai(
                prepared,
                limits=limits,
                authority=authority,
                transport=httpx.MockTransport(send),
                on_text_delta=deltas.append,
            )

    asyncio.run(run())
    assert deltas == []
    assert len(authority.claims) == len(authority.receipts) == 1
    settled_binding, receipt, settled_claim = authority.receipts[0]
    assert settled_binding == binding and settled_claim == authority.claims[0][1]
    assert receipt.state == "terminal"
    assert receipt.usage.output_tokens == 3
    assert receipt.observed_effective_mode is None


@pytest.mark.parametrize("mode", ["standard", "pro"])
def test_registered_paper_freezes_mode_without_mutating_semantic_payload(
    mode: ReasoningMode,
) -> None:
    binding = _binding(mode)
    authority = _Authority()
    sends: list[bytes] = []

    class Draft(BaseModel):
        answer: str

    payload = {
        "model": binding.model,
        "store": False,
        "reasoning": {"effort": binding.effort},
        "max_output_tokens": 16,
        "instructions": "fixture",
        "input": "fixture",
        "text": {"format": {"type": "json_schema", "schema": Draft.model_json_schema()}},
    }

    def send(request: httpx.Request) -> httpx.Response:
        assert len(authority.claims) == 1
        assert json.loads(request.content)["reasoning"] == openai_reasoning_payload(binding)
        sends.append(request.content)
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "model": binding.model,
                "reasoning": {"mode": mode},
                "usage": {"input_tokens": 5, "output_tokens": 3},
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": '{"answer":"fixture"}'}],
                    }
                ],
            },
        )

    route = paper_inference.PaperRoute(
        binding, authority, openai_transport=httpx.MockTransport(send)
    )
    result = asyncio.run(paper_inference.dispatch(route, payload, Draft, 30, 4096))
    assert isinstance(result.value, Draft)
    assert result.value.answer == "fixture"
    assert result.attempt is not None
    metadata = result.attempt.metadata()
    assert paper_inference.valid_attempt_metadata(metadata)
    if mode == "pro":
        assert metadata["reasoning_mode"] == "pro"
    else:
        assert "reasoning_mode" not in metadata
    assert payload["reasoning"] == {"effort": binding.effort}
    assert len(sends) == len(authority.claims) == len(authority.receipts) == 1
    wire, claim = authority.claims[0]
    assert wire.body_sha256 == hashlib.sha256(sends[0]).hexdigest()
    assert authority.receipts[0][0] == binding
    assert authority.receipts[0][2] == claim


def test_paper_provenance_preserves_historical_shapes_and_rejects_unconfirmed_pro() -> None:
    standard = _binding("standard")
    historical = {
        "provider": "openai",
        "model": standard.model,
        "effort": standard.effort,
        "attempt_id": standard.attempt_id,
    }
    assert paper_inference.valid_attempt_metadata(historical)
    attributed = paper_inference.PaperAttempt.from_binding(standard).metadata()
    assert paper_inference.valid_attempt_metadata(attributed)
    assert "reasoning_mode" not in attributed

    pro = _binding("pro")
    with pytest.raises(ProjectError, match="settled completed response"):
        paper_inference.PaperAttempt.from_binding(pro)
    completed = {
        "status": "completed",
        "model": pro.model,
        "reasoning": {"mode": "pro"},
    }
    unknown = AttemptReceipt("unknown")
    with pytest.raises(ProjectError, match="settled completed response"):
        paper_inference.PaperAttempt.from_binding(
            pro, unknown.usage, receipt=unknown, response=completed
        )
    terminal = AttemptReceipt("terminal")
    with pytest.raises(ProjectError, match="confirmed reasoning mode"):
        paper_inference.PaperAttempt.from_binding(
            pro, terminal.usage, receipt=terminal, response={**completed, "reasoning": {}}
        )
    assert not paper_inference.valid_attempt_metadata({**historical, "reasoning_mode": "pro"})
    assert not paper_inference.valid_attempt_metadata(
        {**attributed, "funding": "personal", "reasoning_mode": "pro"}
    )


@pytest.mark.parametrize("failure", ["http", "cancelled", "wrong_model", "duplicate"])
def test_pro_receipt_does_not_attest_an_unverified_attempt(failure: str) -> None:
    binding = _binding("pro")
    limits = Limits(30, 4096, 4096, 16)
    prepared = prepare_openai(
        binding,
        {
            "model": binding.model,
            "store": False,
            "reasoning": openai_reasoning_payload(binding),
            "max_output_tokens": 16,
            "input": [{"role": "user", "content": "fixture"}],
        },
        limits,
    )

    class SingleClaimAuthority(_Authority):
        async def before_dispatch(
            self, wire: WireAdmission, lease: CredentialLease, claim_id: str
        ) -> None:
            if self.claims:
                raise ProjectError("Duplicate attempt")
            await super().before_dispatch(wire, lease, claim_id)

    authority = SingleClaimAuthority()
    sends: list[bytes] = []

    async def send(request: httpx.Request) -> httpx.Response:
        sends.append(request.content)
        if failure == "cancelled":
            raise asyncio.CancelledError
        return httpx.Response(
            429 if failure == "http" else 200,
            json={
                "status": "completed",
                "model": "different-model" if failure == "wrong_model" else binding.model,
                "reasoning": {"mode": "pro"},
                "usage": {"input_tokens": 5, "output_tokens": 3},
                "output": [],
            },
        )

    async def run() -> None:
        transport = httpx.MockTransport(send)
        if failure == "duplicate":
            await dispatch_openai(
                prepared, limits=limits, authority=authority, transport=transport
            )
            assert authority.receipts[0][1].observed_effective_mode == "pro"
        error = asyncio.CancelledError if failure == "cancelled" else ProjectError
        with pytest.raises(error):
            await dispatch_openai(
                prepared, limits=limits, authority=authority, transport=transport
            )

    asyncio.run(run())
    assert len(sends) == len(authority.claims) == 1
    receipt = authority.receipts[-1][1]
    assert receipt.state == "unknown"
    assert receipt.observed_effective_mode is None
    if failure == "duplicate":
        assert len(authority.receipts) == 2
        assert authority.receipts[0][2] != authority.receipts[1][2]
    else:
        assert len(authority.receipts) == 1
        assert authority.receipts[0][2] == authority.claims[0][1]
