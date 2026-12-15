"""Frozen reasoning Mode binding and historical evidence compatibility."""

import hashlib
import json
from dataclasses import replace
from decimal import Decimal

import pytest

from sigma.inference_adapter import InferenceBinding
from sigma.projects import ProjectError
from sigma.provider_admission import _binding_json, _digest
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_resolver import AttemptRequest, binding_for
from sigma.provider_router import SelectedProvider
from sigma.provider_routing import CatalogScope


def _selected() -> SelectedProvider:
    return SelectedProvider(
        "sponsor",
        "chatgpt_sponsored",
        "openai",
        "gpt-6.1-sol",
        "high",
        CatalogScope("owner", "sponsor", "openai", "payer", None, None, "grant", "reviewed"),
        "11",
        "7",
        "api_key",
        reasoning_mode="pro",
        catalog_current=lambda: True,
    )


def _request() -> AttemptRequest:
    return AttemptRequest(
        "project",
        "path",
        "job",
        "operation",
        3,
        1000,
        Decimal("1"),
        "metered",
        attempt_id="attempt",
    )


def test_binding_preserves_exact_selected_scope_and_mode():
    selected = _selected()
    browser = BrowserAuthority("owner", "session", "proof")
    binding = binding_for(browser, selected, _request())
    assert (
        binding.owner,
        binding.project,
        binding.operation_id,
        binding.attempt_id,
        binding.connection_id,
        binding.inference_principal,
        binding.authorization_generation,
        binding.family,
        binding.kind,
        binding.funding,
        binding.model,
        binding.effort,
        binding.openai_mode,
        binding.reasoning_mode,
    ) == (
        "owner",
        "project",
        "operation",
        "attempt",
        "sponsor",
        "payer",
        "grant",
        "openai",
        "chatgpt_sponsored",
        "sponsored",
        "gpt-6.1-sol",
        "high",
        "api_key",
        "pro",
    )
    with pytest.raises(ProjectError, match="scope changed"):
        binding_for(browser, replace(selected, connection_id="other"), _request())
    with pytest.raises(ProjectError, match="scope changed"):
        binding_for(BrowserAuthority("other", "session", "proof"), selected, _request())


def test_pro_requires_explicit_transport_and_fresh_catalog_evidence():
    selected = _selected()
    browser = BrowserAuthority("owner", "session", "proof")
    for unavailable in (
        replace(selected, transport_mode=None),
        replace(selected, transport_mode="chatgpt"),
        replace(selected, catalog_current=None),
        replace(selected, catalog_current=lambda: False),
        replace(selected, kind="chatgpt", transport_mode="chatgpt"),
    ):
        with pytest.raises(ProjectError, match="verified Sponsored API-key"):
            binding_for(browser, unavailable, _request())


def test_standard_original_binding_json_and_digest_remain_byte_identical():
    browser = BrowserAuthority("owner", "session", "proof")
    selected = _selected()
    legacy = {
        "owner": "owner",
        "project": "project",
        "operation_id": "operation",
        "attempt_id": "attempt",
        "connection_id": "sponsor",
        "family": "openai",
        "kind": "chatgpt_sponsored",
        "funding": "sponsored",
        "inference_principal": "payer",
        "billing_project": None,
        "location": None,
        "authorization_generation": "grant",
        "model": "gpt-6.1-sol",
        "effort": "high",
        "openai_mode": "api_key",
    }
    original = json.dumps(legacy, sort_keys=True, separators=(",", ":"))
    standard = binding_for(browser, replace(selected, reasoning_mode="standard"), _request())
    assert _binding_json(standard) == original
    assert _binding_json(InferenceBinding(**json.loads(original))) == original
    assert _digest(standard) == hashlib.sha256(original.encode()).hexdigest()
    pro = binding_for(browser, selected, _request())
    assert json.loads(_binding_json(pro)) == {**legacy, "reasoning_mode": "pro"}
    assert _digest(pro) != _digest(standard)
    assert InferenceBinding(**json.loads(_binding_json(pro))) == pro

    # A detached historical binding without an explicit transport remains
    # Standard. Missing credential evidence is not converted into API-key proof.
    legacy.pop("openai_mode")
    detached = binding_for(
        browser, replace(selected, reasoning_mode="standard", transport_mode=None), _request()
    )
    assert _binding_json(detached) == json.dumps(legacy, sort_keys=True, separators=(",", ":"))


def test_role_swap_freezes_the_new_selection_without_rewriting_old_binding():
    browser = BrowserAuthority("owner", "session", "proof")
    primary = replace(_selected(), reasoning_mode="standard")
    secondary = replace(_selected(), slot="secondary")
    before_primary = binding_for(browser, primary, _request())
    before_secondary = binding_for(
        browser, secondary, replace(_request(), slot="secondary", attempt_id="secondary")
    )
    swapped_primary = replace(secondary, slot="primary", selection_revision="12")
    swapped_secondary = replace(primary, slot="secondary", selection_revision="12")
    after_primary = binding_for(browser, swapped_primary, _request())
    after_secondary = binding_for(
        browser, swapped_secondary, replace(_request(), slot="secondary", attempt_id="secondary")
    )
    assert (before_primary.reasoning_mode, before_secondary.reasoning_mode) == ("standard", "pro")
    assert (after_primary.reasoning_mode, after_secondary.reasoning_mode) == ("pro", "standard")
    assert _digest(before_primary) != _digest(after_primary)
    assert _digest(before_secondary) != _digest(after_secondary)
