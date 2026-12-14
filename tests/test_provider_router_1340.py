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
from sigma.provider_router import (
    ProviderSnapshot,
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
                    ConnectionOption(session.owner, "gemini", "gemini", "available", True),
                    ConnectionOption(
                        session.owner, "sponsor", "chatgpt_sponsored", "available", True
                    ),
                ),
                False,
                False,
                None,
                scope,
                ((self.cap, evidence),) if scope else (),
            )

        app = FastAPI()
        app.include_router(make_provider_router(self.store, fence))
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.headers = {"Origin": "https://sigma.test"}
        self.prefix = "/api/ai/providers"

    def test_absent_secondary_swap_rejected_without_receipt(self):
        before = self.client.get(self.prefix).json()
        operation_id = str(uuid4())
        response = self.client.post(
            self.prefix + "/swap",
            headers=self.headers,
            json={
                "operation_id": operation_id,
                "expected_revision": before["revision"],
                "primary_connection_id": "gemini",
                "secondary_connection_id": "gemini",
                "primary_preference_revision": "0",
                "secondary_preference_revision": "0",
            },
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"], "Secondary is unconfigured.")
        self.assertEqual(self.client.get(self.prefix).json(), before)
        self.assertEqual(
            self.store.operation_status(self.owner, self.epoch, operation_id)["status"], "unknown"
        )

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
