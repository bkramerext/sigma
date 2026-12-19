"""Signed-in HTTP regression for the owner-scoped registered key configuration."""

import asyncio
import hashlib
import json
import os
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi import FastAPI

from sigma import ai_store, cloud_auth, cloud_workspaces, login_sessions, openai_connection
from sigma.provider_inventory import opaque_connection_id
from sigma.provider_registration import ProviderRegistration

_ORIGIN = "http://localhost:9999"
_PREFIX = "/api/ai/providers"
_KEY_PATH = _PREFIX + "/api-key"
_KEY = "fixture-user-direct-key-not-a-real-secret"
_SPONSOR = "fixture-sponsor-key-not-a-real-secret"


class RegisteredKeyHttpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        env = patch.dict(
            os.environ,
            {
                "SIGMA_CLOUD_AUTH_ENABLED": "1",
                "SIGMA_CLOUD_AUTH_LOCAL": "1",
                "SIGMA_CLOUD_AUTH_HOME": str(self.root / "auth"),
                "SIGMA_CLOUD_PUBLIC_ORIGIN": _ORIGIN,
                "SIGMA_CLOUD_ADMIN_CONTACT_EMAIL": "admin@example.invalid",
                "SIGMA_CLOUD_SPONSORED_ENABLED": "1",
                "SIGMA_CLOUD_INFERENCE_PROVIDER": "api_key",
                "SIGMA_CLOUD_OPENAI_API_KEY": _SPONSOR,
                "SIGMA_CLOUD_GLOBAL_SPEND_CEILING_USD": "10",
                "SIGMA_CLOUD_USER_SPEND_CEILING_USD": "5",
                "SIGMA_CLOUD_USER_TOKEN_BUDGET": "1000000",
                "SIGMA_MOCK_AUTH": "0",
                "SIGMA_AUTH_HOME": str(self.root / "credentials"),
            },
            clear=True,
        )
        env.start()
        self.addCleanup(env.stop)
        self.owner = "signed-in-owner"
        self.other = "other-signed-in-owner"
        self.raw = uuid4().hex
        self.other_raw = uuid4().hex
        cfg = cloud_auth.config()
        assert cfg.database is not None and not cfg.error
        with cloud_auth._db(cfg) as db:
            for owner, email, raw in (
                (self.owner, "member@example.invalid", self.raw),
                (self.other, "other@example.invalid", self.other_raw),
            ):
                db.execute(
                    "INSERT INTO grants(kind,value,role,active,updated_at) "
                    "VALUES ('email',?,'member',1,?)",
                    (email, cloud_auth._now()),
                )
                login_sessions.issue(db, raw, owner, email, cloud_auth._now(), persistent=True)
        principal = cloud_auth.resolve_session(self.raw)
        assert principal is not None
        self.workspace = cloud_workspaces.Workspace(
            "workspace", "owner-hash", self.root, principal.email, principal.subject
        )
        token = cloud_workspaces.bind_workspace(self.workspace)
        self.addCleanup(cloud_workspaces.reset, token)
        for target, name, value in (
            (cloud_auth, "current_principal", principal),
            (cloud_auth, "_raw_session", self.raw),
            (cloud_workspaces, "storage_root", self.root),
        ):
            fixture = patch.object(target, name, return_value=value)
            fixture.start()
            self.addCleanup(fixture.stop)
        sponsor_cache = hashlib.sha256(("api_key" + _SPONSOR).encode()).hexdigest()
        cache = patch.dict(
            openai_connection._credential_states,
            {
                sponsor_cache: openai_connection._CredentialState(
                    result={"status": "connected", "checked_at": "fixture", "ttl_seconds": 300},
                    checked_at=time.monotonic(),
                    known={"gpt-6.1-sol"},
                    last_verified_at=time.monotonic(),
                )
            },
            clear=True,
        )
        cache.start()
        self.addCleanup(cache.stop)

        async def catalog(key: str, mode: str = "api_key"):
            if key != _KEY or mode != "api_key":
                raise AssertionError("Unexpected upstream catalog attempt")
            return openai_connection._CatalogResult({"status": "connected"}, {"gpt-6.1-sol"})

        fixture = patch.object(openai_connection, "_check", side_effect=catalog)
        fixture.start()
        self.addCleanup(fixture.stop)
        self.registration = ProviderRegistration(self.root, bounded_vertex_admission=True)
        self.store = self.registration.store
        app = FastAPI()
        app.state.provider_registration_enabled = True
        app.include_router(self.registration.router())
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url=_ORIGIN,
            headers={"Origin": _ORIGIN},
        )
        self.addAsyncCleanup(self.client.aclose)
        self.direct_id = opaque_connection_id(
            self.owner, "chatgpt", f"cloud_personal_api_key:{self.workspace.subject_hash}"
        )
        self.sponsor_id = opaque_connection_id(
            self.owner, "chatgpt_sponsored", f"cloud_service_api_key:{self.workspace.subject_hash}"
        )

    async def inventory(self):
        response = await self.client.get(_PREFIX)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn(_KEY, response.text)
        return response.json()

    async def key_status(self):
        response = await self.client.get(_KEY_PATH)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertNotIn(_KEY, response.text)
        return response.json()

    async def configure(self, key, revision, key_revision):
        response = await self.client.put(
            _KEY_PATH,
            json={
                "key": key,
                "expected_revision": revision,
                "expected_key_revision": key_revision,
            },
        )
        self.assertNotIn(_KEY, response.text)
        return response

    async def select(self, connection_id, slot):
        before = await self.inventory()
        response = await self.client.post(
            _PREFIX + "/select",
            json={
                "operation_id": str(uuid4()),
                "expected_revision": before["revision"],
                "connection_id": connection_id,
                "slot": slot,
            },
        )
        self.assertEqual(response.json()["status"], "applied", response.text)

    async def model(self, connection_id, slot):
        path = f"{_PREFIX}/{connection_id}"
        response = await self.client.get(path + "/models", params={"slot": slot})
        self.assertEqual(response.status_code, 200, response.text)
        before = await self.inventory()
        saved = await self.client.put(
            path + "/preferences",
            json={
                "operation_id": str(uuid4()),
                "expected_revision": response.json()["revision"],
                "expected_selection_revision": before["revision"],
                "model_id": "gpt-6.1-sol",
                "thinking_id": "high",
                "slot": slot,
            },
        )
        self.assertEqual(saved.json()["status"], "applied", saved.text)

    async def test_http_access_origin_and_redacted_errors(self):
        before = await self.inventory()
        body = {
            "key": _KEY,
            "expected_revision": before["revision"],
            "expected_key_revision": "0",
        }
        for raw in (None, "unknown-session", self.other_raw):
            with patch.object(cloud_auth, "_raw_session", return_value=raw):
                self.assertEqual((await self.client.get(_KEY_PATH)).status_code, 401)
                denied = await self.client.put(_KEY_PATH, json=body)
                self.assertEqual(denied.status_code, 401)
                self.assertNotIn(_KEY, denied.text)
        denied = await self.client.put(
            _KEY_PATH, json=body, headers={"Origin": "https://untrusted.invalid"}
        )
        self.assertEqual(denied.status_code, 403)
        self.assertNotIn(_KEY, denied.text)
        malformed = await self.client.put(_KEY_PATH, json={**body, "unexpected": _KEY})
        self.assertEqual(malformed.status_code, 422)
        self.assertNotIn(_KEY, malformed.text)
        self.assertEqual(
            await self.key_status(), {"configured": False, "revision": "0", "key_length": 0}
        )
        other = cloud_auth.resolve_session(self.other_raw)
        assert other is not None
        with (
            patch.object(cloud_auth, "current_principal", return_value=other),
            patch.object(cloud_auth, "_raw_session", return_value=self.other_raw),
        ):
            # Genuine other browser proof with the first owner's workspace.
            denied = await self.client.put(_KEY_PATH, json=body)
            self.assertIn(denied.status_code, (403, 409))
        self.assertFalse((await self.key_status())["configured"])

    async def test_key_cas_both_slots_and_no_automatic_payer_change(self):
        await self.select(self.sponsor_id, "primary")
        await self.model(self.sponsor_id, "primary")
        before = await self.inventory()
        enrolled = await self.configure(_KEY, before["revision"], "0")
        self.assertEqual(enrolled.status_code, 200, enrolled.text)
        first = enrolled.json()["revision"]
        self.assertEqual(enrolled.json()["key_length"], len(_KEY))
        self.assertEqual(await self.key_status(), enrolled.json())
        self.assertNotIn(_KEY, enrolled.text)
        self.assertEqual((await self.inventory())["effective_connection_id"], self.sponsor_id)
        self.assertEqual((await self.configure(None, "0", first)).status_code, 409)
        self.assertEqual((await self.configure(None, before["revision"], "0")).status_code, 409)
        await self.select(self.direct_id, "secondary")
        await self.model(self.direct_id, "secondary")
        await self.select(self.direct_id, "primary")
        await self.model(self.direct_id, "primary")
        configured = await self.inventory()
        revision = configured["revision"]
        self.assertEqual(configured["effective_connection_id"], self.direct_id)
        self.assertEqual(configured["secondary"]["effective_connection_id"], self.direct_id)
        responses = await asyncio.gather(
            self.configure(_KEY, revision, first),
            self.configure(_KEY, revision, first),
        )
        self.assertEqual(sorted(response.status_code for response in responses), [200, 409])
        rotated = (await self.key_status())["revision"]
        self.assertNotEqual(rotated, first)
        self.assertEqual((await self.inventory())["revision"], revision)
        key_file = ai_store.personal_directory_for_subject(self.owner) / "credentials.json"
        self.assertEqual(stat.S_IMODE(key_file.stat().st_mode), 0o600)
        self.assertEqual((await self.configure(None, revision, rotated)).status_code, 200)
        removed = await self.inventory()
        self.assertEqual(removed["revision"], revision)
        self.assertEqual(removed["requested_connection_id"], self.direct_id)
        self.assertIsNone(removed["effective_connection_id"])
        self.assertEqual(removed["secondary"]["requested_connection_id"], self.direct_id)
        self.assertIsNone(removed["secondary"]["effective_connection_id"])
        self.assertFalse((await self.key_status())["configured"])
        self.assertNotIn(_KEY, key_file.read_text())
        self.assertNotIn(_KEY, json.dumps(removed))
        with self.store._write() as db:
            rows = db.execute("SELECT * FROM provider_mutations").fetchall()
        self.assertNotIn(_KEY, repr([tuple(row) for row in rows]))

    async def test_removed_primary_key_does_not_promote_sponsored_secondary(self):
        initial = await self.inventory()
        enrolled = await self.configure(_KEY, initial["revision"], "0")
        self.assertEqual(enrolled.status_code, 200, enrolled.text)
        await self.select(self.direct_id, "primary")
        await self.model(self.direct_id, "primary")
        await self.select(self.sponsor_id, "secondary")
        await self.model(self.sponsor_id, "secondary")
        saved = await self.inventory()
        removed = await self.configure(None, saved["revision"], enrolled.json()["revision"])
        self.assertEqual(removed.status_code, 200, removed.text)
        for _ in range(2):
            current = await self.inventory()
            self.assertEqual(current["revision"], saved["revision"])
            self.assertEqual(current["requested_connection_id"], self.direct_id)
            self.assertIsNone(current["effective_connection_id"])
            self.assertEqual(current["secondary"]["effective_connection_id"], self.sponsor_id)

    async def test_unavailable_sponsored_primary_does_not_promote_direct_key(self):
        await self.select(self.sponsor_id, "primary")
        await self.model(self.sponsor_id, "primary")
        initial = await self.inventory()
        enrolled = await self.configure(_KEY, initial["revision"], "0")
        self.assertEqual(enrolled.status_code, 200, enrolled.text)
        await self.select(self.direct_id, "secondary")
        await self.model(self.direct_id, "secondary")
        saved = await self.inventory()
        self.assertEqual(saved["effective_connection_id"], self.sponsor_id)
        self.assertEqual(saved["secondary"]["effective_connection_id"], self.direct_id)
        with patch.dict(os.environ, {"SIGMA_CLOUD_OPENAI_API_KEY": ""}):
            for _ in range(2):
                current = await self.inventory()
                self.assertEqual(current["revision"], saved["revision"])
                self.assertEqual(current["requested_connection_id"], self.sponsor_id)
                self.assertIsNone(current["effective_connection_id"])
                self.assertEqual(current["secondary"]["effective_connection_id"], self.direct_id)

    async def test_forced_sponsored_rejects_configuration(self):
        before = await self.inventory()
        with patch.dict(os.environ, {"SIGMA_LOCAL_SPONSORED_TEST_MODE": "1"}):
            denied = await self.configure(_KEY, before["revision"], "0")
            self.assertEqual(denied.status_code, 409)
            self.assertEqual((await self.client.get(_KEY_PATH)).status_code, 403)
            self.assertFalse((await self.inventory()).get("api_key_configuration_available", False))
        self.assertEqual(
            await self.key_status(), {"configured": False, "revision": "0", "key_length": 0}
        )
