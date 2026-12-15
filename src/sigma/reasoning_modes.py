"""Fail-closed, transport-aware OpenAI Responses reasoning-mode capabilities.

The public Models API does not enumerate reasoning modes. This is a reviewed
compatibility policy, NOT proof that an individual account may execute Pro.
Per-connection provider entitlement and an authoritative response receipt must
still be checked by the live inference/admission path before Pro is effective.

Source: https://developers.openai.com/api/docs/guides/reasoning#reasoning-mode
Reviewed: 2026-12-15.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

ReasoningMode = Literal["standard", "pro"]

# Exact IDs only: do not infer Pro from a family prefix, a marketing label,
# Thinking level, a ChatGPT subscription, or the presence of a bearer token.
# These reviewed public Responses API model IDs are candidates, not proof of
# access by any SIGMA connection.
_REVIEWED_PRO_MODELS = frozenset(
    {
        "gpt-5.6",
        "gpt-6.1-sol",
        "gpt-6-luna",
        "gpt-6.2-sol",
    }
)


def available_reasoning_modes(
    *,
    family: str,
    model: str,
    transport_mode: str | None,
    model_access_verified: bool,
) -> tuple[ReasoningMode, ...]:
    """Offer Pro only for a verified model on the real Responses API transport.

    A ChatGPT Personal/Sponsored browser connection is NOT an operator
    Responses API key, even if its generated wire resembles Responses JSON.
    Gemini/Vertex and unverified connections have no OpenAI Mode control.
    """
    if family != "openai" or not model_access_verified:
        return ()
    if transport_mode != "api_key":
        return ("standard",)
    if model in _REVIEWED_PRO_MODELS:
        return ("standard", "pro")
    return ("standard",)


def reasoning_options(
    *,
    effort: str,
    mode: ReasoningMode,
    family: str,
    model: str,
    transport_mode: str | None,
    model_access_verified: bool,
) -> dict[str, str]:
    """Construct authorized reasoning options without changing legacy Standard.

    Omit the Standard mode field so existing strict wire signatures and
    historical native ChatGPT reservations remain byte-compatible.
    """
    supported = available_reasoning_modes(
        family=family,
        model=model,
        transport_mode=transport_mode,
        model_access_verified=model_access_verified,
    )
    if mode not in supported:
        raise ValueError("Reasoning mode is not verified for this connection and model.")
    if not isinstance(effort, str) or not effort.strip():
        raise ValueError("Invalid Thinking effort.")
    return {"effort": effort, **({"mode": "pro"} if mode == "pro" else {})}


def assert_effective_reasoning_mode(
    requested: ReasoningMode, response: Mapping[str, object]
) -> None:
    """Never silently report a Pro attempt as Pro without a matching receipt.

    Callers must invoke this only after the provider response is authenticated
    and parsed; a missing or mismatched Pro result is not a successful attempt.
    """
    if requested not in ("standard", "pro"):
        raise ValueError("Unknown reasoning mode.")
    reasoning = response.get("reasoning")
    actual = reasoning.get("mode") if isinstance(reasoning, dict) else None
    if requested == "pro" and actual != "pro":
        raise ValueError("Provider did not confirm Pro reasoning mode.")
    if actual not in (None, "standard", "pro"):
        raise ValueError("Provider returned an unsupported reasoning mode.")
    if requested == "standard" and actual == "pro":
        raise ValueError("Provider executed an unrequested Pro reasoning mode.")
