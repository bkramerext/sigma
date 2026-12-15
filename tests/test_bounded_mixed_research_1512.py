"""Offline ordinary mixed Session route and native allowance controls."""

import asyncio
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from sigma.inference_adapter import Limits, prepare_openai
from sigma.projects import ProjectError
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_native_session_allowance import NativeSessionAllowanceAuthority
from sigma.provider_registration import ExecutionBudget, ProviderRegistration
from sigma.provider_resolver import AdmittedRoute, AttemptRequest, RouteResolver, binding_for
from sigma.provider_router import SelectedProvider
from sigma.provider_routing import CatalogScope
from sigma.research_role_scheduler import RoleIdentity


def test_mixed_roles_use_actual_payer_without_native_bound_source(tmp_path: Path, monkeypatch):
    registration = ProviderRegistration(
        tmp_path, bounded_vertex_admission=True, managed_local_candidate=True
    )
    browser = BrowserAuthority("owner", "generation", "proof")
    primary = SelectedProvider(
        "personal",
        "chatgpt",
        "openai",
        "gpt-primary",
        "high",
        CatalogScope(
            "owner", "personal", "openai", "cloud_personal_chatgpt:account", None, None, "1", "1"
        ),
        transport_mode="chatgpt",
    )
    secondary = SelectedProvider(
        "vertex",
        "gemini",
        "vertex",
        "gemini-secondary",
        "medium",
        CatalogScope("owner", "vertex", "vertex", "principal", "billing", "global", "1", "1"),
        transport_mode="gemini",
        slot="secondary",
    )

    selected_at_dispatch = {"primary": primary, "secondary": secondary}

    async def selection(*_args, slot="primary"):
        return selected_at_dispatch[slot]

    async def registered_route(request: AttemptRequest, **_kwargs):
        return AdmittedRoute(
            binding_for(browser, selected_at_dispatch[request.slot], request), Mock()
        )

    resolver = Mock(spec=RouteResolver)
    resolver.route = AsyncMock(side_effect=registered_route)
    monkeypatch.setattr(registration, "research_selection", AsyncMock(side_effect=selection))
    monkeypatch.setattr(registration, "_resolver", lambda _browser: resolver)
    monkeypatch.setattr(registration, "_capability", lambda _route: None)

    async def check():
        assert await registration.prefer_registered_research_start(
            browser, "project", "path", "personal"
        )
        limits = Limits(60, 20000, 20000, 1024)
        budget = ExecutionBudget(10, 100000, Decimal(10), "metered", limits)
        resolve = registration.research_resolver(browser, budget)
        first = await resolve(RoleIdentity("path", "project", "run", "s", "investigator", 1, "a"))
        second = await resolve(RoleIdentity("path", "project", "run", "s", "skeptic", 1, "b"))
        assert first.native_allowance
        assert isinstance(first.authority, NativeSessionAllowanceAuthority)
        assert first.binding.funding == "personal"
        assert not second.native_allowance
        assert second.binding.funding == "google_project"
        assert first.binding.operation_id == second.binding.operation_id == "run"
        # Resolve a later investigator against its *current* configured Primary.
        # The original native attempt must retain its immutable Personal binding.
        selected_at_dispatch["primary"] = SelectedProvider(
            "vertex",
            "gemini",
            "vertex",
            "gemini-new-primary",
            "medium",
            CatalogScope("owner", "vertex", "vertex", "principal", "billing", "global", "1", "1"),
            transport_mode="gemini",
        )
        third = await resolve(RoleIdentity("path", "project", "run", "s", "investigator", 2, "c"))
        assert not third.native_allowance
        assert third.binding.model == "gemini-new-primary"
        assert third.binding.funding == "google_project"
        assert third.binding.operation_id == first.binding.operation_id == "run"
        assert first.binding.model == "gpt-primary"
        assert first.binding.funding == "personal"
        selected_at_dispatch["primary"] = primary
        payload = {
            "model": first.binding.model,
            "reasoning": {"effort": first.binding.effort},
            "store": False,
            "stream": True,
            "input": [{"role": "user", "content": "fixture"}],
        }
        with pytest.raises(ProjectError, match="Missing provider output bound"):
            prepare_openai(first.binding, payload, limits)
        native = prepare_openai(first.binding, payload, limits, native_allowance=True)
        assert native.native_allowance
        assert b"max_output_tokens" not in native.admission.body
        capped = ExecutionBudget(10, 100000, Decimal(10), "all_provider", limits)
        with pytest.raises(ProjectError, match="hard cumulative cap"):
            await registration.research_resolver(browser, capped)(
                RoleIdentity("path", "project", "run", "s", "investigator", 2, "c")
            )

    asyncio.run(check())
