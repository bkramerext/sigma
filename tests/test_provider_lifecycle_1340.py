"""Offline integrated Gemini credential, session-role and durable claim fences."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import time
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx

from sigma import cloud_auth, cloud_research, cloud_workspaces, gemini_connection, login_sessions
from sigma.inference_adapter import (
    AttemptReceipt,
    InferenceBinding,
    UsageObservation,
    WireAdmission,
)
from sigma.personal_vault import Vault
from sigma.projects import ProjectError
from sigma.provider_admission import AdmissionPolicy, historical_binding
from sigma.provider_lifecycle import BrowserAuthority, GeminiAttemptAuthority
from sigma.provider_vertex_evidence import VertexEntitlement
from sigma.provider_vertex_preflight import PreparedVertexEvidence


class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        key = root / "vault-key"
        key.write_bytes(b"k" * 32)
        key.chmod(0o600)
        self.env = patch.dict(
            os.environ,
            {
                "SIGMA_CLOUD_AUTH_ENABLED": "1",
                "SIGMA_CLOUD_AUTH_LOCAL": "1",
                "SIGMA_CLOUD_AUTH_HOME": str(root / "auth"),
                "SIGMA_CLOUD_PUBLIC_ORIGIN": "http://localhost:9999",
                "SIGMA_CLOUD_ADMIN_CONTACT_EMAIL": "admin@example.invalid",
                "SIGMA_CLOUD_SPONSORED_ENABLED": "1",
                "SIGMA_CLOUD_FORCE_SPONSORED_MODE": "0",
                "SIGMA_CLOUD_USER_TOKEN_BUDGET": "3000000",
                "GOOGLE_OIDC_CLIENT_ID": "100-fixture.apps.googleusercontent.com",
                "GOOGLE_OIDC_CLIENT_SECRET": "fixture",
                "GOOGLE_GEMINI_OAUTH_CLIENT_ID": "200-fixture.apps.googleusercontent.com",
                "GOOGLE_GEMINI_OAUTH_CLIENT_SECRET": "fixture",
                "SIGMA_GEMINI_VAULT_KEY_FILE": str(key),
                "SIGMA_MOCK_AUTH": "0",
            },
            clear=True,
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        cfg = cloud_auth.config()
        assert cfg.database is not None and not cfg.error
        self.auth_path = cfg.database
        self.raw = uuid4().hex
        self.owner = "sigma-owner"
        self.email = "member@example.invalid"
        with cloud_auth._db(cfg) as db:
            db.execute(
                "INSERT INTO grants(kind,value,role,active,updated_at) VALUES ('email',?,'member',1,?)",
                (self.email, cloud_auth._now()),
            )
            login_sessions.issue(
                db, self.raw, self.owner, self.email, cloud_auth._now(), persistent=True
            )
        self.browser = BrowserAuthority.verify(self.raw)
        principal = cloud_auth.resolve_session(self.raw)
        assert principal is not None
        workspace = cloud_workspaces.Workspace(
            "workspace", "subject-hash", root, self.email, self.owner
        )
        workspace_token = cloud_workspaces.bind_workspace(workspace)
        self.addCleanup(cloud_workspaces.reset, workspace_token)
        ledger = patch.object(cloud_research, "_database", return_value=root / "ledger.sqlite")
        ledger.start()
        self.addCleanup(ledger.stop)
        with cloud_research._transaction() as db:
            now = cloud_research._now()
            db.execute(
                "INSERT INTO jobs (session_id,workspace_id,project_id,idempotency_key,"
                "status,created_at,updated_at,process_epoch) VALUES (?,?,?,?,'running',?,?,?)",
                ("job", "workspace", "project", "fixture", now, now, cloud_research._PROCESS_EPOCH),
            )
        vault_root = self.auth_path.parent / "gemini-vault"
        vault_root.mkdir(mode=0o700, exist_ok=True)
        self.vault = Vault(vault_root, key)
        self.oauth = gemini_connection.OAuthConfig(
            "200-fixture.apps.googleusercontent.com",
            "fixture",
            "http://localhost:9999/api/ai/auth/callback/gemini",
        )
        self.client = httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: (_ for _ in ()).throw(AssertionError("No provider call permitted"))
            )
        )
        self.addAsyncCleanup(self.client.aclose)
        self.service = gemini_connection.GeminiService(
            self.owner,
            self.email,
            self.oauth,
            self.vault,
            self.client,
            revalidate=lambda: cloud_auth.resolve_session(self.raw) is not None,
        )
        self.subject = "google-account"
        self.connection = uuid4().hex
        self.generation = uuid4().hex
        self.state = {
            "version": 1,
            "browser_epoch_version": 2,
            "client_id": self.oauth.client_id,
            "accounts": {
                self.subject: {
                    "subject": self.subject,
                    "email": "secondary@example.invalid",
                    "generation": self.generation,
                    "access_token": "fixture-access",
                    "refresh_token": "fixture-refresh",
                    "expires_at": int(time.time()) + 3600,
                }
            },
            "connections": {
                self.connection: {
                    "subject": self.subject,
                    "project_id": "billing-project",
                    "location": "global",
                    "validation": {},
                }
            },
        }
        self.vault.write(self.service._owner, self.state)
        self.binding = InferenceBinding(
            owner=self.owner,
            project="project",
            operation_id="operation",
            attempt_id=uuid4().hex,
            connection_id=self.connection,
            family="vertex",
            kind="gemini",
            funding="google_project",
            inference_principal=self.subject,
            billing_project="billing-project",
            location="global",
            authorization_generation=self.generation,
            model="gemini-3.5-flash",
            effort="high",
        )
        self.policy_calls = 0

    def wire(self, binding: InferenceBinding | None = None) -> WireAdmission:
        body = json.dumps(
            {
                "contents": [{"role": "user", "parts": [{"text": "fixture"}]}],
                "generationConfig": {
                    "maxOutputTokens": 50,
                    "thinkingConfig": {"thinkingLevel": "HIGH"},
                },
            }
        ).encode()
        return WireAdmission(
            binding or self.binding, hashlib.sha256(body).hexdigest(), len(body), 50, body
        )

    async def source(self, wire, lease):
        now = int(time.time())
        return VertexEntitlement(wire.binding, now, now + 60)

    def policy(
        self, wire: WireAdmission, principal: cloud_auth.Principal, prepared: PreparedVertexEvidence
    ) -> AdmissionPolicy:
        self.assertEqual(principal.subject, self.owner)
        self.assertEqual(wire.binding, self.binding)
        self.policy_calls += 1
        # Actual separate auth DB writer cannot revoke while admission holds
        # its transaction; real owner vault refuses a second writer too.
        db = sqlite3.connect(self.auth_path, timeout=0, isolation_level=None)
        try:
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("BEGIN IMMEDIATE")
        finally:
            db.close()
        with (
            self.assertRaises(gemini_connection.GeminiConnectionError),
            self.service._locked(),
        ):
            self.fail("Competing vault writer acquired admission lock")
        bounds = prepared.bounds(wire, now=int(time.time()))
        return AdmissionPolicy(
            "job",
            "workspace",
            bounds.input_tokens,
            bounds.output_tokens,
            10,
            3000000,
            Decimal(10),
            bounds.tariff,
            True,
            session_generation=self.browser.generation,
        )

    def count(self) -> int:
        with cloud_research._connect() as db:
            return int(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0])

    async def test_actual_role_vault_and_claim_fence_then_revocation_settlement(self):
        authority = GeminiAttemptAuthority(
            self.browser, self.policy, entitlement_source=self.source
        )
        lease = await authority.resolve(self.binding)
        # Any reentry into the legacy local auth-mutating helpers would
        # deadlock; make that a direct, deterministic regression assertion.
        with patch.object(
            cloud_auth,
            "local_sponsored_principal",
            side_effect=AssertionError("Auth lock reentry"),
        ):
            await authority.before_dispatch(self.wire(), lease, "winning")
        self.assertEqual(self.policy_calls, 1)
        self.assertEqual(self.count(), 1)
        with cloud_auth._db(cloud_auth.config()) as db:
            db.execute("DELETE FROM sessions WHERE subject=?", (self.owner,))
        with self.assertRaises(ProjectError):
            await authority.before_dispatch(self.wire(), lease, "other")
        receipt = AttemptReceipt("terminal", UsageObservation(30, 20, 0, 10), 200)
        await authority.finish(self.binding, receipt, "other")
        await authority.finish(self.binding, receipt, "winning")
        with cloud_research._connect() as db:
            detail = db.execute("SELECT state FROM provider_attempts_v1").fetchone()
            assert detail is not None
            self.assertEqual(detail["state"], "settled")
        self.assertEqual(historical_binding(self.binding.attempt_id), self.binding)

    async def test_revoke_before_dispatch_cannot_reserve(self):
        authority = GeminiAttemptAuthority(
            self.browser, self.policy, entitlement_source=self.source
        )
        lease = await authority.resolve(self.binding)
        with cloud_auth._db(cloud_auth.config()) as db:
            db.execute("DELETE FROM sessions WHERE subject=?", (self.owner,))
        with self.assertRaises(ProjectError):
            await authority.before_dispatch(self.wire(), lease, "claim")
        self.assertEqual(self.count(), 0)
        self.assertEqual(self.policy_calls, 0)

    async def test_missing_source_denies_before_reservation(self):
        authority = GeminiAttemptAuthority(self.browser, self.policy, entitlement_source=None)
        lease = await authority.resolve(self.binding)
        with self.assertRaisesRegex(ValueError, "No reviewed Vertex entitlement source"):
            await authority.before_dispatch(self.wire(), lease, "claim")
        self.assertEqual(self.count(), 0)
        self.assertEqual(self.policy_calls, 0)

    async def test_revocation_during_source_await_denies(self):
        async def revoke(wire, lease):
            with cloud_auth._db(cloud_auth.config()) as db:
                db.execute("DELETE FROM sessions WHERE subject=?", (self.owner,))
            return await self.source(wire, lease)

        authority = GeminiAttemptAuthority(self.browser, self.policy, entitlement_source=revoke)
        lease = await authority.resolve(self.binding)
        with self.assertRaises(ProjectError):
            await authority.before_dispatch(self.wire(), lease, "claim")
        self.assertEqual(self.count(), 0)
        self.assertEqual(self.policy_calls, 0)

    async def test_changed_generation_or_expiry_cannot_reserve(self):
        authority = GeminiAttemptAuthority(
            self.browser, self.policy, entitlement_source=self.source
        )
        lease = await authority.resolve(self.binding)
        account = self.state["accounts"][self.subject]
        account["generation"] = uuid4().hex
        self.vault.write(self.service._owner, self.state)
        with self.assertRaises(gemini_connection.GeminiConnectionError):
            await authority.before_dispatch(self.wire(), lease, "claim")
        account["generation"] = self.generation
        account["expires_at"] = int(time.time()) - 1
        self.vault.write(self.service._owner, self.state)
        with self.assertRaises(gemini_connection.GeminiConnectionError):
            await authority.before_dispatch(self.wire(), lease, "claim")
        self.assertEqual(self.count(), 0)
        self.assertEqual(self.policy_calls, 0)


if __name__ == "__main__":
    unittest.main()
