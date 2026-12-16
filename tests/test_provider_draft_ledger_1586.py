"""Real offline workspace journal, no provider dispatch or simulated receipt."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from sigma import (
    ai_store,
    cloud_auth,
    cloud_research,
    cloud_workspaces,
    login_sessions,
    provider_draft_ledger,
    provider_key_draft,
)
from sigma.projects import ProjectError
from sigma.provider_catalog_cache import CatalogCache
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_routing import CatalogScope, ModelEvidence, ReviewedCapability
from sigma.provider_settings import ProviderSettings
from sigma.provider_workspace_operations import semantic_digest


class DraftJournalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        env = patch.dict(
            os.environ,
            {
                "SIGMA_CLOUD_AUTH_ENABLED": "1",
                "SIGMA_CLOUD_AUTH_LOCAL": "1",
                "SIGMA_CLOUD_AUTH_HOME": str(root / "auth"),
                "SIGMA_CLOUD_PUBLIC_ORIGIN": "http://localhost:9999",
                "SIGMA_CLOUD_ADMIN_CONTACT_EMAIL": "admin@example.invalid",
                "SIGMA_AUTH_HOME": str(root / "credential-store"),
                "SIGMA_MOCK_AUTH": "0",
            },
            clear=True,
        )
        env.start()
        self.addCleanup(env.stop)
        cfg = cloud_auth.config()
        raw = uuid4().hex
        owner, email = "signed-in-draft-owner", "draft@example.invalid"
        with cloud_auth._db(cfg) as db:
            db.execute(
                "INSERT INTO grants(kind,value,role,active,updated_at) VALUES ('email',?,'member',1,?)",
                (email, cloud_auth._now()),
            )
            login_sessions.issue(db, raw, owner, email, cloud_auth._now(), persistent=True)
        self.browser = BrowserAuthority.verify(raw)
        principal = cloud_auth.resolve_session(raw)
        self.workspace = cloud_workspaces.Workspace("workspace", "owner-hash", root, email, owner)
        token = cloud_workspaces.bind_workspace(self.workspace)
        self.addCleanup(cloud_workspaces.reset, token)
        for target, name, value in (
            (cloud_auth, "current_principal", principal),
            (cloud_workspaces, "storage_root", root),
        ):
            fixture = patch.object(target, name, return_value=value)
            fixture.start()
            self.addCleanup(fixture.stop)
        self.store = ProviderSettings(root / "settings.sqlite3", explicit_only=True)
        self.selection = self.store.initialize(owner)
        draft = await provider_key_draft.begin_key_draft(
            self.browser,
            self.store,
            slot="primary",
            key="synthetic-draft-key-never-sent",
            expected_revision=self.selection.revision,
            expected_key_revision="0",
        )
        self.draft = await provider_key_draft.update_key_draft(
            self.browser,
            self.store,
            draft["draft_id"],
            action="choose_model",
            revision=draft["revision"],
            model="gpt-6-luna",
            effort="low",
        )
        path = ai_store.personal_directory_for_subject(owner)
        async with ai_store.transaction_at(path) as state:
            saved = state[provider_key_draft._DRAFTS][self.draft["draft_id"]]
            binding = provider_draft_ledger._binding(self.browser, saved)
            self.commitment = semantic_digest(provider_draft_ledger._intent(self.browser, saved))
        self.scope = CatalogScope(
            owner,
            binding.connection_id,
            "openai",
            binding.inference_principal,
            None,
            None,
            binding.authorization_generation,
            "openai-reviewed-2026-10-23",
        )
        self.cache = CatalogCache()

        async def load():
            return (
                (
                    ReviewedCapability("gpt-6-luna", "Luna", (("low", "Low"),), True, True),
                    ModelEvidence(
                        self.scope,
                        "gpt-6-luna",
                        True,
                        False,
                        "available",
                        admission_eligible=True,
                    ),
                ),
            )

        self.rows = await self.cache.get(self.scope, load)

    async def reserve(self, **changes):
        arguments = {
            "revision": self.draft["revision"],
            "operation_id": self.draft["operation_id"],
            "consented": True,
            "scope_commitment": self.commitment,
            "cache": self.cache,
            "catalog_rows": self.rows,
            **changes,
        }
        return await provider_draft_ledger.reserve_draft_diagnostic(
            self.browser, self.store, self.draft["draft_id"], **arguments
        )

    async def test_real_prebound_journal_without_claim_or_success(self):
        with self.assertRaises(ProjectError):
            await self.reserve(consented=False)
        with self.assertRaises(ProjectError):
            await self.reserve(scope_commitment="wrong")
        job = await self.reserve()
        self.assertEqual(job.operation.operation_id, self.draft["operation_id"])
        self.assertEqual(
            provider_draft_ledger.original_draft_status(self.browser, job.operation.operation_id),
            {"operation_id": job.operation.operation_id, "status": "unknown"},
        )
        with self.assertRaises(ProjectError):
            await self.reserve()
        with cloud_research._transaction() as db:
            row = db.execute(
                "SELECT attempt_id,result FROM admitted_workspace_operations_v1 "
                "WHERE operation_id=?",
                (job.operation.operation_id,),
            ).fetchone()
            self.assertEqual(tuple(row), (job.attempt_id, None))
            self.assertIsNone(db.execute(
                "SELECT 1 FROM calls WHERE session_id=?", (job.job_id,)
            ).fetchone())
        self.assertEqual(self.store.selection(self.browser.owner), self.selection)
        reopened = await provider_key_draft.update_key_draft(
            self.browser, self.store, self.draft["draft_id"]
        )
        self.assertEqual(reopened["recovery"]["operation_id"], job.operation.operation_id)
        self.assertNotIn("back", reopened["actions"])
        self.assertFalse(reopened["generation_verified"])
        self.assertEqual(reopened["commit_policy"], "none")
