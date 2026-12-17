"""Signed-in saved-PMT model-test route regression, isolated upstream fixtures."""

import hashlib
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
import test_provider_sponsored_route_1340 as sponsored_fixture
from fastapi import FastAPI

from sigma import (
    ai_store,
    chatgpt_auth,
    cloud_auth,
    cloud_personal,
    cloud_workspaces,
    openai_connection,
)
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_model_test import _explicit_selection
from sigma.provider_openai_authority import context_scope
from sigma.provider_registration import ProviderRegistration
from sigma.provider_settings import PMTSlot, ProviderSettings


class SavedModelTestHTTP(unittest.IsolatedAsyncioTestCase):
    owner: str
    raw: str
    connection: str
    browser: BrowserAuthority
    registration: ProviderRegistration
    store: ProviderSettings

    asyncSetUp = sponsored_fixture.SponsoredRouteTests.asyncSetUp

    async def prepare_saved_slots(self):
        workspace = cloud_workspaces.current()
        assert workspace is not None
        async with ai_store.transaction_at(
            ai_store.personal_directory_for_subject(self.owner)
        ) as state:
            state["mode"] = "chatgpt"
            state["active"] = "fixture-account"
            state["accounts"]["fixture-account"] = {
                "access_token": "fixture-personal-token",
                "expires_at": time.time() + 3600,
                "scopes": sorted(chatgpt_auth.PLAN_SCOPES),
                "email": "fixture@example.invalid",
            }
        context = await cloud_personal.auth_context(workspace.subject_hash)
        personal = context_scope(self.browser, "chatgpt", context)
        cache_key = hashlib.sha256(b"chatgptfixture-personal-token").hexdigest()
        cache = patch.dict(
            openai_connection._credential_states,
            {
                cache_key: openai_connection._CredentialState(
                    result={"status": "connected", "checked_at": "fixture", "ttl_seconds": 300},
                    checked_at=time.monotonic(),
                    known={"gpt-6.1-sol"},
                    last_verified_at=time.monotonic(),
                )
            },
        )
        cache.start()
        self.addCleanup(cache.stop)
        self.registration = ProviderRegistration(
            self.store._path.parent,
            bounded_vertex_admission=True,
            managed_local_candidate=True,
        )
        self.store = self.registration.store
        app = FastAPI()
        app.include_router(self.registration.router())
        raw = patch.object(cloud_auth, "_raw_session", return_value=self.raw)
        raw.start()
        self.addCleanup(raw.stop)
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://localhost:9999",
            headers={"Origin": "http://localhost:9999"},
        )
        self.addAsyncCleanup(client.aclose)
        return client, personal.connection_id

    async def select_saved(self, client, slot: PMTSlot, connection_id: str):
        prefix = "/api/ai/providers"
        inventory = await client.get(prefix)
        self.assertEqual(inventory.status_code, 200, inventory.text)
        chosen = await client.post(
            prefix + "/select",
            json={
                "operation_id": str(uuid4()),
                "expected_revision": inventory.json()["revision"],
                "connection_id": connection_id,
                "slot": slot,
            },
        )
        self.assertEqual(chosen.json()["status"], "applied", chosen.text)
        catalog = await client.get(f"{prefix}/{connection_id}/models", params={"slot": slot})
        self.assertEqual(catalog.status_code, 200, catalog.text)
        preference = await client.put(
            f"{prefix}/{connection_id}/preferences",
            json={
                "operation_id": str(uuid4()),
                "expected_revision": catalog.json()["revision"],
                "model_id": "gpt-6.1-sol",
                "thinking_id": "medium",
                "slot": slot,
            },
        )
        self.assertEqual(preference.json()["status"], "applied", preference.text)
        selected = await _explicit_selection(self.registration, self.browser, slot)
        self.assertEqual(selected.connection_id, connection_id)
        self.assertEqual((selected.model, selected.effort), ("gpt-6.1-sol", "medium"))
        self.assertEqual(selected.reasoning_mode, "standard")
        return selected

    async def test_exact_saved_personal_and_sponsored_slots(self):
        client, personal_id = await self.prepare_saved_slots()
        prefix = "/api/ai/providers/model-test"
        absent = await client.post(
            prefix + "/preview", params={"slot": "secondary", "operation_id": str(uuid4())}
        )
        self.assertEqual(absent.status_code, 404)
        primary = await self.select_saved(client, "primary", personal_id)
        secondary = await self.select_saved(client, "secondary", self.connection)
        self.assertEqual((primary.kind, primary.transport_mode), ("chatgpt", "chatgpt"))
        self.assertEqual(
            (secondary.kind, secondary.transport_mode), ("chatgpt_sponsored", "api_key")
        )
        self.assertNotEqual(primary.scope.inference_principal, secondary.scope.inference_principal)
        self.assertEqual(self.store.selection(self.owner).requested, personal_id)
        self.assertEqual(
            self.store.selection(self.owner, slot="secondary").requested, self.connection
        )
        missing = await client.get(prefix + "/status/" + str(uuid4()))
        self.assertEqual(missing.status_code, 404)
        invalid = await client.post(prefix + "/execute", json={"consented": False})
        self.assertEqual(invalid.status_code, 422)
        self.assertEqual(invalid.json()["status"], "invalid_consent")
        self.assertNotIn("fixture-personal-token", missing.text + invalid.text)
