"""Offline reviewed reasoning-mode compatibility tests (#1534)."""

import pytest

from sigma.reasoning_modes import (
    assert_effective_reasoning_mode,
    available_reasoning_modes,
    reasoning_options,
)


@pytest.mark.parametrize(
    ("family", "model", "transport", "verified", "expected"),
    [
        ("openai", "gpt-6.1-sol", "api_key", True, ("standard", "pro")),
        ("openai", "gpt-6-luna", "api_key", True, ("standard", "pro")),
        ("openai", "gpt-6.2-sol", "api_key", True, ("standard", "pro")),
        ("openai", "gpt-5.6", "api_key", True, ("standard", "pro")),
        ("openai", "gpt-6.3-astra", "api_key", True, ("standard",)),
        ("openai", "gpt-6.1-sol-extra", "api_key", True, ("standard",)),
        ("openai", "gpt-6.1-sol", "chatgpt", True, ("standard",)),
        ("openai", "gpt-6.1-sol", None, True, ("standard",)),
        ("openai", "gpt-6.1-sol", "api_key", False, ()),
        ("vertex", "gemini-4-neon", "api_key", True, ()),
    ],
)
def test_mode_capability_is_exact_and_transport_fenced(
    family, model, transport, verified, expected
):
    assert (
        available_reasoning_modes(
            family=family,
            model=model,
            transport_mode=transport,
            model_access_verified=verified,
        )
        == expected
    )


def test_standard_preserves_legacy_reasoning_payload():
    assert reasoning_options(
        effort="medium",
        mode="standard",
        family="openai",
        model="gpt-6.1-sol",
        transport_mode="chatgpt",
        model_access_verified=True,
    ) == {"effort": "medium"}


def test_pro_requires_exact_verified_api_key_transport():
    assert reasoning_options(
        effort="high",
        mode="pro",
        family="openai",
        model="gpt-6.1-sol",
        transport_mode="api_key",
        model_access_verified=True,
    ) == {"effort": "high", "mode": "pro"}
    for transport, verified in [("chatgpt", True), ("api_key", False), (None, True)]:
        with pytest.raises(ValueError, match="not verified"):
            reasoning_options(
                effort="high",
                mode="pro",
                family="openai",
                model="gpt-6.1-sol",
                transport_mode=transport,
                model_access_verified=verified,
            )


@pytest.mark.parametrize(
    ("requested", "response", "raises"),
    [
        ("pro", {"reasoning": {"mode": "pro", "effort": "medium"}}, False),
        ("pro", {"reasoning": {"mode": "standard"}}, True),
        ("pro", {"reasoning": {"effort": "medium"}}, True),
        ("pro", {}, True),
        ("standard", {"reasoning": {"mode": "standard"}}, False),
        ("standard", {"reasoning": {"effort": "medium"}}, False),
        ("standard", {"reasoning": {"mode": "pro"}}, True),
        ("standard", {"reasoning": {"mode": "unknown"}}, True),
    ],
)
def test_effective_mode_must_match_authorized_selection(requested, response, raises):
    if raises:
        with pytest.raises(ValueError, match="reasoning mode|Pro reasoning"):
            assert_effective_reasoning_mode(requested, response)
    else:
        assert assert_effective_reasoning_mode(requested, response) is None
