"""Offline Luna diagnostic capability, not a dispatch or publication authority.

The staged-draft route is deliberately not mounted. A future caller must hold
the original owner/credential/role/settings fences, obtain explicit consent,
reserve the immutable diagnostic job, and validate durable settlement before
publishing this proof. Never use this helper to grant normal inference.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sigma.inference_adapter import (
    InferenceBinding,
    InferenceObservation,
    PreparedOpenAI,
    admit_wire,
    openai_reasoning_payload,
    openai_usage,
    prepare_openai,
)
from sigma.model_catalog import reviewed_efforts
from sigma.projects import ProjectError
from sigma.provider_accounting import maximum_liability, receipt_usage_cost
from sigma.provider_admission import _digest, _receipt_digest, _units
from sigma.provider_model_test import LIMITS, MAX_TEST_COST, PROMPT
from sigma.provider_pricing import ReviewedBounds, reviewed_openai_bounds
from sigma.reasoning_modes import assert_effective_reasoning_mode


@dataclass(frozen=True)
class OpenAIModelTest:
    """Credential-free frozen wire and conservative reviewed liability."""

    prepared: PreparedOpenAI
    bounds: ReviewedBounds
    maximum_cost: Decimal


def prepare_api_key_test(binding: InferenceBinding) -> OpenAIModelTest:
    """Build exactly one fixed diagnostic wire; no user input or provider I/O."""
    if (
        binding.family != "openai"
        or (binding.kind, binding.funding, binding.openai_mode)
        not in (("api_key", "api_key", None), ("chatgpt_sponsored", "sponsored", "api_key"))
        or binding.reasoning_mode != "standard"
        or binding.model != "gpt-6-luna"
        or binding.effort not in reviewed_efforts(binding.model)
    ):
        raise ProjectError("No reviewed bounded API-key model test.")
    payload = {
        "model": binding.model,
        "store": False,
        "stream": False,
        "input": [{"role": "user", "content": PROMPT}],
        "reasoning": openai_reasoning_payload(binding),
        "max_output_tokens": LIMITS.output_tokens,
    }
    prepared = prepare_openai(binding, payload, LIMITS)
    bounds = reviewed_openai_bounds(prepared.admission)
    # Use the entire allowed diagnostic envelope for preview and consent,
    # not a guessed token count or a discounted cache price.
    envelope = reviewed_openai_bounds(
        admit_wire(binding, b" " * LIMITS.max_request_bytes, LIMITS)
    )
    maximum = maximum_liability(envelope.tariff, envelope.input_tokens, envelope.output_tokens)
    actual = maximum_liability(bounds.tariff, bounds.input_tokens, bounds.output_tokens)
    from sigma.cloud_research import USD_UNITS

    rounded = Decimal(_units(maximum)) / USD_UNITS
    if not 0 < actual <= maximum <= rounded <= MAX_TEST_COST:
        raise ProjectError("API-key model test liability exceeds the reviewed cap.")
    return OpenAIModelTest(prepared, bounds, rounded)


def completed_api_key_proof(
    test: OpenAIModelTest,
    raw: dict[str, Any],
    observation: InferenceObservation,
) -> dict[str, Any]:
    """Build a candidate result from trusted adapter output, never a ledger claim.

    The caller must first use the existing physical dispatch authority and must
    then use complete_workspace (or equivalent original-settlement verification)
    with this observation. This is not a public receipt, retry decision, or
    permission to commit a staged credential. Unknown or conflicting evidence
    cannot produce a successful proof.
    """
    wire = test.prepared.admission
    receipt = observation.receipt
    usage = receipt.usage
    if (
        test != prepare_api_key_test(wire.binding)
        or observation.binding != wire.binding
        or observation.request_sha256 != wire.body_sha256
        or observation.request_bytes != wire.body_bytes
        or not observation.claim_id
        or observation.terminal_reason != "completed"
        or receipt.state != "terminal"
        or receipt.http_status != 200
        or receipt.observed_effective_mode is not None
        or raw.get("status") != "completed"
        or raw.get("model") != wire.binding.model
        or usage != openai_usage(raw)
        or usage.invalid
        or type(usage.input_tokens) is not int
        or type(usage.output_tokens) is not int
        or not 0 < usage.input_tokens <= test.bounds.input_tokens
        or not 0 < usage.output_tokens <= test.bounds.output_tokens
    ):
        raise ProjectError("Original API-key diagnostic response is not verified.")
    try:
        assert_effective_reasoning_mode("standard", raw)
    except ValueError:
        raise ProjectError("Original API-key diagnostic mode changed.") from None
    measured = receipt_usage_cost(test.bounds.tariff, wire.binding, receipt)
    held = maximum_liability(
        test.bounds.tariff, test.bounds.input_tokens, test.bounds.output_tokens
    )
    if measured is None or not 0 <= measured <= held <= test.maximum_cost:
        raise ProjectError("Original API-key diagnostic usage is not verified.")
    output = raw.get("output")
    if not isinstance(output, list):
        raise ProjectError("Original API-key diagnostic output is not verified.")
    messages = []
    for item in output:
        if not isinstance(item, dict):
            raise ProjectError("Original API-key diagnostic output is not verified.")
        if item.get("type") == "reasoning":
            continue
        if (
            item.get("type") != "message"
            or item.get("role") != "assistant"
            or item.get("status") != "completed"
        ):
            raise ProjectError("Original API-key diagnostic output is not verified.")
        messages.append(item)
    if len(messages) != 1:
        raise ProjectError("Original API-key diagnostic output is not verified.")
    content = messages[0].get("content")
    if (
        not isinstance(content, list)
        or len(content) != 1
        or not isinstance(content[0], dict)
        or content[0].get("type") != "output_text"
        or content[0].get("text") != "OK"
    ):
        raise ProjectError("Original API-key diagnostic output is not verified.")
    return {
        "version": 2,
        "claim_id": observation.claim_id,
        "wire_sha": wire.body_sha256,
        "wire_bytes": wire.body_bytes,
        "binding_digest": _digest(wire.binding),
        "receipt_digest": _receipt_digest(receipt),
        "terminal_reason": "completed",
        "exact_ok": True,
    }
