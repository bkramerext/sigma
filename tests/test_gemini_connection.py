"""Provider-free Gemini OAuth and project lifecycle regressions."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
import unittest
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, FastAPI
from jwt.algorithms import RSAAlgorithm

from sigma import api, cloud_auth, gemini_router, login_sessions
from sigma import gemini_connection as g
from sigma.personal_vault import Vault
from sigma.provider_registration import ProviderRegistration
from sigma.provider_settings import ProviderSettings


class GeminiConnectionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name) / "vault"
        root.mkdir(mode=0o700)
        key = root.parent / "key"
        key.write_bytes(b"k" * 32)
        key.chmod(0o600)
        self.vault = Vault(root, key)
        self.config = g.OAuthConfig(
            "fixture-client", "fixture-secret", "https://sigma.example/api/ai/auth/callback/gemini"
        )
        self.signing = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.jwk = json.loads(RSAAlgorithm.to_jwk(self.signing.public_key()))
        self.jwk.update(kid="fixture-key", alg="RS256")
        self.nonce = ""
        self.subject = "secondary-google-subject"
        self.userinfo_subject = self.subject
        self.scope = "openid email " + g._CLOUD_SCOPE
        self.granted = sorted(g._PERMISSIONS)
        self.list_denied = False
        self.pages = 1
        self.calls: list[tuple[str, str]] = []
        self.token_calls = 0
        self.refresh_calls = 0
        self.revoke_calls = 0
        self.refresh_denied = False
        self.billing_enabled = True
        self.vertex_enabled = True
        self.publisher_failure: tuple[int, bytes] | None = None
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self.google))
        self.addAsyncCleanup(self.client.aclose)
        self.service = g.GeminiService(
            "sigma-owner-a", "primary@example.invalid", self.config, self.vault, self.client
        )
        self.other = g.GeminiService(
            "sigma-owner-b", "other@example.invalid", self.config, self.vault, self.client
        )
        self.browser = "fixture-session-proof-a" * 2

    def google(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url).split("?", 1)[0]
        self.calls.append((request.method, url))
        if url == g.VERTEX_PUBLISHER_MODELS:
            self.assertEqual(request.headers.get("X-Goog-User-Project"), "first-project")
            if self.publisher_failure is not None:
                status, body = self.publisher_failure
                return httpx.Response(status, content=body)
            return httpx.Response(
                200,
                json={"publisherModels": [{"name": "publishers/google/models/gemini-3.7-flash"}]},
            )
        if url == g._TOKEN:
            payload = parse_qs(request.content.decode())
            self.assertEqual(payload["client_id"], [self.config.client_id])
            self.assertEqual(payload["client_secret"], ["fixture-secret"])
            if payload["grant_type"] == ["refresh_token"]:
                self.refresh_calls += 1
                if self.refresh_denied:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                self.assertEqual(payload["refresh_token"], ["fixture-refresh"])
                return httpx.Response(
                    200,
                    json={
                        "access_token": "fixture-refreshed",
                        "refresh_token": "fixture-rotated",
                        "expires_in": 3600,
                        "token_type": "Bearer",
                    },
                )
            self.token_calls += 1
            self.assertEqual(payload["redirect_uri"], [self.config.redirect_uri])
            self.assertEqual(payload["code"], ["fixture-code"])
            self.assertGreater(len(payload["code_verifier"][0]), 42)
            now = int(time.time())
            identity = jwt.encode(
                {
                    "iss": "https://accounts.google.com",
                    "aud": self.config.client_id,
                    "iat": now,
                    "exp": now + 3600,
                    "sub": self.subject,
                    "nonce": self.nonce,
                    "email": "secondary@example.invalid",
                    "email_verified": True,
                },
                self.signing,
                algorithm="RS256",
                headers={"kid": "fixture-key"},
            )
            return httpx.Response(
                200,
                json={
                    "access_token": "fixture-access",
                    "refresh_token": "fixture-refresh",
                    "scope": self.scope,
                    "expires_in": 3600,
                    "token_type": "Bearer",
                    "id_token": identity,
                },
            )
        if url == g._JWKS:
            return httpx.Response(200, json={"keys": [self.jwk]})
        if url == "https://oauth2.googleapis.com/revoke":
            self.revoke_calls += 1
            raise AssertionError("Grant-wide revocation is prohibited")
        self.assertIn(
            request.headers["Authorization"], {"Bearer fixture-access", "Bearer fixture-refreshed"}
        )
        if url == g._USERINFO:
            return httpx.Response(
                200,
                json={
                    "sub": self.userinfo_subject,
                    "email": "secondary@example.invalid",
                    "email_verified": True,
                },
            )
        if url == g._RESOURCE + "/projects:search":
            if self.list_denied:
                return httpx.Response(403)
            second = request.url.params.get("pageToken") == "next"
            project = "second-project" if second else "first-project"
            return httpx.Response(
                200,
                json={
                    "projects": [{"projectId": project, "displayName": project, "state": "ACTIVE"}],
                    **({"nextPageToken": "next"} if self.pages > 1 and not second else {}),
                },
            )
        if url.endswith(":testIamPermissions"):
            self.assertEqual(json.loads(request.content), {"permissions": sorted(g._PERMISSIONS)})
            return httpx.Response(200, json={"permissions": self.granted})
        if url.startswith(g._RESOURCE + "/projects/"):
            return httpx.Response(
                200,
                json={
                    "projectId": url.rsplit("/", 1)[1],
                    "name": "projects/123",
                    "state": "ACTIVE",
                },
            )
        if url.startswith("https://serviceusage.googleapis.com/"):
            return httpx.Response(
                200, json={"state": "ENABLED" if self.vertex_enabled else "DISABLED"}
            )
        if url.startswith("https://cloudbilling.googleapis.com/"):
            return httpx.Response(200, json={"billingEnabled": self.billing_enabled})
        raise AssertionError("Unexpected endpoint")

    async def start(self) -> str:
        result = await self.service.begin(self.browser)
        query = parse_qs(urlsplit(result["authorization_url"]).query)
        self.assertEqual(query["login_hint"], ["primary@example.invalid"])
        self.assertEqual(query["prompt"], ["select_account consent"])
        self.assertEqual(query["access_type"], ["offline"])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.nonce = query["nonce"][0]
        return result["state"]

    async def pending(self) -> str:
        state = await self.start()
        self.assertEqual(self.service.status(self.browser, state)["status"], "authorizing")
        result = await self.service.finish(self.browser, state, state, code="fixture-code")
        self.assertEqual(result["account_label"], "secondary@example.invalid")
        self.assertEqual(
            self.service.status(self.browser, state)["pending_id"], result["pending_id"]
        )
        self.assertEqual(self.other.status(self.browser, state)["status"], "expired")
        return result["pending_id"]

    async def test_callback_busy_then_resume_preserves_grant_and_identity(self):
        attempt = await self.start()
        entered, release = asyncio.Event(), asyncio.Event()
        original = self.service._complete_authorization

        async def blocked(*args):
            entered.set()
            await release.wait()
            return await original(*args)

        with patch.object(self.service, "_complete_authorization", side_effect=blocked):
            callback = asyncio.create_task(
                self.service.finish(self.browser, attempt, attempt, code="fixture-code")
            )
            await entered.wait()
            try:
                for read in (
                    lambda: self.service.status(self.browser, attempt),
                    lambda: self.service.resume(self.browser),
                ):
                    with self.assertRaises(g.GeminiConnectionError) as error:
                        read()
                    self.assertEqual(error.exception.code, "busy")
            finally:
                release.set()
            await callback
        pending = self.service.resume(self.browser)
        self.assertEqual(
            self.service.status(self.browser, attempt)["pending_id"], pending["pending_id"]
        )
        self.assertEqual(
            (await self.service.begin(self.browser))["pending_id"], pending["pending_id"]
        )
        with self.assertRaises(g.GeminiConnectionError):
            self.service.resume("different-browser-proof" * 3)
        self.assertEqual(self.token_calls, 1)
        self.assertEqual(self.revoke_calls, 0)

    async def test_pending_catalog_is_project_scoped_without_connection_or_selection(self):
        pending = await self.pending()
        models = await self.service.pending_catalog(
            pending, self.browser, "first-project", "global"
        )
        self.assertEqual(models[0]["id"], "gemini-3.7-flash")
        self.assertEqual([e["id"] for e in models[0]["efforts"]], ["low", "medium", "high"])
        self.assertEqual(self.service.connections(), [])
        self.granted = []
        with self.assertRaises(g.GeminiConnectionError) as error:
            await self.service.pending_catalog(pending, self.browser, "first-project", "global")
        self.assertEqual(error.exception.code, "project_denied")

    async def test_staged_pair_commit_atomic_idempotent_and_rejects_incompatible_thinking(self):
        store = ProviderSettings(Path(self.tmp.name) / "pair.sqlite3", explicit_only=True)
        initial = store.initialize("sigma-owner-a")
        secondary = store.selection("sigma-owner-a", slot="secondary")
        self.service._settings = lambda: store
        self.service._revalidate = lambda: True
        pending = await self.pending()
        operation = str(uuid4())

        async def commit(thinking):
            return await self.service.confirm_selected(
                pending,
                self.browser,
                "first-project",
                "global",
                operation_id=operation,
                expected_revision=initial.revision,
                commit_fence=nullcontext,
                model_id="gemini-3.7-flash",
                thinking_id=thinking,
            )

        rejected = await commit("minimal")
        self.assertEqual(rejected["status"], "rejected")
        self.assertEqual(rejected["error_code"], "catalog_unavailable")
        self.assertNotIn("connection_id", rejected)
        self.assertEqual(await commit("minimal"), rejected)
        self.assertEqual(
            store.operation_status(
                "sigma-owner-a", cloud_auth._provider_session_generation(self.browser), operation
            ),
            rejected,
        )
        with self.assertRaises(g.GeminiConnectionError) as error:
            await commit("low")
        self.assertEqual(error.exception.code, "operation_conflict")
        self.assertEqual(store.selection("sigma-owner-a"), initial)
        self.assertEqual(self.service.connections(), [])
        operation = str(uuid4())
        receipt = await commit("low")
        self.assertEqual(receipt["status"], "applied")
        pair = store.preference("sigma-owner-a", receipt["connection_id"])
        self.assertEqual((pair.model_id, pair.thinking_id), ("gemini-3.7-flash", "low"))
        self.assertEqual(
            store.selection("sigma-owner-a", slot="secondary").requested, secondary.requested
        )
        self.assertEqual(
            await commit("low"),
            receipt,
        )
        with self.assertRaises(g.GeminiConnectionError) as error:
            await commit("high")
        self.assertEqual(error.exception.code, "operation_conflict")
        self.assertEqual(self.revoke_calls, 0)

    async def test_publisher_failure_at_commit_rejects_and_allows_explicit_retry(self):
        store = ProviderSettings(Path(self.tmp.name) / "publisher.sqlite3", explicit_only=True)
        initial = store.initialize("sigma-owner-a")
        secondary = store.selection("sigma-owner-a", slot="secondary")
        self.service._settings = lambda: store
        self.service._revalidate = lambda: True
        pending = await self.pending()
        epoch = cloud_auth._provider_session_generation(self.browser)

        async def commit(operation):
            return await self.service.confirm_selected(
                pending,
                self.browser,
                "first-project",
                "global",
                operation_id=operation,
                expected_revision=initial.revision,
                commit_fence=nullcontext,
                model_id="gemini-3.7-flash",
                thinking_id="low",
            )

        for failure in ((200, b"not-json"), (400, b'{"error":"private-detail"}'), (503, b"")):
            with self.subTest(failure=failure[0]):
                # Discovery was valid; the publisher fails only on explicit commit.
                self.publisher_failure = None
                models = await self.service.pending_catalog(
                    pending, self.browser, "first-project", "global"
                )
                self.assertEqual(models[0]["id"], "gemini-3.7-flash")
                operation = str(uuid4())
                self.publisher_failure = failure
                receipt = await commit(operation)
                self.assertEqual(
                    receipt,
                    {
                        "operation_id": operation,
                        "status": "rejected",
                        "error_code": "catalog_unavailable",
                    },
                )
                self.assertEqual(store.operation_status("sigma-owner-a", epoch, operation), receipt)
                self.assertEqual(store.selection("sigma-owner-a"), initial)
                self.assertEqual(store.selection("sigma-owner-a", slot="secondary"), secondary)
                self.assertEqual(self.service.connections(), [])
                self.assertEqual(self.service.resume(self.browser)["pending_id"], pending)
                # Even after the catalog recovers, replaying the rejected operation
                # must not issue another publisher read or apply a selection.
                self.publisher_failure = None
                before = list(self.calls)
                self.assertEqual(await commit(operation), receipt)
                self.assertEqual(self.calls, before)
                self.assertEqual(store.selection("sigma-owner-a"), initial)

        receipt = await commit(str(uuid4()))
        self.assertEqual(receipt["status"], "applied")
        pair = store.preference("sigma-owner-a", receipt["connection_id"])
        self.assertEqual((pair.model_id, pair.thinking_id), ("gemini-3.7-flash", "low"))
        self.assertEqual(self.revoke_calls, 0)

    async def test_pending_catalog_invalid_and_empty_fail_closed(self):
        pending = await self.pending()
        for payload in (
            {"publisherModels": []},
            {"publisherModels": "bad"},
            {"publisherModels": [{"name": "publishers/google/models/unreviewed"}]},
        ):
            original = self.service._json

            async def read(method, url, payload=payload, original=original, **kwargs):
                if url == g.VERTEX_PUBLISHER_MODELS:
                    return payload
                return await original(method, url, **kwargs)

            with patch.object(self.service, "_json", side_effect=read):
                if payload == {"publisherModels": "bad"}:
                    with self.assertRaises(g.GeminiConnectionError) as error:
                        await self.service.pending_catalog(
                            pending, self.browser, "first-project", "global"
                        )
                    self.assertEqual(error.exception.code, "catalog_unavailable")
                else:
                    self.assertEqual(
                        await self.service.pending_catalog(
                            pending, self.browser, "first-project", "global"
                        ),
                        [],
                    )
        self.assertEqual(self.service.connections(), [])

    async def test_resume_pending_in_original_verified_browser(self):
        pending = await self.pending()
        resumed = await self.service.begin(self.browser)
        self.assertEqual(
            resumed, {"pending_id": pending, "account_label": "secondary@example.invalid"}
        )
        self.assertEqual(self.service.connections(), [])
        with self.assertRaises(g.GeminiConnectionError) as blocked:
            await self.service.begin("different-browser-session-proof")
        self.assertEqual(blocked.exception.code, "confirmation_pending")
        self.assertEqual((await self.service.begin(self.browser))["pending_id"], pending)
        self.assertEqual(self.token_calls, 1)

    async def test_access_denied_diagnostic_omits_request_secrets(self):
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(403))
        ) as client:
            service = g.GeminiService(
                "sigma-owner-a", "primary@example.invalid", self.config, self.vault, client
            )
            with (
                self.assertLogs("sigma.gemini.connection", level="WARNING") as logs,
                self.assertRaises(g.GeminiConnectionError) as failure,
            ):
                await service._json("GET", g._USERINFO, token="secret-test-token")
            self.assertEqual(failure.exception.code, "access_denied")
            self.assertEqual(failure.exception.diagnostic, "Google account identity: HTTP 403")
            self.assertIn("Google account identity: HTTP 403", logs.output[0])
            self.assertNotIn("secret-test-token", logs.output[0])

    async def test_callback_reports_controlled_error_code(self):
        state = await self.start()
        self.userinfo_subject = "different-google-subject"
        with self.assertRaises(g.GeminiConnectionError) as failure:
            await self.service.finish(self.browser, state, state, code="fixture-code")
        self.assertEqual(
            self.service.status(self.browser, state),
            {"status": "failed", "error_code": failure.exception.code},
        )
        self.assertEqual(self.service.connections(), [])

    async def test_staged_project_verification_never_confirms_connection(self):
        pending = await self.pending()
        result = await self.service.verify_pending_project(
            pending, self.browser, "first-project", "global"
        )
        self.assertEqual(result["iam"], "verified")
        self.assertEqual(result["inference"], "unverified")
        self.assertEqual(self.service.connections(), [])
        with self.assertRaises(g.GeminiConnectionError):
            await self.other.verify_pending_project(
                pending, self.browser, "first-project", "global"
            )
        with self.assertRaises(g.GeminiConnectionError):
            await self.service.verify_pending_project(
                pending, "other-browser-proof" * 2, "first-project", "global"
            )
        self.billing_enabled = False
        with self.assertRaises(g.GeminiConnectionError) as denied:
            await self.service.verify_pending_project(
                pending, self.browser, "first-project", "global"
            )
        self.assertEqual(denied.exception.code, "billing_disabled")
        self.assertEqual(self.service.connections(), [])
        await self.service.cancel(pending, self.browser)
        with self.assertRaises(g.GeminiConnectionError):
            await self.service.verify_pending_project(
                pending, self.browser, "first-project", "global"
            )
        self.assertEqual(self.service.connections(), [])

    async def test_verify_rechecks_authority_after_token_refresh(self):
        async def check(expire: bool):
            pending = await self.pending()
            stored = self.vault.read(self.service._owner)
            assert stored is not None
            stored["pending"]["account"]["expires_at"] = 0
            deadline = stored["pending"]["expires_at"]
            self.vault.write(self.service._owner, stored)
            live = True
            self.service._revalidate = lambda: live
            original_json = self.service._json

            async def invalidate_after_userinfo(*args, **kwargs):
                nonlocal live
                result = await original_json(*args, **kwargs)
                if args[1] == g._USERINFO:
                    if expire:
                        clock.return_value = deadline + 1
                    else:
                        live = False
                return result

            self.calls.clear()
            with (
                patch.object(g.time, "time", return_value=time.time()) as clock,
                patch.object(self.service, "_json", side_effect=invalidate_after_userinfo),
                self.assertRaises(g.GeminiConnectionError) as denied,
            ):
                await self.service.verify_pending_project(
                    pending, self.browser, "first-project", "global"
                )
            self.assertEqual(
                denied.exception.code, "confirmation_expired" if expire else "session_invalid"
            )
            self.assertEqual([url for _, url in self.calls], [g._TOKEN, g._USERINFO])
            live = True
            await self.service.cancel(pending, self.browser)
            self.assertEqual(self.service.connections(), [])

        await check(False)
        await check(True)

    async def test_transactional_disconnect_rejects_stale_revision_after_reauth(self):
        store = ProviderSettings(Path(self.tmp.name) / "provider.sqlite3", explicit_only=True)
        initial = store.initialize("sigma-owner-a")
        self.service._settings = lambda: store
        self.service._revalidate = lambda: True
        first = await self.service.confirm_selected(
            await self.pending(),
            self.browser,
            "first-project",
            "global",
            operation_id=str(uuid4()),
            expected_revision=initial.revision,
            commit_fence=nullcontext,
        )
        identifier = first["connection_id"]
        renewed = await self.service.confirm_selected(
            await self.pending(),
            self.browser,
            "first-project",
            "global",
            operation_id=str(uuid4()),
            expected_revision=first["revision"],
            commit_fence=nullcontext,
        )
        self.assertEqual(renewed["connection_id"], identifier)
        self.assertNotEqual(renewed["revision"], first["revision"])
        stale_id = str(uuid4())
        for _ in range(2):
            rejected = await self.service.disconnect(
                identifier,
                self.browser,
                operation_id=stale_id,
                expected_revision=first["revision"],
                selection_store=store,
                commit_fence=nullcontext,
            )
            self.assertEqual(rejected["status"], "rejected")
            self.assertEqual(rejected["error_code"], "stale_revision")
            self.assertEqual(self.service.operation(stale_id, self.browser), rejected)
            self.assertEqual(self.service.connections()[0]["connection_id"], identifier)
        with self.assertRaises(g.GeminiConnectionError) as conflict:
            await self.service.disconnect(
                identifier,
                self.browser,
                operation_id=stale_id,
                expected_revision=renewed["revision"],
                selection_store=store,
                commit_fence=nullcontext,
            )
        self.assertEqual(conflict.exception.code, "operation_conflict")
        removed = await self.service.disconnect(
            identifier,
            self.browser,
            operation_id=str(uuid4()),
            expected_revision=renewed["revision"],
            selection_store=store,
            commit_fence=nullcontext,
        )
        self.assertEqual(removed["status"], "applied")
        self.assertEqual(self.service.connections(), [])
        self.assertEqual(store.initialize("sigma-owner-a").requested, identifier)
        self.assertEqual(self.revoke_calls, 0)

        unknown_operation = str(uuid4())
        # The first registered rejection and an exact retry have the same
        # durable structured receipt, without a second removal.
        unknown = await self.service.disconnect(
            identifier,
            self.browser,
            operation_id=unknown_operation,
            expected_revision=renewed["revision"],
            selection_store=store,
            commit_fence=nullcontext,
        )
        self.assertEqual(unknown["status"], "rejected")
        self.assertEqual(unknown["error_code"], "connection_unknown")
        self.assertEqual(
            await self.service.disconnect(
                identifier,
                self.browser,
                operation_id=unknown_operation,
                expected_revision=renewed["revision"],
                selection_store=store,
                commit_fence=nullcontext,
            ),
            unknown,
        )
        self.assertEqual(self.service.operation(unknown_operation, self.browser), unknown)

    async def test_transactional_confirmation_receipt_and_recovery(self):
        store = ProviderSettings(Path(self.tmp.name) / "provider.sqlite3", explicit_only=True)
        initial = store.initialize("sigma-owner-a")
        self.service._settings = lambda: store
        self.service._revalidate = lambda: True
        pending = await self.pending()
        operation = str(uuid4())

        @contextmanager
        def denied_fence():
            with nullcontext():
                if operation:
                    raise g._fail("access_denied", "Synthetic policy denial.")
                yield

        with self.assertRaises(g.GeminiConnectionError) as denied:
            await self.service.confirm_selected(
                pending,
                self.browser,
                "first-project",
                "global",
                operation_id=operation,
                expected_revision=initial.revision,
                commit_fence=denied_fence,
            )
        self.assertEqual(denied.exception.code, "access_denied")
        self.assertEqual(self.service.connections(), [])
        self.assertEqual(store.initialize("sigma-owner-a"), initial)
        original_write = self.service._write

        def fail_after_commit(stored):
            if "prepared_selection" not in stored and stored["connections"]:
                raise g.VaultError("synthetic failure before final promotion")
            original_write(stored)

        with (
            patch.object(self.service, "_write", side_effect=fail_after_commit),
            self.assertRaises(g.GeminiConnectionError),
        ):
            await self.service.confirm_selected(
                pending,
                self.browser,
                "first-project",
                "global",
                operation_id=operation,
                expected_revision=initial.revision,
                commit_fence=nullcontext,
            )
        # SQLite CAS is the one commit point; raw vault is still prepared.
        raw = self.vault.read(self.service._owner)
        assert raw is not None
        self.assertEqual(raw["connections"], {})
        self.assertIn("prepared_selection", raw)
        epoch = cloud_auth._provider_session_generation(self.browser)
        receipt = store.operation_status("sigma-owner-a", epoch, operation)
        self.assertEqual(receipt["status"], "applied")
        identifier = receipt["connection_id"]
        self.assertEqual(store.initialize("sigma-owner-a").requested, identifier)
        # A fresh service (not the failed request) resolves the durable prepare.
        fresh = g.GeminiService(
            "sigma-owner-a",
            "primary@example.invalid",
            self.config,
            self.vault,
            self.client,
            revalidate=lambda: True,
            settings=lambda: store,
        )
        self.assertEqual(fresh.connections()[0]["connection_id"], identifier)
        calls = list(self.calls)
        self.assertEqual(
            await fresh.confirm_selected(
                pending,
                self.browser,
                "first-project",
                "global",
                operation_id=operation,
                expected_revision=initial.revision,
                commit_fence=nullcontext,
            ),
            receipt,
        )
        self.assertEqual(self.calls, calls)
        with self.assertRaises(g.GeminiConnectionError) as conflict:
            await fresh.confirm_selected(
                pending,
                self.browser,
                "other-project",
                "global",
                operation_id=operation,
                expected_revision=initial.revision,
                commit_fence=nullcontext,
            )
        self.assertEqual(conflict.exception.code, "operation_conflict")
        # A stale revision must not replace the existing same-account grant.
        original = await fresh.access(identifier)
        pending = await self.pending()
        rejected = await fresh.confirm_selected(
            pending,
            self.browser,
            "first-project",
            "global",
            operation_id=str(uuid4()),
            expected_revision=initial.revision,
            commit_fence=nullcontext,
        )
        self.assertEqual(rejected["error_code"], "stale_revision")
        self.assertEqual(
            (await fresh.access(identifier)).credential_generation, original.credential_generation
        )
        await fresh.cancel(pending, self.browser)
        self.assertEqual(fresh.connections()[0]["connection_id"], identifier)

    async def test_reauthorized_same_connection_recovery_fences_old_grant(self):
        store = ProviderSettings(Path(self.tmp.name) / "provider.sqlite3", explicit_only=True)
        initial = store.initialize("sigma-owner-a")
        self.service._settings = lambda: store
        self.service._revalidate = lambda: True
        first = await self.service.confirm_selected(
            await self.pending(),
            self.browser,
            "first-project",
            "global",
            operation_id=str(uuid4()),
            expected_revision=initial.revision,
            commit_fence=nullcontext,
        )
        identifier = first["connection_id"]
        original = await self.service.access(identifier)
        with self.service.dispatch_fence(original):
            pass
        pending = await self.pending()
        operation = str(uuid4())
        original_write = self.service._write

        def fail_after_commit(stored):
            if "prepared_selection" not in stored and stored["connections"]:
                raise g.VaultError("synthetic crash before promotion")
            original_write(stored)

        with (
            patch.object(self.service, "_write", side_effect=fail_after_commit),
            self.assertRaises(g.GeminiConnectionError),
        ):
            await self.service.confirm_selected(
                pending,
                self.browser,
                "first-project",
                "global",
                operation_id=operation,
                expected_revision=first["revision"],
                commit_fence=nullcontext,
            )
        raw = self.vault.read(self.service._owner)
        assert raw is not None
        self.assertEqual(raw["prepared_selection"]["connection_id"], identifier)
        fresh = g.GeminiService(
            "sigma-owner-a",
            "primary@example.invalid",
            self.config,
            self.vault,
            self.client,
            revalidate=lambda: True,
            settings=lambda: store,
        )
        with (
            self.assertRaises(g.GeminiConnectionError) as blocked,
            fresh.dispatch_fence(original),
        ):
            self.fail("Old generation was admitted after committed reauthorization")
        self.assertEqual(blocked.exception.code, "binding_changed")
        current = await fresh.access(identifier)
        self.assertNotEqual(current.credential_generation, original.credential_generation)
        with fresh.dispatch_fence(current):
            pass
        epoch = cloud_auth._provider_session_generation(self.browser)
        receipt = store.operation_status("sigma-owner-a", epoch, operation)
        self.assertEqual(receipt["connection_id"], identifier)
        browse = store.mutate(
            "sigma-owner-a",
            epoch,
            str(uuid4()),
            action="select",
            expected_revision=receipt["revision"],
            connection_id=None,
            verified_connections={},
            model_selection_enabled=False,
        )
        self.assertEqual(browse["status"], "applied")
        calls = list(self.calls)
        self.assertEqual(
            await fresh.confirm_selected(
                pending,
                self.browser,
                "first-project",
                "global",
                operation_id=operation,
                expected_revision=first["revision"],
                commit_fence=nullcontext,
            ),
            receipt,
        )
        self.assertEqual(self.calls, calls)
        self.assertFalse(store.initialize("sigma-owner-a").model_selection_enabled)

    async def test_recovery_refuses_replaced_settings_database(self):
        path = Path(self.tmp.name) / "provider-recovery.sqlite3"
        store = ProviderSettings(path, explicit_only=True)
        initial = store.initialize("sigma-owner-a")
        self.service._settings = lambda: ProviderSettings(path, explicit_only=True)
        self.service._revalidate = lambda: True
        pending = await self.pending()
        original_write = self.service._write

        def fail_after_commit(stored):
            if "prepared_selection" not in stored and stored["connections"]:
                raise g.VaultError("synthetic promotion failure")
            original_write(stored)

        with (
            patch.object(self.service, "_write", side_effect=fail_after_commit),
            self.assertRaises(g.GeminiConnectionError),
        ):
            await self.service.confirm_selected(
                pending,
                self.browser,
                "first-project",
                "global",
                operation_id=str(uuid4()),
                expected_revision=initial.revision,
                commit_fence=nullcontext,
                selection_store=store,
            )
        path.rename(path.with_suffix(".original"))
        replacement = ProviderSettings(path, explicit_only=True)
        self.assertNotEqual(replacement.identity(), store._identity)
        with self.assertRaises(g.GeminiConnectionError) as blocked:
            self.service.connections()
        self.assertEqual(blocked.exception.code, "storage_unavailable")
        raw = self.vault.read(self.service._owner)
        assert raw is not None
        self.assertIn("prepared_selection", raw)
        self.assertEqual(raw["connections"], {})
        path.unlink()
        path.with_suffix(".original").rename(path)
        self.assertEqual(len(self.service.connections()), 1)

    async def test_staged_same_subject_refresh_cancel_preserves_confirmed_generation(self):
        confirmed = await self.service.confirm(
            await self.pending(), self.browser, "first-project", "global", operation_id=str(uuid4())
        )
        identifier = confirmed["connection_id"]
        original = await self.service.access(identifier)
        pending = await self.pending()
        stored = self.vault.read(self.service._owner)
        assert stored is not None
        stored["pending"]["account"]["expires_at"] = 0
        self.vault.write(self.service._owner, stored)
        await self.service.verify_pending_project(pending, self.browser, "second-project", "global")
        await self.service.cancel(pending, self.browser)
        current = await self.service.access(identifier)
        self.assertEqual(current.credential_generation, original.credential_generation)
        self.assertEqual(current.project_id, original.project_id)
        self.assertEqual(current.account_subject, original.account_subject)
        self.assertEqual(current.access_token, "fixture-refreshed")
        self.assertEqual(len(self.service.connections()), 1)
        self.assertEqual(self.refresh_calls, 1)
        self.assertEqual(self.revoke_calls, 0)

    async def test_singleton_requires_confirmation_secondary_account_and_encrypted_storage(self):
        pending = await self.pending()
        projects = await self.service.projects(pending, self.browser)
        self.assertEqual(len(projects["projects"]), 1)
        self.assertTrue(projects["confirmation_required"])
        self.assertEqual(self.service.connections(), [])
        with self.assertRaises(g.GeminiConnectionError):
            await self.other.confirm(
                pending, self.browser, "first-project", "global", operation_id=str(uuid4())
            )
        public = await self.service.confirm(
            pending, self.browser, "first-project", "global", operation_id=str(uuid4())
        )
        self.assertEqual(self.service.connections()[0]["validation"]["inference"], "unverified")
        self.assertNotIn("token", json.dumps(public))
        access = await self.service.access(public["connection_id"])
        self.assertEqual(access.account_subject, self.subject)
        self.assertEqual(access.project_id, "first-project")
        self.assertEqual(access.location, "global")
        self.assertNotIn("fixture-access", repr(access))
        record = self.vault.root / (self.service._owner + ".sealed")
        self.assertNotIn(b"fixture-refresh", record.read_bytes())
        self.assertEqual(self.other.connections(), [])
        with self.assertRaises(g.GeminiConnectionError):
            await self.other.access(public["connection_id"])
        with self.assertRaises(g.GeminiConnectionError):
            await self.service.confirm(
                pending, self.browser, "first-project", "global", operation_id=str(uuid4())
            )

    async def test_state_cookie_browser_replay_denial_and_account_mismatch(self):
        state = await self.start()
        for service, browser, cookie in (
            (self.other, self.browser, state),
            (self.service, "wrong-browser-proof" * 2, state),
            (self.service, self.browser, "wrong-cookie-state" * 2),
        ):
            with self.assertRaises(g.GeminiConnectionError):
                await service.finish(browser, state, cookie, code="fixture-code")
        self.assertEqual(self.token_calls, 0)
        with self.assertRaises(g.GeminiConnectionError):
            await self.service.finish(self.browser, state, state, error="access_denied")
        self.assertEqual(self.service.status(self.browser, state)["status"], "denied")
        with self.assertRaises(g.GeminiConnectionError):
            await self.service.finish(self.browser, state, state, code="fixture-code")
        self.assertEqual(self.token_calls, 0)
        state = await self.start()
        self.userinfo_subject = "wrong-google-account"
        with self.assertRaises(g.GeminiConnectionError):
            await self.service.finish(self.browser, state, state, code="fixture-code")
        self.assertEqual(self.service.connections(), [])
        self.assertEqual(self.service.status(self.browser, state)["status"], "failed")

    async def test_project_pagination_manual_fallback_and_denied_validation(self):
        pending = await self.pending()
        self.pages = 2
        projects = await self.service.projects(pending, self.browser)
        self.assertEqual(
            [row["project_id"] for row in projects["projects"]], ["first-project", "second-project"]
        )
        self.list_denied = True
        projects = await self.service.projects(pending, self.browser)
        self.assertEqual(projects["discovery_status"], "unavailable")
        self.assertTrue(projects["manual_allowed"])
        self.granted = []
        with self.assertRaises(g.GeminiConnectionError) as denied:
            await self.service.confirm(
                pending, self.browser, "manual-project", "us", operation_id=str(uuid4())
            )
        self.assertEqual(denied.exception.code, "project_denied")
        self.granted = sorted(g._PERMISSIONS)
        self.vertex_enabled = False
        with self.assertRaises(g.GeminiConnectionError):
            await self.service.confirm(
                pending, self.browser, "manual-project", "us", operation_id=str(uuid4())
            )
        self.vertex_enabled = True
        self.billing_enabled = False
        with self.assertRaises(g.GeminiConnectionError):
            await self.service.confirm(
                pending, self.browser, "manual-project", "us", operation_id=str(uuid4())
            )
        self.billing_enabled = True
        self.assertEqual(self.service.connections(), [])
        result = await self.service.confirm(
            pending, self.browser, "manual-project", "us", operation_id=str(uuid4())
        )
        self.assertEqual(result["status"], "applied")
        self.assertEqual(self.service.connections()[0]["project_id"], "manual-project")

    async def test_refresh_rotation_generation_and_disconnect(self):
        pending = await self.pending()
        public = await self.service.confirm(
            pending, self.browser, "first-project", "global", operation_id=str(uuid4())
        )
        identifier = public["connection_id"]
        original = await self.service.access(identifier)
        stored = self.vault.read(self.service._owner)
        assert stored is not None
        stored["accounts"][self.subject]["expires_at"] = 0
        self.vault.write(self.service._owner, stored)
        rotated = await self.service.access(identifier)
        self.assertEqual(rotated.access_token, "fixture-refreshed")
        self.assertEqual(rotated.credential_generation, original.credential_generation)
        self.assertEqual(self.refresh_calls, 1)
        updated = self.vault.read(self.service._owner)
        assert updated is not None
        self.assertEqual(updated["accounts"][self.subject]["refresh_token"], "fixture-rotated")
        with self.assertRaises(g.GeminiConnectionError):
            await self.other.disconnect(identifier, self.browser, operation_id=str(uuid4()))
        result = await self.service.disconnect(identifier, self.browser, operation_id=str(uuid4()))
        self.assertEqual(result["status"], "applied")
        self.assertEqual(self.revoke_calls, 0)
        self.assertEqual(self.service.connections(), [])
        with self.assertRaises(g.GeminiConnectionError):
            await self.service.access(identifier)

    async def test_dispatch_fence_exact_lease_and_competing_mutations(self):
        self.service._revalidate = lambda: True
        public = await self.service.confirm(
            await self.pending(), self.browser, "first-project", "global", operation_id=str(uuid4())
        )
        connection_id = public["connection_id"]
        original = await self.service.access(connection_id)
        pending = await self.pending()
        confirm_id = str(uuid4())
        disconnect_id = str(uuid4())
        # A second service instance represents a competing request for this owner.
        competitor = g.GeminiService(
            "sigma-owner-a",
            "primary@example.invalid",
            self.config,
            self.vault,
            self.client,
            revalidate=lambda: True,
        )
        with self.service.dispatch_fence(original) as fenced:
            self.assertIs(fenced, original)
            # The test deliberately tries competing operations while holding
            # the lock. Production admission does not await inside the fence.
            with self.assertRaises(g.GeminiConnectionError) as busy:
                await competitor.disconnect(connection_id, self.browser, operation_id=disconnect_id)
            self.assertEqual(busy.exception.code, "busy")
            with self.assertRaises(g.GeminiConnectionError) as busy:
                await competitor.confirm(
                    pending, self.browser, "first-project", "global", operation_id=confirm_id
                )
            self.assertEqual(busy.exception.code, "busy")
        for changed in (
            replace(original, access_token="wrong"),
            replace(original, project_id="different-project"),
            replace(original, credential_generation="different-generation"),
            replace(original, location="us"),
            replace(original, account_subject="different-account"),
            replace(original, expires_at=original.expires_at + 1),
        ):
            with (
                self.assertRaises(g.GeminiConnectionError) as denied,
                self.service.dispatch_fence(changed),
            ):
                self.fail("stale credential lease admitted")
            self.assertEqual(denied.exception.code, "binding_changed")
        reauthorized = await competitor.confirm(
            pending, self.browser, "first-project", "global", operation_id=confirm_id
        )
        self.assertEqual(reauthorized["connection_id"], connection_id)
        fresh = await self.service.access(connection_id)
        self.assertNotEqual(fresh.credential_generation, original.credential_generation)
        with (
            self.assertRaises(g.GeminiConnectionError) as denied,
            self.service.dispatch_fence(original),
        ):
            self.fail("reauthorized lease admitted")
        self.assertEqual(denied.exception.code, "binding_changed")
        with self.service.dispatch_fence(fresh):
            pass
        await competitor.disconnect(connection_id, self.browser, operation_id=disconnect_id)
        with (
            self.assertRaises(g.GeminiConnectionError) as denied,
            self.service.dispatch_fence(fresh),
        ):
            self.fail("disconnected lease admitted")
        self.assertEqual(denied.exception.code, "binding_changed")

    async def test_dispatch_fence_rejects_expiry_and_revocation(self):
        self.service._revalidate = lambda: True
        public = await self.service.confirm(
            await self.pending(), self.browser, "first-project", "global", operation_id=str(uuid4())
        )
        lease = await self.service.access(public["connection_id"])
        with (
            patch.object(g.time, "time", return_value=lease.expires_at),
            self.assertRaises(g.GeminiConnectionError) as denied,
            self.service.dispatch_fence(lease),
        ):
            self.fail("expired credential lease admitted")
        self.assertEqual(denied.exception.code, "binding_changed")
        self.service._revalidate = lambda: False
        with (
            self.assertRaises(g.GeminiConnectionError) as denied,
            self.service.dispatch_fence(lease),
        ):
            self.fail("revoked session admitted")
        self.assertEqual(denied.exception.code, "session_invalid")
        self.service._revalidate = lambda: True
        for field in ("invalid", "verification_pending"):
            stored = self.vault.read(self.service._owner)
            assert stored is not None
            stored["accounts"][self.subject][field] = True
            self.vault.write(self.service._owner, stored)
            with (
                self.assertRaises(g.GeminiConnectionError) as denied,
                self.service.dispatch_fence(lease),
            ):
                self.fail("invalid or unverified credential lease admitted")
            self.assertEqual(denied.exception.code, "binding_changed")
            stored["accounts"][self.subject].pop(field)
            self.vault.write(self.service._owner, stored)

    async def test_cancel_expiry_scope_and_refresh_denial(self):
        state = await self.start()
        self.service.cancel_flow(self.browser, state, state)
        self.assertEqual(self.service.status(self.browser, state)["status"], "expired")
        state = await self.start()
        stored = self.vault.read(self.service._owner)
        assert stored is not None
        stored["flow"]["expires_at"] = 0
        self.vault.write(self.service._owner, stored)
        with self.assertRaises(g.GeminiConnectionError):
            await self.service.finish(self.browser, state, state, code="fixture-code")
        self.assertEqual(self.token_calls, 0)
        state = await self.start()
        self.scope = "openid email"
        with self.assertRaises(g.GeminiConnectionError):
            await self.service.finish(self.browser, state, state, code="fixture-code")
        self.scope += " " + g._CLOUD_SCOPE
        pending = await self.pending()
        cancelled = await self.service.cancel(pending, self.browser)
        self.assertFalse(cancelled["remote_revoked"])
        pending = await self.pending()
        public = await self.service.confirm(
            pending, self.browser, "first-project", "global", operation_id=str(uuid4())
        )
        stored = self.vault.read(self.service._owner)
        assert stored is not None
        stored["accounts"][self.subject]["expires_at"] = 0
        self.vault.write(self.service._owner, stored)
        self.refresh_denied = True
        with self.assertRaises(g.GeminiConnectionError):
            await self.service.access(public["connection_id"])
        self.assertEqual(self.service.connections()[0]["status"], "reauthorize")

    async def test_vault_wrong_owner_and_no_global_credentials(self):
        pending = await self.pending()
        await self.service.confirm(
            pending, self.browser, "first-project", "global", operation_id=str(uuid4())
        )
        owner = self.service._owner
        other = self.other._owner
        source = self.vault.root / (owner + ".sealed")
        target = self.vault.root / (other + ".sealed")
        target.write_bytes(source.read_bytes())
        target.chmod(0o600)
        with self.assertRaises(g.GeminiConnectionError):
            self.other.connections()

    async def test_attempt_cancel_after_callback_and_before_confirmation(self):
        state = await self.start()
        await self.service.finish(self.browser, state, state, code="fixture-code")
        with self.assertRaises(g.GeminiConnectionError):
            await self.other.cancel_attempt(self.browser, state)
        result = await self.service.cancel_attempt(self.browser, state)
        self.assertTrue(result["cancelled"])
        self.assertFalse(result["remote_revoked"])
        self.assertEqual(self.service.status(self.browser, state)["status"], "expired")
        self.assertEqual(self.service.connections(), [])

    async def test_same_google_subject_two_owners_local_only_disconnect(self):
        pending = await self.pending()
        first = await self.service.confirm(
            pending, self.browser, "first-project", "global", operation_id=str(uuid4())
        )
        other_browser = "other-session-proof" * 2
        begin = await self.other.begin(other_browser)
        self.nonce = parse_qs(urlsplit(begin["authorization_url"]).query)["nonce"][0]
        state = begin["state"]
        second = await self.other.finish(other_browser, state, state, code="fixture-code")
        await self.other.cancel(second["pending_id"], other_browser)
        self.assertEqual(
            (await self.service.access(first["connection_id"])).access_token, "fixture-access"
        )
        begin = await self.other.begin(other_browser)
        self.nonce = parse_qs(urlsplit(begin["authorization_url"]).query)["nonce"][0]
        state = begin["state"]
        second = await self.other.finish(other_browser, state, state, code="fixture-code")
        connected = await self.other.confirm(
            second["pending_id"], other_browser, "second-project", "us", operation_id=str(uuid4())
        )
        await self.other.disconnect(
            connected["connection_id"], other_browser, operation_id=str(uuid4())
        )
        self.assertEqual(self.other.connections(), [])
        self.assertEqual(
            (await self.service.access(first["connection_id"])).project_id, "first-project"
        )
        self.assertEqual(self.revoke_calls, 0)

    async def test_refresh_alias_rotation_then_cancel_pending(self):
        pending = await self.pending()
        public = await self.service.confirm(
            pending, self.browser, "first-project", "global", operation_id=str(uuid4())
        )
        initial = await self.service.access(public["connection_id"])
        next_pending = await self.pending()
        stored = self.vault.read(self.service._owner)
        assert stored is not None
        stored["pending"]["account"]["expires_at"] = 0
        self.vault.write(self.service._owner, stored)
        await self.service.projects(next_pending, self.browser)
        await self.service.cancel(next_pending, self.browser)
        current = await self.service.access(public["connection_id"])
        self.assertEqual(current.access_token, "fixture-refreshed")
        self.assertEqual(current.credential_generation, initial.credential_generation)
        self.assertEqual(self.refresh_calls, 1)

    async def test_lock_contention_and_release(self):
        with self.service._locked():
            with self.assertRaises(g.GeminiConnectionError) as error:
                await self.service.begin(self.browser)
            self.assertEqual(error.exception.code, "busy")
        await self.start()

    async def test_bounded_stream_and_session_revalidation(self):
        class Oversized(httpx.AsyncByteStream):
            async def __aiter__(self):
                for _ in range(40):
                    yield b"x" * 65536

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=Oversized()))
        ) as client:
            service = g.GeminiService("owner", "a@example.invalid", self.config, self.vault, client)
            with self.assertRaises(g.GeminiConnectionError) as error:
                await service._json("GET", g._USERINFO)
            self.assertEqual(error.exception.code, "response_invalid")
        pending = await self.pending()
        self.service._revalidate = lambda: False
        with self.assertRaises(g.GeminiConnectionError) as denied:
            await self.service.confirm(
                pending, self.browser, "first-project", "global", operation_id=str(uuid4())
            )
        self.assertEqual(denied.exception.code, "session_invalid")
        self.assertEqual(self.service.connections(), [])

    async def test_revocation_during_awaited_refresh_blocks_token_return(self):
        pending = await self.pending()
        public = await self.service.confirm(
            pending, self.browser, "first-project", "global", operation_id=str(uuid4())
        )
        identifier = public["connection_id"]
        original = await self.service.access(identifier)
        stored = self.vault.read(self.service._owner)
        assert stored is not None
        stored["accounts"][self.subject]["expires_at"] = 0
        self.vault.write(self.service._owner, stored)
        live = True
        self.service._revalidate = lambda: live
        original_json = self.service._json

        async def revoke_on_refresh(*args, **kwargs):
            nonlocal live
            result = await original_json(*args, **kwargs)
            if args[1] == g._TOKEN:
                live = False
            return result

        with (
            patch.object(self.service, "_json", side_effect=revoke_on_refresh),
            self.assertRaises(g.GeminiConnectionError) as denied,
        ):
            await self.service.access(identifier)
        self.assertEqual(denied.exception.code, "session_invalid")
        self.assertEqual(self.refresh_calls, 1)
        live = True
        current = await self.service.access(identifier)
        self.assertEqual(current.credential_generation, original.credential_generation)
        self.assertEqual(current.access_token, "fixture-refreshed")
        self.assertEqual(self.refresh_calls, 1)

    async def test_discovery_rechecks_session_and_pending_expiry_after_await(self):
        pending = await self.pending()
        self.pages = 2
        live = True
        self.service._revalidate = lambda: live
        original_json = self.service._json

        async def revoke_on_discovery(*args, **kwargs):
            nonlocal live
            result = await original_json(*args, **kwargs)
            if args[1].endswith("/projects:search"):
                live = False
            return result

        with (
            patch.object(self.service, "_json", side_effect=revoke_on_discovery),
            self.assertRaises(g.GeminiConnectionError) as denied,
        ):
            await self.service.projects(pending, self.browser)
        self.assertEqual(denied.exception.code, "session_invalid")
        search_calls = [url for _, url in self.calls if url.endswith("/projects:search")]
        self.assertEqual(len(search_calls), 1)

        live = True
        now = time.time()
        stored = self.vault.read(self.service._owner)
        assert stored is not None
        expired = stored["pending"]["expires_at"]

        async def expire_on_discovery(*args, **kwargs):
            result = await original_json(*args, **kwargs)
            if args[1].endswith("/projects:search"):
                clock.return_value = expired + 1
            return result

        with (
            patch.object(g.time, "time", return_value=now) as clock,
            patch.object(self.service, "_json", side_effect=expire_on_discovery),
            self.assertRaises(g.GeminiConnectionError) as denied,
        ):
            await self.service.projects(pending, self.browser)
        self.assertEqual(denied.exception.code, "confirmation_expired")
        self.assertEqual(self.service.connections(), [])

    async def test_durable_mutation_receipts_and_session_epoch(self):
        self.browser = "stable-selector-fixture.proof-before-rotation"
        pending = await self.pending()
        renewed = "stable-selector-fixture.proof-after-rotation"
        other_login = "different-selector-fixture.proof-after-rotation"
        self.assertEqual(
            cloud_auth._provider_session_generation(self.browser),
            cloud_auth._provider_session_generation(renewed),
        )
        self.assertNotEqual(
            cloud_auth._provider_session_generation(renewed),
            cloud_auth._provider_session_generation(other_login),
        )
        op = str(uuid4())
        self.assertEqual(self.service.operation(op, renewed)["status"], "unknown")
        confirmed = await self.service.confirm(
            pending, renewed, "first-project", "global", operation_id=op
        )
        calls = list(self.calls)
        self.assertEqual(
            await self.service.confirm(
                pending, renewed, "first-project", "global", operation_id=op
            ),
            confirmed,
        )
        self.assertEqual(self.calls, calls)
        self.assertEqual(self.service.operation(op, self.browser), confirmed)
        self.assertEqual(self.service.operation(op, other_login)["status"], "unknown")
        self.assertEqual(self.other.operation(op, renewed)["status"], "unknown")
        with self.assertRaises(g.GeminiConnectionError) as conflict:
            await self.service.confirm(
                pending, renewed, "second-project", "global", operation_id=op
            )
        self.assertEqual(conflict.exception.code, "operation_conflict")
        with self.assertRaises(g.GeminiConnectionError):
            await self.service.disconnect(confirmed["connection_id"], other_login, operation_id=op)
        disconnect = str(uuid4())
        removed = await self.service.disconnect(
            confirmed["connection_id"], renewed, operation_id=disconnect
        )
        self.assertEqual(
            await self.service.disconnect(
                confirmed["connection_id"], renewed, operation_id=disconnect
            ),
            removed,
        )
        self.assertEqual(self.service.operation(disconnect, renewed), removed)
        self.assertEqual(self.service.connections(), [])
        self.assertEqual(self.revoke_calls, 0)

    async def test_receipt_capacity_does_not_evict_live_operation(self):
        pending = await self.pending()
        op = str(uuid4())
        confirmed = await self.service.confirm(
            pending, self.browser, "first-project", "global", operation_id=op
        )
        blocked = str(uuid4())
        with (
            patch.object(g, "_MAX_OPERATIONS", 1),
            self.assertRaises(g.GeminiConnectionError) as error,
        ):
            await self.service.disconnect(
                confirmed["connection_id"], self.browser, operation_id=blocked
            )
        self.assertEqual(error.exception.code, "operation_limit")
        self.assertEqual(self.service.operation(op, self.browser), confirmed)
        self.assertEqual(self.service.operation(blocked, self.browser)["status"], "unknown")
        self.assertEqual(len(self.service.connections()), 1)

    async def test_verified_session_epoch_rejects_unverified_identity(self):
        raw = "stable-selector-fixture.proof-before-rotation"
        rotated = "stable-selector-fixture.proof-after-rotation"
        member = cloud_auth.Principal("member", "member@example.invalid", "member")
        guest = cloud_auth.Principal("guest", "guest@example.invalid", "guest")
        synthetic = cloud_auth.Principal("local-admin:test", "admin@example.invalid", "admin")
        sessions = {raw: member, rotated: member, "guest": guest, "synthetic": synthetic}
        with (
            patch.object(cloud_auth, "resolve_session", side_effect=sessions.get),
            patch.object(cloud_auth, "account_role", side_effect=lambda p: p.role),
        ):
            epoch = cloud_auth.verified_provider_session_generation(raw)
            self.assertEqual(epoch, cloud_auth.verified_provider_session_generation(rotated))
            self.assertNotEqual(epoch, raw)
            self.assertIsNone(cloud_auth.verified_provider_session_generation("wrong-proof"))
            self.assertIsNone(cloud_auth.verified_provider_session_generation("guest"))
            self.assertIsNone(cloud_auth.verified_provider_session_generation("synthetic"))
            self.assertIsNone(cloud_auth.verified_provider_session_generation(None))

    async def test_mutation_rejected_busy_and_ambiguous_storage(self):
        pending = await self.pending()
        denied_id = str(uuid4())
        self.granted = []
        with self.assertRaises(g.GeminiConnectionError):
            await self.service.confirm(
                pending, self.browser, "first-project", "global", operation_id=denied_id
            )
        denied = self.service.operation(denied_id, self.browser)
        self.assertEqual(denied["status"], "rejected")
        self.assertEqual(denied["error_code"], "project_denied")
        self.granted = sorted(g._PERMISSIONS)
        self.assertEqual(
            await self.service.confirm(
                pending, self.browser, "first-project", "global", operation_id=denied_id
            ),
            denied,
        )
        operation_id = str(uuid4())
        with self.service._locked(), self.assertRaises(g.GeminiConnectionError) as busy:
            self.service.operation(operation_id, self.browser)
        self.assertEqual(busy.exception.code, "busy")
        original_write = self.service._write

        def fail_before_write(stored):
            if operation_id in stored.get("operations", {}):
                raise g.VaultError("fixture failure before replacement")
            original_write(stored)

        with (
            patch.object(self.service, "_write", side_effect=fail_before_write),
            self.assertRaises(g.GeminiConnectionError),
        ):
            await self.service.confirm(
                pending, self.browser, "first-project", "global", operation_id=operation_id
            )
        self.assertEqual(self.service.operation(operation_id, self.browser)["status"], "unknown")
        self.assertEqual(self.service.connections(), [])

        def fail_after_write(stored):
            original_write(stored)
            if operation_id in stored.get("operations", {}):
                raise g.VaultError("fixture failure after replacement")

        with (
            patch.object(self.service, "_write", side_effect=fail_after_write),
            self.assertRaises(g.GeminiConnectionError),
        ):
            await self.service.confirm(
                pending, self.browser, "first-project", "global", operation_id=operation_id
            )
        self.assertEqual(self.service.operation(operation_id, self.browser)["status"], "applied")
        self.assertEqual(len(self.service.connections()), 1)

    async def test_real_local_commit_route_uses_mounted_store_and_issued_session(self):
        origin = "http://127.0.0.1:8026"
        auth_root = Path(self.tmp.name) / "auth"
        subject = "sigma-transaction-owner"
        email = "primary@example.invalid"
        raw = uuid4().hex
        self.config = g.OAuthConfig(
            "222-gemini.apps.googleusercontent.com",
            "fixture-secret",
            origin + "/api/ai/auth/callback/gemini",
        )
        env = {
            "SIGMA_CLOUD_AUTH_ENABLED": "1",
            "SIGMA_CLOUD_AUTH_LOCAL": "1",
            "SIGMA_CLOUD_AUTH_HOME": str(auth_root),
            "SIGMA_CLOUD_PUBLIC_ORIGIN": origin,
            "SIGMA_CLOUD_ADMIN_CONTACT_EMAIL": "admin@example.invalid",
            "SIGMA_LOCAL_AUTO_ADMIN": "0",
            "SIGMA_MOCK_AUTH": "0",
            "GOOGLE_OIDC_CLIENT_ID": "111-login.apps.googleusercontent.com",
            "GOOGLE_OIDC_CLIENT_SECRET": "fixture-login-secret",
            "GOOGLE_GEMINI_OAUTH_CLIENT_ID": self.config.client_id,
            "GOOGLE_GEMINI_OAUTH_CLIENT_SECRET": self.config.client_secret,
            "SIGMA_GEMINI_VAULT_KEY_FILE": str(self.vault.key_file),
        }
        real_client = httpx.AsyncClient
        with patch.dict(os.environ, env, clear=True):
            cfg = cloud_auth.config()
            self.assertIsNone(cfg.error)
            with cloud_auth._db(cfg) as db:
                db.execute(
                    "INSERT INTO grants(kind,value,role,active,updated_at) "
                    "VALUES ('email',?,'member',1,?)",
                    (email, cloud_auth._now()),
                )
                login_sessions.issue(db, raw, subject, email, cloud_auth._now(), persistent=True)
            directory = auth_root / "provider-registration"
            directory.mkdir(mode=0o700)
            path = directory / "provider-settings.sqlite3"
            path.touch(mode=0o600)
            registration = ProviderRegistration(directory)
            registration.store = ProviderSettings(path, explicit_only=True)
            initial = registration.store.initialize(subject)
            app = FastAPI(dependencies=[Depends(api.cloud_workspace_scope)])
            app.middleware("http")(cloud_auth.middleware)
            app.state.provider_registration = registration
            app.state.provider_registration_enabled = True
            app.include_router(gemini_router.router)
            app.include_router(registration.router())
            async with real_client(
                transport=httpx.ASGITransport(app=app),
                base_url=origin,
                headers={"Origin": origin},
            ) as browser:
                with patch.object(
                    g.httpx,
                    "AsyncClient",
                    side_effect=lambda **_: real_client(transport=httpx.MockTransport(self.google)),
                ):
                    prefix = "/api/ai/gemini"
                    denied = await browser.post(prefix + "/commit-selection", json={})
                    self.assertEqual(denied.status_code, 401)
                    browser.cookies.set(cloud_auth._session_cookie_name(cfg, None), raw)
                    start = await browser.post(prefix + "/start")
                    self.assertEqual(start.status_code, 200, start.text)
                    state = start.json()["attempt_id"]
                    self.nonce = parse_qs(urlsplit(start.json()["authorization_url"]).query)[
                        "nonce"
                    ][0]
                    callback = await browser.get(
                        "/api/ai/auth/callback/gemini",
                        params={"state": state, "code": "fixture-code"},
                    )
                    self.assertEqual(callback.status_code, 200, callback.text)
                    status = await browser.post(prefix + "/status", json={"attempt_id": state})
                    payload = {
                        "operation_id": str(uuid4()),
                        "pending_id": status.json()["pending_id"],
                        "project_id": "first-project",
                        "location": "global",
                        "expected_revision": initial.revision,
                        "model_id": "gemini-3.7-flash",
                        "thinking_id": "low",
                    }
                    self.assertEqual(registration.store.initialize(subject), initial)
                    # Force the genuine policy predicate's denied result while
                    # retaining the real role fence, workspace and issued session.
                    with patch("sigma.provider_inventory._live_policy", return_value=(True, True)):
                        blocked = await browser.post(prefix + "/commit-selection", json=payload)
                    self.assertEqual(blocked.status_code, 403, blocked.text)
                    self.assertEqual(blocked.json()["detail"]["code"], "access_denied")
                    self.assertEqual(registration.store.initialize(subject), initial)
                    stale = {
                        **payload,
                        "operation_id": str(uuid4()),
                        "expected_revision": "0",
                    }
                    rejected = await browser.post(prefix + "/commit-selection", json=stale)
                    self.assertEqual(rejected.status_code, 409, rejected.text)
                    self.assertEqual(rejected.json()["error_code"], "stale_revision")
                    self.assertEqual(registration.store.initialize(subject), initial)
                    committed = await browser.post(prefix + "/commit-selection", json=payload)
                    self.assertEqual(committed.status_code, 200, committed.text)
                    self.assertEqual(committed.headers["cache-control"], "no-store")
                    receipt = committed.json()
                    identifier = receipt["connection_id"]
                    self.assertEqual(registration.store.initialize(subject).requested, identifier)
                    recovered = await browser.get(
                        "/api/ai/providers/operations/" + payload["operation_id"]
                    )
                    self.assertEqual(recovered.json(), receipt)
                    before = list(self.calls)
                    replay = await browser.post(prefix + "/commit-selection", json=payload)
                    self.assertEqual(replay.json(), receipt)
                    self.assertEqual(self.calls, before)
                    connections = await browser.get(prefix + "/connections")
                    self.assertEqual(
                        connections.json()["connections"][0]["connection_id"], identifier
                    )
                    self.assertNotIn("fixture-access", connections.text)
                    legacy = await browser.post(
                        prefix + "/confirm",
                        json={
                            key: value
                            for key, value in payload.items()
                            if key not in ("expected_revision", "model_id", "thinking_id")
                        },
                    )
                    self.assertEqual(legacy.status_code, 409)

    async def test_real_router_and_cloud_middleware_window_csrf_and_callback(self):
        origin = "https://sigma.example"
        window = "a" * 32
        selector = "fixture-selector-a" * 2
        proof = "fixture-proof-a" * 2
        binding = selector + "." + proof
        member = cloud_auth.Principal("sigma-http-owner", "primary@example.invalid", "member")
        guest = cloud_auth.Principal("sigma-http-guest", "guest@example.invalid", "guest")
        synthetic = cloud_auth.Principal("local-admin:fixture", "admin@example.invalid", "admin")
        cfg = cloud_auth.Config(
            True,
            "111-login.apps.googleusercontent.com",
            "login-secret",
            origin,
            None,
            self.vault.root.parent / "access.sqlite3",
            None,
        )
        self.config = g.OAuthConfig(
            "222-gemini.apps.googleusercontent.com",
            "fixture-secret",
            origin + "/api/ai/auth/callback/gemini",
        )
        env = {
            "GOOGLE_GEMINI_OAUTH_CLIENT_ID": self.config.client_id,
            "GOOGLE_GEMINI_OAUTH_CLIENT_SECRET": self.config.client_secret,
            "SIGMA_GEMINI_VAULT_KEY_FILE": str(self.vault.key_file),
            "SIGMA_GEMINI_CALLBACK_LOGGING_VERIFIED": "1",
        }
        sessions = {
            binding: member,
            "guest-selector": guest,
            "synthetic-selector": synthetic,
        }
        app = FastAPI()
        app.middleware("http")(cloud_auth.middleware)
        app.include_router(gemini_router.router)

        @app.get("/api/ai/auth/callback/{identifier}")
        async def existing_callback(identifier: str):
            return {"existing": identifier}

        targets = []

        async def observe(scope, receive, send):
            async def observed_send(message):
                if message["type"] == "http.response.start":
                    targets.append(scope.get("query_string", b""))
                await send(message)

            await app(scope, receive, observed_send)

        real_client = httpx.AsyncClient
        async with real_client(
            transport=httpx.ASGITransport(app=observe), base_url=origin
        ) as browser:
            with (
                patch.dict(os.environ, env, clear=True),
                patch.object(cloud_auth, "config", return_value=cfg),
                patch.object(cloud_auth, "resolve_session", side_effect=sessions.get),
                patch.object(cloud_auth, "account_role", side_effect=lambda p: p.role),
                patch.object(cloud_auth, "_admitted_selector", return_value=None),
                patch.object(cloud_auth, "hosted_personal_enabled", return_value=False),
                patch.object(
                    g.httpx,
                    "AsyncClient",
                    side_effect=lambda **_: real_client(transport=httpx.MockTransport(self.google)),
                ),
            ):
                prefix = "/api/ai/gemini"
                headers = {"origin": origin, "x-sigma-window": window}
                self.assertEqual((await browser.get(prefix + "/connections")).status_code, 401)
                name = cloud_auth._session_cookie_name(cfg, window)
                browser.cookies.set(name, "guest-selector")
                self.assertEqual(
                    (await browser.post(prefix + "/start", headers=headers)).status_code, 403
                )
                browser.cookies.set(name, "synthetic-selector")
                self.assertEqual(
                    (await browser.post(prefix + "/start", headers=headers)).status_code, 401
                )
                browser.cookies.set(name, selector)
                browser.cookies.set(cloud_auth._proof_cookie_name(cfg, selector), proof)
                self.assertEqual(
                    (
                        await browser.post(
                            prefix + "/start",
                            headers={"origin": "https://evil.invalid", "x-sigma-window": window},
                        )
                    ).status_code,
                    403,
                )
                with patch.dict(os.environ, {"SIGMA_GEMINI_CALLBACK_LOGGING_VERIFIED": "0"}):
                    self.assertEqual(
                        (await browser.post(prefix + "/start", headers=headers)).status_code, 503
                    )
                start = await browser.post(prefix + "/start", headers=headers)
                self.assertEqual(start.status_code, 200, start.text)
                state = start.json()["attempt_id"]
                self.nonce = parse_qs(urlsplit(start.json()["authorization_url"]).query)["nonce"][0]
                self.assertIn("httponly", start.headers["set-cookie"].lower())
                callback = "/api/ai/auth/callback/gemini"
                # Callback does not inherit X-Sigma-Window. The state cookie
                # carries the original window, whose selector/proof must match.
                bad = await browser.get(
                    callback, params={"state": "x" * 43, "code": "fixture-code"}
                )
                self.assertEqual(bad.status_code, 400)
                self.assertEqual(self.token_calls, 0)
                self.assertEqual(targets[-1], b"")
                good = await browser.get(callback, params={"state": state, "code": "fixture-code"})
                self.assertEqual(good.status_code, 200)
                self.assertEqual(targets[-1], b"")
                self.assertNotIn(state, good.text)
                self.assertNotIn("fixture-code", good.text)
                self.assertEqual(self.token_calls, 1)
                replay = await browser.get(
                    callback, params={"state": state, "code": "fixture-code"}
                )
                self.assertEqual(replay.status_code, 400)
                self.assertEqual(self.token_calls, 1)
                status = await browser.post(
                    prefix + "/status", headers=headers, json={"attempt_id": state}
                )
                self.assertEqual(status.json()["status"], "project_selection")
                pending_id = status.json()["pending_id"]
                projects = await browser.post(
                    prefix + "/projects", headers=headers, json={"pending_id": pending_id}
                )
                self.assertTrue(projects.json()["confirmation_required"])
                selection = {
                    "operation_id": str(uuid4()),
                    "pending_id": pending_id,
                    "project_id": "first-project",
                    "location": "global",
                }
                verification = {
                    key: value for key, value in selection.items() if key != "operation_id"
                }
                forbidden = await browser.post(
                    prefix + "/verify",
                    headers={"origin": "https://evil.invalid", "x-sigma-window": window},
                    json=verification,
                )
                self.assertEqual(forbidden.status_code, 403)
                hosted = await browser.post(prefix + "/verify", headers=headers, json=verification)
                self.assertEqual(hosted.status_code, 403)
                self.assertEqual(
                    hosted.json()["error"],
                    "AI provider authorization is unavailable in cloud mode.",
                )
                # The new staged endpoint is local-only in this campaign. Use the
                # actual local middleware and window-cookie names, not a bypass.
                local_cfg = replace(cfg, local=True, origin="http://127.0.0.1:8026")
                local_headers = {"origin": local_cfg.origin, "x-sigma-window": window}
                async with real_client(
                    transport=httpx.ASGITransport(app=observe),
                    base_url="http://127.0.0.1:8026",
                ) as local_browser:
                    local_browser.cookies.set(
                        cloud_auth._session_cookie_name(local_cfg, window), selector
                    )
                    local_browser.cookies.set(
                        cloud_auth._proof_cookie_name(local_cfg, selector), proof
                    )
                    with patch.object(cloud_auth, "config", return_value=local_cfg):
                        self.granted = []
                        rejected = await local_browser.post(
                            prefix + "/verify", headers=local_headers, json=verification
                        )
                        self.assertEqual(rejected.status_code, 403, rejected.text)
                        self.assertEqual(rejected.json()["detail"]["code"], "project_denied")
                        self.granted = sorted(g._PERMISSIONS)
                        verified = await local_browser.post(
                            prefix + "/verify", headers=local_headers, json=verification
                        )
                        self.assertEqual(verified.status_code, 200, verified.text)
                        self.assertEqual(verified.headers["cache-control"], "no-store")
                        self.assertEqual(verified.json()["project_id"], "first-project")
                        self.assertEqual(verified.json()["location"], "global")
                        self.assertEqual(verified.json()["validation"]["inference"], "unverified")
                        self.assertNotIn("fixture-access", verified.text)
                confirmed = await browser.post(prefix + "/confirm", headers=headers, json=selection)
                self.assertEqual(confirmed.status_code, 200, confirmed.text)
                self.assertNotIn("fixture-access", confirmed.text)
                self.assertNotIn("fixture-refresh", confirmed.text)
                receipt = await browser.get(
                    prefix + "/operations/" + selection["operation_id"], headers=headers
                )
                self.assertEqual(receipt.json(), confirmed.json())
                self.assertEqual(receipt.headers["cache-control"], "no-store")
                disconnect_id = str(uuid4())
                disconnected = await browser.post(
                    prefix + "/disconnect",
                    headers=headers,
                    json={
                        "connection_id": confirmed.json()["connection_id"],
                        "operation_id": disconnect_id,
                    },
                )
                self.assertEqual(disconnected.json()["status"], "applied")
                receipt = await browser.get(
                    prefix + "/operations/" + disconnect_id, headers=headers
                )
                self.assertEqual(receipt.json(), disconnected.json())
                self.assertEqual(self.revoke_calls, 0)
                self.assertEqual(sessions[binding], member)


if __name__ == "__main__":
    unittest.main()
