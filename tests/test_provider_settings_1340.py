"""Offline settings and cache boundaries; synthetic data only."""

import asyncio
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from sigma.provider_catalog_cache import CatalogCache
from sigma.provider_routing import CatalogScope
from sigma.provider_routing import ModelEvidence, ReviewedCapability, catalog_dto
from sigma.provider_settings import ProviderSettings, StaleRevision


class CacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_scope_coalescing_cancellation_and_transient_expiry(self):
        now = [0.0]
        cache = CatalogCache(ttl=300, transient_ttl=30, clock=lambda: now[0])
        key = CatalogScope("owner", "conn", "vertex", "account", "project", "global", "g", "v")
        cap = ReviewedCapability("m", "M", (("high", "High"),), True, True)
        transient = ((cap, ModelEvidence(key, "m", True, False, "temporarily_throttled")),)
        ready = ((cap, ModelEvidence(key, "m", True, True, "available")),)
        release = asyncio.Event()
        started = asyncio.Event()
        calls = 0

        async def load():
            nonlocal calls
            calls += 1
            started.set()
            await release.wait()
            return transient if calls == 1 else ready

        first = asyncio.create_task(cache.get(key, load))
        await started.wait()
        second = asyncio.create_task(cache.get(key, load))
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        release.set()
        self.assertEqual(await second, transient)
        self.assertEqual(calls, 1)
        self.assertEqual(await cache.get(key, load), transient)
        now[0] = 31
        self.assertEqual(await cache.get(key, load), ready)
        self.assertEqual(calls, 2)
        for changed in (
            replace(key, owner="other"),
            replace(key, authorization_generation="new"),
            replace(key, location="us"),
            replace(key, inference_principal="secondary"),
            replace(key, billing_project="second"),
        ):
            with self.assertRaises(ValueError):
                await cache.get(changed, load)
        self.assertEqual(calls, 7)

    async def test_invalidate_and_bounded_entries(self):
        cache = CatalogCache(max_entries=1, max_inflight=1)
        key = CatalogScope("o", "c", "openai", "a", None, None, "g", "v")
        started = asyncio.Event()

        async def blocking():
            started.set()
            await asyncio.Event().wait()

        task = asyncio.create_task(cache.get(key, blocking))
        await started.wait()
        with self.assertRaises(RuntimeError):
            await cache.get(replace(key, owner="b"), blocking)
        cache.invalidate(key)
        with self.assertRaises(asyncio.CancelledError):
            await task
        calls = 0

        async def empty():
            nonlocal calls
            calls += 1
            return ()

        await cache.get(key, empty)
        await cache.get(replace(key, owner="b"), empty)
        await cache.get(key, empty)
        self.assertEqual(calls, 3)


class SettingsTests(unittest.TestCase):
    def test_import_idempotence_owner_and_independent_cas(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.sqlite"
            store = ProviderSettings(path)
            first = store.initialize("owner", legacy_explicit_kind="chatgpt")
            self.assertEqual(first.unresolved_legacy, "chatgpt")
            self.assertEqual(
                ProviderSettings(path).initialize(
                    "owner", legacy_explicit_kind="chatgpt_sponsored"
                ),
                first,
            )
            self.assertIsNone(store.initialize("other").unresolved_legacy)
            with self.assertRaises(ValueError):
                store.select(
                    "other", expected_revision="1", connection_id="conn", verified_connections={}
                )
            selected = store.select(
                "owner",
                expected_revision=first.revision,
                connection_id="conn",
                verified_connections={"conn": "gemini"},
            )
            self.assertIsNone(selected.unresolved_legacy)
            self.assertEqual(selected.requested, "conn")
            with self.assertRaises(StaleRevision):
                store.select(
                    "owner", expected_revision="1", connection_id=None, verified_connections={}
                )
            saved = store.save_preference(
                "owner",
                "conn",
                expected_revision="0",
                model_id="m",
                thinking_id="high",
                verified_pairs=frozenset({("m", "high")}),
                verified_connections=frozenset({"conn"}),
            )
            self.assertEqual(saved.revision, "1")
            self.assertEqual(store.preference("other", "conn").revision, "0")
            with self.assertRaises(ValueError):
                store.save_preference(
                    "other",
                    "conn",
                    expected_revision="0",
                    model_id="m",
                    thinking_id="high",
                    verified_pairs=frozenset({("m", "high")}),
                    verified_connections=frozenset(),
                )
            reset = store.select(
                "owner",
                expected_revision=selected.revision,
                connection_id=None,
                verified_connections={},
            )
            self.assertIsNone(reset.requested)
            self.assertEqual(dict(reset.last_selected), {"gemini": "conn"})
            self.assertEqual(store.preference("owner", "conn"), saved)

    def test_durable_receipt_replay_conflict_and_session_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.sqlite"
            store = ProviderSettings(path)
            store.initialize("owner")
            args = dict(
                action="select",
                expected_revision="1",
                connection_id="g",
                verified_connections={"g": "gemini"},
            )
            self.assertEqual(store.operation_status("owner", "s1", "op")["status"], "unknown")
            applied = store.mutate("owner", "s1", "op", **args)
            self.assertEqual(applied["status"], "applied")
            reopened = ProviderSettings(path)
            self.assertEqual(reopened.operation_status("owner", "s1", "op"), applied)
            self.assertEqual(reopened.mutate("owner", "s1", "op", **args), applied)
            for owner, session in (("other", "s1"), ("owner", "s2")):
                self.assertEqual(reopened.operation_status(owner, session, "op")["status"], "unknown")
            with self.assertRaises(ValueError):
                reopened.mutate("owner", "s1", "op", **{**args, "connection_id": None})
            rejected = reopened.mutate("owner", "s1", "next", **args)
            self.assertEqual(rejected["error_code"], "stale_revision")
            self.assertEqual(reopened.operation_status("owner", "s1", "next"), rejected)
            self.assertEqual(reopened.initialize("owner").revision, "2")

    def test_catalog_dto_preserves_unavailable_preference(self):
        model = ReviewedCapability("m", "M", (("high", "High"),), True, True)
        scope = CatalogScope("owner", "conn", "openai", "a", None, None, "g", "v")
        evidence = ModelEvidence(scope, "m", True, False, "available")
        dto = catalog_dto(
            scope=scope,
            revision="1",
            models=((model, evidence),),
            selected_model_id="old",
            selected_thinking_id="old-effort",
            require_streaming=True,
        )
        self.assertEqual(dto["selected_model_id"], "old")
        self.assertEqual(dto["models"][0]["availability"], "advertised")
        self.assertNotIn("provider_ui_version", dto)


if __name__ == "__main__":
    unittest.main()
