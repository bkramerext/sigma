"""Offline reviewed reasoning-mode compatibility tests (#1534)."""

import pytest

from sigma.inference_adapter import InferenceBinding, Limits, OpenAIMode, prepare_openai
from sigma.projects import ProjectError
from sigma.reasoning_modes import (
    ReasoningMode,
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


def binding(
    *,
    mode: ReasoningMode = "standard",
    transport: OpenAIMode | None = "api_key",
    model: str = "gpt-6.1-sol",
) -> InferenceBinding:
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
        authorization_generation="auth-generation",
        model=model,
        effort="medium",
        openai_mode=transport,
        reasoning_mode=mode,
    )


def test_pro_mode_inference_binding_rejects_native_and_unreviewed_model():
    with pytest.raises(ValueError, match="Pro reasoning requires"):
        binding(mode="pro", transport="chatgpt")
    with pytest.raises(ValueError, match="Pro reasoning requires"):
        binding(mode="pro", model="gpt-6.3-astra")
    with pytest.raises(ValueError, match="Pro reasoning requires"):
        binding(mode="pro", transport=None)


def test_pro_mode_wire_requires_explicit_mode_and_different_native_scope():
    pro = binding(mode="pro")
    std = binding()
    assert pro.native_scope() != std.native_scope()
    payload = {
        "model": pro.model,
        "store": False,
        "reasoning": {"effort": "medium", "mode": "pro"},
        "max_output_tokens": 16,
        "input": [{"role": "user", "content": "test"}],
    }
    limits = Limits(
        timeout_seconds=30,
        max_request_bytes=4096,
        max_response_bytes=4096,
        output_tokens=16,
    )
    prepared = prepare_openai(pro, payload, limits)
    assert b'"mode":"pro"' in prepared.admission.body
    with pytest.raises(ProjectError, match="reasoning mode"):
        prepare_openai(pro, {**payload, "reasoning": {"effort": "medium"}}, limits)
    with pytest.raises(ProjectError, match="reasoning mode"):
        prepare_openai(std, payload, limits)
