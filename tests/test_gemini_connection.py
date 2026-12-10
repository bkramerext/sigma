"""Provider-free Gemini OAuth and project lifecycle regressions."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from sigma import gemini_connection as g
from sigma.personal_vault import Vault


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
        self.jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.signing.public_key()))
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
        if url == g._TOKEN:
            payload = parse_qs(request.content.decode())
            self.assertEqual(payload["client_id"], ["fixture-client"])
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
        if url == g._REVOKE:
            self.revoke_calls += 1
            return httpx.Response(200)
        self.assertIn(request.headers["Authorization"], {"Bearer fixture-access", "Bearer fixture-refreshed"})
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
                json={"projectId": url.rsplit("/", 1)[1], "name": "projects/123", "state": "ACTIVE"},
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
        self.assertEqual(self.service.status(self.browser, state)["pending_id"], result["pending_id"])
        self.assertEqual(self.other.status(self.browser, state)["status"], "expired")
        return result["pending_id"]

    async def test_singleton_requires_confirmation_secondary_account_and_encrypted_storage(self):
        pending = await self.pending()
        projects = await self.service.projects(pending, self.browser)
        self.assertEqual(len(projects["projects"]), 1)
        self.assertTrue(projects["confirmation_required"])
        self.assertEqual(self.service.connections(), [])
        with self.assertRaises(g.GeminiConnectionError):
            await self.other.confirm(pending, self.browser, "first-project", "global")
        public = await self.service.confirm(pending, self.browser, "first-project", "global")
        self.assertEqual(public["validation"]["inference"], "unverified")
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
            await self.service.confirm(pending, self.browser, "first-project", "global")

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
        self.assertEqual([row["project_id"] for row in projects["projects"]], ["first-project", "second-project"])
        self.list_denied = True
        projects = await self.service.projects(pending, self.browser)
        self.assertEqual(projects["discovery_status"], "unavailable")
        self.assertTrue(projects["manual_allowed"])
        self.granted = []
        with self.assertRaises(g.GeminiConnectionError) as denied:
            await self.service.confirm(pending, self.browser, "manual-project", "us")
        self.assertEqual(denied.exception.code, "project_denied")
        self.granted = sorted(g._PERMISSIONS)
        self.vertex_enabled = False
        with self.assertRaises(g.GeminiConnectionError):
            await self.service.confirm(pending, self.browser, "manual-project", "us")
        self.vertex_enabled = True
        self.billing_enabled = False
        with self.assertRaises(g.GeminiConnectionError):
            await self.service.confirm(pending, self.browser, "manual-project", "us")
        self.billing_enabled = True
        self.assertEqual(self.service.connections(), [])
        result = await self.service.confirm(pending, self.browser, "manual-project", "us")
        self.assertEqual(result["project_id"], "manual-project")

    async def test_refresh_rotation_generation_and_disconnect(self):
        pending = await self.pending()
        public = await self.service.confirm(pending, self.browser, "first-project", "global")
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
            await self.other.disconnect(identifier)
        result = await self.service.disconnect(identifier)
        self.assertTrue(result["remote_revoked"])
        self.assertEqual(self.revoke_calls, 1)
        self.assertEqual(self.service.connections(), [])
        with self.assertRaises(g.GeminiConnectionError):
            await self.service.access(identifier)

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
        self.assertTrue(cancelled["remote_revoked"])
        pending = await self.pending()
        public = await self.service.confirm(pending, self.browser, "first-project", "global")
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
        await self.service.confirm(pending, self.browser, "first-project", "global")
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
        self.assertTrue(result["remote_revoked"])
        self.assertEqual(self.service.status(self.browser, state)["status"], "expired")
        self.assertEqual(self.service.connections(), [])


if __name__ == "__main__":
    unittest.main()
