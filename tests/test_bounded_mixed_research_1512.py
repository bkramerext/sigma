"""Offline controls for choosing the existing bounded mixed session scheduler."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from sigma.projects import ProjectError
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_personal_evidence import VerifiedPersonalBoundSource
from sigma.provider_registration import ProviderRegistration
from sigma.provider_resolver import RouteResolver
from sigma.provider_router import SelectedProvider
from sigma.provider_routing import CatalogScope


def test_bounded_native_primary_registered_secondary(tmp_path: Path, monkeypatch) -> None:
    source = Mock(spec=VerifiedPersonalBoundSource)
    source.verifies_scope.return_value = True
    registration = ProviderRegistration(
        tmp_path,
        bounded_vertex_admission=True,
        managed_local_candidate=True,
        personal_source=source,
    )
    browser = Mock(spec=BrowserAuthority)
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

    async def selection(*_args, slot="primary"):
        return primary if slot == "primary" else secondary

    managed = AsyncMock(side_effect=selection)
    resolver = Mock(spec=RouteResolver)
    resolver.selection = AsyncMock(side_effect=selection)
    monkeypatch.setattr(registration, "managed_launch_selection", managed)
    monkeypatch.setattr(registration, "_resolver", lambda _browser: resolver)

    def choose() -> bool:
        return asyncio.run(
            registration.prefer_registered_research_start(browser, "project", "path", "personal")
        )

    assert choose()
    source.verifies_scope.assert_called_with(primary.scope, "project", "gpt-primary", "high")
    resolver.selection.assert_any_await("project", "path")
    resolver.selection.assert_any_await("project", "path", slot="secondary")

    source.verifies_scope.return_value = False
    assert not choose()

    source.verifies_scope.return_value = True
    resolver.selection = AsyncMock(return_value=secondary)
    with pytest.raises(ProjectError, match="role selection changed"):
        choose()


def test_no_personal_bound_source_preserves_native_route(tmp_path: Path) -> None:
    registration = ProviderRegistration(
        tmp_path, bounded_vertex_admission=True, managed_local_candidate=True
    )
    browser = Mock(spec=BrowserAuthority)
    assert not asyncio.run(
        registration.prefer_registered_research_start(browser, "project", "path", "personal")
    )
