"""Actual FastAPI HTTP tests for the inactive generic provider router."""

import tempfile
import unittest
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from sigma import cloud_auth
from sigma.provider_pmt import PMTSlot
from sigma.provider_router import (
    ProviderSnapshot,
    SelectedTransportMode,
    VerifiedSession,
    make_provider_router,
    read_selection,
)
from sigma.provider_routing import CatalogScope, ConnectionOption, ModelEvidence, ReviewedCapability
from sigma.provider_settings import ProviderSettings


class RouterTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = ProviderSettings(Path(directory.name) / "settings.sqlite")
        self.owner = "owner"
        self.epoch = "session-1"
        self.authenticated = True
        self.stale_scope = False
        self.inventory_complete = True
        self.catalog_current = True
        self.scope = CatalogScope("owner", "gemini", "vertex", "a", "project", "global", "g", "v")
        self.cap = ReviewedCapability("m", "M", (("high", "High"),), True, True)
        self.evidence = ModelEvidence(self.scope, "m", True, True, "available")

        def principal(*_args):
            return SimpleNamespace(subject=self.owner) if self.authenticated else None

        mocks = {
            "config": lambda: SimpleNamespace(origin="https://sigma.test"),
            "_raw_session": lambda *_: "fixture-cookie" if self.authenticated else None,
            "verified_provider_session_generation": lambda *_: (
                self.epoch if self.authenticated else None
            ),
            "resolve_session": principal,
            "current_principal": principal,
        }
        for key, value in mocks.items():
            mock = patch.object(cloud_auth, key, value, create=True)
            mock.start()
            self.addCleanup(mock.stop)

        @asynccontextmanager
        async def fence(session, connection_id):
            scope = replace(self.scope, owner=session.owner) if connection_id else None
            evidence = (
                self.evidence
                if self.stale_scope or scope is None
                else replace(self.evidence, scope=scope)
            )
            yield ProviderSnapshot(
                session.owner,
                session.generation,
                (
                    ConnectionOption(
                        session.owner, "gemini", "gemini", "available", True, project_id="project"
                    ),
                    ConnectionOption(
                        session.owner, "sponsor", "chatgpt_sponsored", "available", True
                    ),
                ),
                False,
                False,
                None,
                scope,
                ((self.cap, evidence),) if scope else (),
                "gemini" if scope else None,
                catalog_current=lambda: self.catalog_current,
                inventory_complete=self.inventory_complete,
                connection_scopes=(replace(self.scope, owner=session.owner),),
            )

        app = FastAPI()
        app.include_router(make_provider_router(self.store, fence))
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.headers = {"Origin": "https://sigma.test"}
        self.prefix = "/api/ai/providers"

    def test_inventory_select_receipt_replay_and_cas(self):
        inventory = self.client.get(self.prefix).json()
        self.assertEqual(inventory["effective_connection_id"], "gemini")
        self.assertNotIn("provider_ui_version", inventory)
        body = {
            "operation_id": str(uuid4()),
            "expected_revision": inventory["revision"],
            "connection_id": "gemini",
        }
        url = self.prefix + "/select"
        response = self.client.post(url, json=body, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "applied")
        receipt_url = self.prefix + "/operations/" + body["operation_id"]
        self.assertEqual(self.client.get(receipt_url).json(), response.json())
        self.assertEqual(
            self.client.post(url, json=body, headers=self.headers).json(), response.json()
        )
        changed = {**body, "operation_id": str(uuid4()), "connection_id": None}
        stale = self.client.post(url, json=changed, headers=self.headers)
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()["status"], "rejected")
        self.epoch = "session-2"
        self.assertEqual(self.client.get(receipt_url).json()["status"], "unknown")
        self.epoch = "session-1"
        self.owner = "foreign"
        self.assertEqual(self.client.get(receipt_url).json()["status"], "unknown")

    def test_preference_exact_scope_and_same_origin(self):
        models = self.client.get(self.prefix + "/gemini/models").json()
        self.assertEqual(models["models"][0]["availability"], "available")
        url = self.prefix + "/gemini/preferences"
        body = {
            "operation_id": str(uuid4()),
            "expected_revision": models["revision"],
            "model_id": "m",
            "thinking_id": "high",
        }
        self.assertEqual(self.client.put(url, json=body).status_code, 403)
        result = self.client.put(url, json=body, headers=self.headers)
        self.assertEqual(result.json()["status"], "applied")
        self.scope = replace(self.scope, authorization_generation="new")
        self.stale_scope = True
        # Server contract error fails closed, never writes a wrong-generation pair.
        with self.assertRaises(ValueError):
            self.client.put(
                url,
                json={**body, "operation_id": str(uuid4()), "expected_revision": "1"},
                headers=self.headers,
            )
        self.assertEqual(self.store.preference(self.owner, "gemini").revision, "1")

    def test_receipt_capacity_preserves_existing_receipt(self):
        import sigma.provider_settings as settings

        url = self.prefix + "/select"
        revision = self.client.get(self.prefix).json()["revision"]
        body = {
            "operation_id": str(uuid4()),
            "expected_revision": revision,
            "connection_id": "gemini",
        }
        with patch.object(settings, "_MAX_OWNER_RECEIPTS", 1):
            first = self.client.post(url, json=body, headers=self.headers)
            self.assertEqual(first.json()["status"], "applied")
            next_body = {**body, "operation_id": str(uuid4()), "expected_revision": "2"}
            self.assertEqual(
                self.client.post(url, json=next_body, headers=self.headers).status_code, 503
            )
            self.assertEqual(
                self.client.post(url, json=body, headers=self.headers).json(), first.json()
            )

    def test_inventory_promotes_usable_secondary_when_primary_unavailable(self):
        self.store.initialize(self.owner)
        with self.store._write() as db:
            db.execute(
                "UPDATE provider_selection SET requested=?,secondary_requested=? WHERE owner=?",
                ("sponsor", "gemini", self.owner),
            )
            db.execute(
                "INSERT INTO provider_secondary_preferences "
                "(owner,connection_id,revision,model_id,thinking_id) VALUES (?,?,?,?,?)",
                (self.owner, "gemini", 1, "m", "high"),
            )
        response = self.client.get(self.prefix)
        self.assertEqual(response.status_code, 200)
        result = response.json()
        self.assertEqual(result["requested_connection_id"], "gemini")
        self.assertEqual(result["effective_connection_id"], "gemini")
        self.assertEqual(result["secondary"]["configured"], False)
        self.assertEqual(result["secondary"]["requested_connection_id"], None)
        pair = self.store.preference(self.owner, "gemini")
        self.assertEqual((pair.model_id, pair.thinking_id), ("m", "high"))
        revision = self.store.selection(self.owner).revision
        self.assertEqual(self.client.get(self.prefix).status_code, 200)
        self.assertEqual(self.store.selection(self.owner).revision, revision)

    def test_inventory_does_not_promote_on_incomplete_or_stale_evidence(self):
        self.store.initialize(self.owner)
        with self.store._write() as db:
            db.execute(
                "UPDATE provider_selection SET requested=?,secondary_requested=? WHERE owner=?",
                ("sponsor", "gemini", self.owner),
            )
            db.execute(
                "INSERT INTO provider_secondary_preferences "
                "(owner,connection_id,revision,model_id,thinking_id) VALUES (?,?,?,?,?)",
                (self.owner, "gemini", 1, "m", "high"),
            )
        for incomplete, stale in ((True, False), (False, True)):
            self.inventory_complete = not incomplete
            self.catalog_current = not stale
            response = self.client.get(self.prefix)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(self.store.selection(self.owner).requested, "sponsor")
            self.assertEqual(self.store.selection(self.owner, slot="secondary").requested, "gemini")
            self.assertEqual(self.store.selection(self.owner).revision, "1")
        self.catalog_current = True
        self.scope = replace(self.scope, billing_project="different-project")
        self.assertEqual(self.client.get(self.prefix).status_code, 200)
        self.assertEqual(self.store.selection(self.owner).requested, "sponsor")

    def test_inventory_promotion_cas_uses_exact_verified_preference_revision(self):
        self.store.initialize(self.owner)
        with self.store._write() as db:
            db.execute(
                "UPDATE provider_selection SET requested=?,secondary_requested=? WHERE owner=?",
                ("sponsor", "gemini", self.owner),
            )
            db.execute(
                "INSERT INTO provider_secondary_preferences "
                "(owner,connection_id,revision,model_id,thinking_id) VALUES (?,?,?,?,?)",
                (self.owner, "gemini", 1, "m", "high"),
            )
        original = self.store.preference

        def change_after_read(owner, connection_id, *, slot: PMTSlot = "primary"):
            pref = original(owner, connection_id, slot=slot)
            if slot == "secondary" and pref.revision == "1":
                with self.store._write() as db:
                    db.execute(
                        "UPDATE provider_secondary_preferences SET model_id=?,revision=2 "
                        "WHERE owner=? AND connection_id=?",
                        ("unverified-model", owner, connection_id),
                    )
            return pref

        with patch.object(self.store, "preference", side_effect=change_after_read):
            self.assertEqual(self.client.get(self.prefix).status_code, 200)
        self.assertEqual(self.store.selection(self.owner).requested, "sponsor")
        self.assertEqual(self.store.selection(self.owner).revision, "1")
        self.assertEqual(
            self.store.preference(self.owner, "gemini", slot="secondary").revision, "2"
        )

    def test_inventory_preserves_verified_pro_and_rejects_unknown_mode_evidence(self):
        self.store.initialize(self.owner)
        with self.store._write() as db:
            db.execute(
                "UPDATE provider_selection SET requested=?,secondary_requested=? WHERE owner=?",
                ("gemini", "sponsor", self.owner),
            )
            db.execute(
                "INSERT INTO provider_secondary_preferences "
                "(owner,connection_id,revision,model_id,thinking_id,mode_id) VALUES (?,?,?,?,?,?)",
                (self.owner, "sponsor", 1, "gpt-6.1-sol", "high", "pro"),
            )
        scope = CatalogScope(
            self.owner, "sponsor", "openai", "payer", None, None, "generation", "reviewed"
        )
        cap = ReviewedCapability("gpt-6.1-sol", "Sol", (("high", "High"),), True, True)
        transport: SelectedTransportMode = "chatgpt"
        verified = True
        current = True

        @asynccontextmanager
        async def fence(session, connection_id):
            yield ProviderSnapshot(
                session.owner,
                session.generation,
                (
                    ConnectionOption(session.owner, "gemini", "gemini", "unavailable", True),
                    ConnectionOption(
                        session.owner, "sponsor", "chatgpt_sponsored", "available", True
                    ),
                ),
                True,
                False,
                None,
                scope if connection_id else None,
                ((cap, ModelEvidence(scope, cap.model_id, True, verified, "available")),)
                if connection_id
                else (),
                transport if connection_id else None,
                catalog_current=lambda: current,
                connection_scopes=(scope,),
            )

        app = FastAPI()
        app.include_router(make_provider_router(self.store, fence))
        with TestClient(app) as client:
            scenarios: tuple[tuple[SelectedTransportMode, bool, bool], ...] = (
                ("chatgpt", True, True),
                ("api_key", False, True),
                ("api_key", True, False),
            )
            for transport, verified, current in scenarios:
                with self.subTest(transport=transport, verified=verified, current=current):
                    self.assertEqual(client.get(self.prefix).status_code, 200)
                    self.assertEqual(self.store.selection(self.owner).requested, "gemini")
                    self.assertEqual(self.store.selection(self.owner).revision, "1")
                    pair = self.store.preference(self.owner, "sponsor", slot="secondary")
                    self.assertEqual(pair.mode_id, "pro")
            transport, verified, current = "api_key", True, True
            response = client.get(self.prefix)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["requested_connection_id"], "sponsor")
            self.assertFalse(response.json()["secondary"]["configured"])
            pair = self.store.preference(self.owner, "sponsor")
            self.assertEqual(
                (pair.model_id, pair.thinking_id, pair.mode_id), ("gpt-6.1-sol", "high", "pro")
            )
            self.assertEqual(self.store.selection(self.owner).revision, "2")

    def test_inventory_does_not_promote_unverified_secondary(self):
        self.store.initialize(self.owner)
        with self.store._write() as db:
            db.execute(
                "UPDATE provider_selection SET requested=?,secondary_requested=? WHERE owner=?",
                ("sponsor", "gemini", self.owner),
            )
            db.execute(
                "INSERT INTO provider_secondary_preferences "
                "(owner,connection_id,revision,model_id,thinking_id) VALUES (?,?,?,?,?)",
                (self.owner, "gemini", 1, "unreviewed-model", "high"),
            )
        result = self.client.get(self.prefix).json()
        self.assertIsNone(result["effective_connection_id"])
        self.assertEqual(result["secondary"]["requested_connection_id"], "gemini")
        self.assertEqual(self.store.selection(self.owner).revision, "1")

    def test_inventory_promotes_same_connection_only_when_primary_model_invalid(self):
        self.store.initialize(self.owner)
        with self.store._write() as db:
            db.execute(
                "UPDATE provider_selection SET requested=?,secondary_requested=? WHERE owner=?",
                ("gemini", "gemini", self.owner),
            )
            db.execute(
                "INSERT INTO provider_preferences "
                "(owner,connection_id,revision,model_id,thinking_id) VALUES (?,?,?,?,?)",
                (self.owner, "gemini", 1, "m", "high"),
            )
            db.execute(
                "INSERT INTO provider_secondary_preferences "
                "(owner,connection_id,revision,model_id,thinking_id) VALUES (?,?,?,?,?)",
                (self.owner, "gemini", 1, "m", "high"),
            )
        before = self.store.selection(self.owner).revision
        result = self.client.get(self.prefix).json()
        self.assertTrue(result["secondary"]["configured"])
        self.assertEqual(self.store.selection(self.owner).revision, before)

        with self.store._write() as db:
            db.execute(
                "UPDATE provider_preferences SET model_id=? WHERE owner=?",
                ("stale-model", self.owner),
            )
        result = self.client.get(self.prefix).json()
        self.assertEqual(result["requested_connection_id"], "gemini")
        self.assertFalse(result["secondary"]["configured"])
        self.assertEqual(self.store.preference(self.owner, "gemini").model_id, "m")

    def test_auth_and_unavailable_connection(self):
        self.authenticated = False
        self.assertEqual(self.client.get(self.prefix).status_code, 401)
        self.authenticated = True
        body = {
            "operation_id": str(uuid4()),
            "expected_revision": self.client.get(self.prefix).json()["revision"],
            "connection_id": "sponsor",
        }
        response = self.client.post(self.prefix + "/select", json=body, headers=self.headers)
        self.assertEqual(response.json()["status"], "rejected")
        self.assertEqual(response.json()["error_code"], "connection_unavailable")


class SelectionReadTests(unittest.IsolatedAsyncioTestCase):
    async def test_preferred_pro_fences_effective_mode_without_overwriting_saved_intent(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ProviderSettings(Path(directory) / "settings.sqlite", explicit_only=True)
            session = VerifiedSession("owner", "generation")
            option = ConnectionOption("owner", "sponsor", "chatgpt_sponsored", "available", True)
            scope = CatalogScope("owner", "sponsor", "openai", "payer", None, None, "g", "reviewed")
            capability = ReviewedCapability("gpt-6.1-sol", "Sol", (("high", "High"),), True, True)
            evidence = ModelEvidence(scope, capability.model_id, True, True, "available")
            store.initialize(session.owner)
            store.mutate(
                session.owner,
                session.generation,
                str(uuid4()),
                action="select",
                expected_revision="1",
                connection_id="sponsor",
                verified_connections={"sponsor": "chatgpt_sponsored"},
            )
            transport: SelectedTransportMode = "chatgpt"

            def save(preferred: bool):
                return store.mutate(
                    session.owner,
                    session.generation,
                    str(uuid4()),
                    action="preference",
                    expected_revision=store.preference(session.owner, "sponsor").revision,
                    expected_selection_revision=store.selection(session.owner).revision,
                    connection_id="sponsor",
                    verified_connections={"sponsor": "chatgpt_sponsored"},
                    model_id=capability.model_id,
                    thinking_id="high",
                    current_scope=scope,
                    capability=capability,
                    evidence=evidence,
                    prefer_pro=preferred,
                    transport_mode=transport,
                )

            @asynccontextmanager
            async def fence(verified, connection_id):
                yield ProviderSnapshot(
                    verified.owner,
                    verified.generation,
                    (option,),
                    True,
                    False,
                    None,
                    scope if connection_id else None,
                    ((capability, evidence),) if connection_id else (),
                    transport if connection_id else None,
                    catalog_current=lambda: True,
                    connection_scopes=(scope,),
                )

            self.assertEqual(save(True)["status"], "applied")
            native = await read_selection(store, fence, session)
            self.assertEqual(native.reasoning_mode, "standard")
            with native.dispatch_fence(store, session.owner):
                pass
            transport = "api_key"
            supported = await read_selection(store, fence, session)
            self.assertEqual(supported.reasoning_mode, "pro")
            self.assertTrue(store.preference(session.owner, "sponsor").prefer_pro)
            with supported.dispatch_fence(store, session.owner):
                pass
            self.assertEqual(save(False)["status"], "applied")
            with self.assertRaises(ValueError), supported.dispatch_fence(store, session.owner):
                self.fail("Stale Pro attempt was accepted.")
            standard = await read_selection(store, fence, session)
            self.assertEqual(standard.reasoning_mode, "standard")

    async def test_rejects_new_selection_revision_even_for_same_connection(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ProviderSettings(Path(directory) / "settings.sqlite")
            session = VerifiedSession("owner", "generation")
            option = ConnectionOption("owner", "gemini", "gemini", "available", True)
            scope = CatalogScope("owner", "gemini", "vertex", "a", "project", "global", "g", "v")

            @asynccontextmanager
            async def fence(verified, connection_id):
                if connection_id:
                    store.mutate(
                        verified.owner,
                        verified.generation,
                        str(uuid4()),
                        action="select",
                        expected_revision="1",
                        connection_id=connection_id,
                        verified_connections={"gemini": "gemini"},
                    )
                yield ProviderSnapshot(
                    verified.owner,
                    verified.generation,
                    (option,),
                    False,
                    False,
                    None,
                    scope if connection_id else None,
                    (),
                )

            with self.assertRaisesRegex(ValueError, "Provider selection changed"):
                await read_selection(store, fence, session)
            self.assertEqual(store.initialize(session.owner).revision, "2")


if __name__ == "__main__":
    unittest.main()
