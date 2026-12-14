"""Offline regression for exact auxiliary catalog evidence at dispatch."""

import asyncio
from contextlib import contextmanager
from typing import cast

import pytest

from sigma.provider_catalog_cache import CatalogCache, CatalogRows
from sigma.provider_router import SelectedProvider
from sigma.provider_routing import CatalogScope, ModelEvidence, ReviewedCapability
from sigma.provider_settings import ProviderSettings


def test_auxiliary_catalog_replacement_expiry_and_missing_proof() -> None:
    scope = CatalogScope("owner", "connection", "openai", "principal", None, None, "1", "1")
    now = [0.0]
    cache = CatalogCache(clock=lambda: now[0])
    capability = ReviewedCapability("gpt-test", "Test", (("medium", "Medium"),), True, True)

    async def load() -> CatalogRows:
        return ((capability, ModelEvidence(scope, capability.model_id, True, True, "available")),)

    class Store:
        @contextmanager
        def dispatch_fence(self, *_args, **_kwargs):
            yield

    store = cast(ProviderSettings, Store())

    async def run() -> None:
        rows = await cache.get(scope, load)
        selected = SelectedProvider(
            "connection",
            "chatgpt",
            "openai",
            "gpt-test",
            "medium",
            scope,
            task="eli5",
            configured_model="gpt-original",
            configured_effort="high",
            catalog_current=lambda: cache.is_current(scope, rows),
        )
        with selected.dispatch_fence(store, "owner"):
            assert selected.preference_pair == ("gpt-original", "high")
        cache.invalidate(scope)
        with (
            pytest.raises(ValueError, match="auxiliary model evidence"),
            selected.dispatch_fence(store, "owner"),
        ):
            pytest.fail("Invalidated evidence admitted.")
        fresh = await cache.get(scope, load)
        assert fresh == rows and fresh is not rows
        assert not cache.is_current(scope, rows)
        assert cache.is_current(scope, fresh)
        now[0] = 300.0
        assert not cache.is_current(scope, fresh)
        missing = SelectedProvider(
            "connection", "chatgpt", "openai", "gpt-test", "medium", scope, task="eli5"
        )
        with (
            pytest.raises(ValueError, match="auxiliary model evidence"),
            missing.dispatch_fence(store, "owner"),
        ):
            pytest.fail("Missing evidence admitted.")

    asyncio.run(run())
