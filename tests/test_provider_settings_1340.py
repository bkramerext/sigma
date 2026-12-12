"""Offline settings and cache boundaries; synthetic data only."""

import asyncio
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from sigma.provider_catalog_cache import CatalogCache, CatalogRows
from sigma.provider_routing import CatalogScope, ModelEvidence, ReviewedCapability, catalog_dto
from sigma.provider_settings import ProviderSettings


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

        async def blocking() -> CatalogRows:
            started.set()
            await asyncio.Event().wait()
            return ()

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
            rejected = store.mutate(
                "other",
                "session",
                "foreign",
                action="select",
                expected_revision="1",
                connection_id="conn",
                verified_connections={},
            )
            self.assertEqual(rejected["status"], "rejected")
            selected = store.mutate(
                "owner",
                "session",
                "select",
                action="select",
                expected_revision=first.revision,
                connection_id="conn",
                verified_connections={"conn": "gemini"},
            )
            self.assertEqual(selected["status"], "applied")
            current = store.initialize("owner")
            self.assertIsNone(current.unresolved_legacy)
            self.assertEqual(current.requested, "conn")
            scope = CatalogScope("owner", "conn", "vertex", "a", "p", "global", "g", "v")
            cap = ReviewedCapability("m", "M", (("high", "High"),), True, True)
            evidence = ModelEvidence(scope, "m", True, True, "available")
            pref = {
                "action": "preference",
                "expected_revision": "0",
                "connection_id": "conn",
                "model_id": "m",
                "thinking_id": "high",
                "verified_connections": {"conn": "gemini"},
                "current_scope": scope,
                "capability": cap,
                "evidence": evidence,
            }
            saved = store.mutate("owner", "session", "pref", **pref)
            self.assertEqual(saved["revision"], "1")
            self.assertEqual(store.preference("other", "conn").revision, "0")
            rejected = store.mutate("other", "session", "pref", **pref)
            self.assertEqual(rejected["status"], "rejected")
            reset = store.mutate(
                "owner",
                "session",
                "reset",
                action="select",
                expected_revision=current.revision,
                connection_id=None,
                verified_connections={},
            )
            self.assertEqual(reset["status"], "applied")
            current = store.initialize("owner")
            self.assertIsNone(current.requested)
            self.assertEqual(dict(current.last_selected), {"gemini": "conn"})
            self.assertEqual(store.preference("owner", "conn").revision, "1")

    def test_browse_only_retains_selection_and_fences_dispatch(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.sqlite"
            store = ProviderSettings(path, explicit_only=True)
            initial = store.initialize("owner")
            selected = store.mutate(
                "owner",
                "session",
                "select",
                action="select",
                expected_revision=initial.revision,
                connection_id="g",
                verified_connections={"g": "gemini"},
            )
            scope = CatalogScope("owner", "g", "vertex", "a", "p", "global", "generation", "v")
            cap = ReviewedCapability("m", "M", (("high", "High"),), True, True)
            preference = store.mutate(
                "owner",
                "session",
                "pref",
                action="preference",
                expected_revision="0",
                connection_id="g",
                model_id="m",
                thinking_id="high",
                verified_connections={"g": "gemini"},
                current_scope=scope,
                capability=cap,
                evidence=ModelEvidence(scope, "m", True, True, "available"),
            )
            self.assertEqual(preference["status"], "applied")
            with store.dispatch_fence("owner", "g", selected["revision"], "1", "m", "high"):
                pass
            disabled = store.mutate(
                "owner",
                "session",
                "browse",
                action="select",
                expected_revision=selected["revision"],
                connection_id=None,
                verified_connections={},
                model_selection_enabled=False,
            )
            self.assertEqual(disabled["status"], "applied")
            reopened = ProviderSettings(path, explicit_only=True)
            saved = reopened.initialize("owner")
            self.assertFalse(saved.model_selection_enabled)
            self.assertEqual(saved.requested, "g")
            self.assertEqual(dict(saved.last_selected), {"gemini": "g"})
            self.assertEqual(reopened.operation_status("owner", "session", "browse"), disabled)
            for revision in (selected["revision"], saved.revision):
                with (
                    self.assertRaises(ValueError),
                    reopened.dispatch_fence("owner", "g", revision, "1", "m", "high"),
                ):
                    self.fail("Browse-only state admitted dispatch")
            rejected = reopened.mutate(
                "owner",
                "session",
                "auto",
                action="select",
                expected_revision=saved.revision,
                connection_id=None,
                verified_connections={},
            )
            self.assertEqual(rejected["status"], "rejected")
            self.assertFalse(reopened.initialize("owner").model_selection_enabled)
            resumed = reopened.mutate(
                "owner",
                "session",
                "resume",
                action="select",
                expected_revision=saved.revision,
                connection_id="g",
                verified_connections={"g": "gemini"},
            )
            self.assertEqual(resumed["status"], "applied")
            self.assertTrue(reopened.initialize("owner").model_selection_enabled)
            self.assertEqual(reopened.preference("owner", "g").revision, "1")
            with reopened.dispatch_fence("owner", "g", resumed["revision"], "1", "m", "high"):
                pass

    def test_preference_rejects_foreign_catalog_or_generation(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ProviderSettings(Path(directory) / "settings.sqlite")
            scope = CatalogScope("owner", "conn", "vertex", "a", "p", "global", "g", "v")
            cap = ReviewedCapability("m", "M", (("high", "High"),), True, True)
            evidence = ModelEvidence(scope, "m", True, True, "available")
            for i, wrong in enumerate(
                (
                    replace(scope, owner="foreign"),
                    replace(scope, connection_id="another"),
                    replace(scope, authorization_generation="new"),
                    replace(scope, billing_project="another"),
                )
            ):
                receipt = store.mutate(
                    "owner",
                    "session",
                    f"operation-{i}",
                    action="preference",
                    expected_revision="0",
                    connection_id="conn",
                    model_id="m",
                    thinking_id="high",
                    verified_connections={"conn": "gemini"},
                    current_scope=scope,
                    capability=cap,
                    evidence=replace(evidence, scope=wrong),
                )
                self.assertEqual(receipt["status"], "rejected")
            self.assertEqual(store.preference("owner", "conn").revision, "0")

    def test_reject_foreign_database_and_migrate_v1(self):
        with tempfile.TemporaryDirectory() as directory:
            foreign = Path(directory) / "foreign.sqlite"
            with sqlite3.connect(foreign) as db:
                db.execute("CREATE TABLE existing_cloud_state (owner TEXT)")
                db.execute("PRAGMA user_version = 1")
            with self.assertRaises(ValueError):
                ProviderSettings(foreign)
            with sqlite3.connect(foreign) as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
                self.assertEqual(db.execute("PRAGMA application_id").fetchone()[0], 0)
            old = Path(directory) / "old.sqlite"
            with sqlite3.connect(old) as db:
                db.execute(
                    "CREATE TABLE provider_selection (owner TEXT PRIMARY KEY, "
                    "revision INTEGER, requested TEXT, unresolved_legacy TEXT, last_selected TEXT)"
                )
                db.execute(
                    "CREATE TABLE provider_preferences (owner TEXT, connection_id TEXT, "
                    "revision INTEGER, model_id TEXT, thinking_id TEXT, "
                    "PRIMARY KEY(owner,connection_id))"
                )
                db.execute("INSERT INTO provider_selection VALUES ('o',2,'g',NULL,'{}')")
                db.execute("INSERT INTO provider_preferences VALUES ('o','g',3,'m','high')")
                db.execute("PRAGMA user_version = 1")
            store = ProviderSettings(old)
            self.assertEqual(store.initialize("o").requested, "g")
            self.assertEqual(store.preference("o", "g").revision, "3")
            self.assertEqual(ProviderSettings(old).initialize("o").revision, "2")

    def test_durable_receipt_replay_conflict_and_session_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.sqlite"
            store = ProviderSettings(path)
            store.initialize("owner")
            args = {
                "action": "select",
                "expected_revision": "1",
                "connection_id": "g",
                "verified_connections": {"g": "gemini"},
            }
            self.assertEqual(store.operation_status("owner", "s1", "op")["status"], "unknown")
            applied = store.mutate("owner", "s1", "op", **args)
            self.assertEqual(applied["status"], "applied")
            reopened = ProviderSettings(path)
            self.assertEqual(reopened.operation_status("owner", "s1", "op"), applied)
            self.assertEqual(reopened.mutate("owner", "s1", "op", **args), applied)
            for owner, session in (("other", "s1"), ("owner", "s2")):
                self.assertEqual(
                    reopened.operation_status(owner, session, "op")["status"], "unknown"
                )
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
