"""Real offline workspace journal, no provider dispatch or simulated receipt."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx

from sigma import (
    cloud_auth,
    cloud_research,
    cloud_workspaces,
    login_sessions,
    provider_api_key,
    provider_draft_catalog,
    provider_draft_dispatch,
    provider_draft_ledger,
    provider_draft_publication,
    provider_key_draft,
)
from sigma.projects import ProjectError
from sigma.provider_catalog_cache import CatalogCache
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_settings import ProviderSettings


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
        assert cfg.database is not None
        directory = cfg.database.parent / "provider-registration"
        directory.mkdir(mode=0o700, exist_ok=True)
        self.store = ProviderSettings(directory / "provider-settings.sqlite3", explicit_only=True)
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
        self.cache = CatalogCache()

        def catalog_response(request):
            self.assertEqual(request.method, "GET")
            self.assertEqual(
                request.headers["Authorization"], "Bearer synthetic-draft-key-never-sent"
            )
            return httpx.Response(
                200, json={"object": "list", "data": [{"id": "gpt-6-luna"}]}
            )

        _, self.rows = await provider_draft_catalog.discover_draft_catalog(
            self.browser, self.store, self.draft["draft_id"],
            revision=self.draft["revision"], cache=self.cache,
            transport=httpx.MockTransport(catalog_response),
        )
        self.scope = self.rows[0][1].scope
        preview = await provider_draft_catalog.preview_draft_test(
            self.browser, self.store, self.draft["draft_id"],
            revision=self.draft["revision"], cache=self.cache, rows=self.rows,
        )
        self.assertFalse(preview["execution_available"])
        self.draft["revision"] = preview["revision"]
        self.commitment = preview["scope_commitment"]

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
        with self.assertRaises(ProjectError):
            await provider_draft_publication.publish_verified_draft(
                self.browser,
                self.store,
                self.draft["draft_id"],
                revision=self.draft["revision"],
                operation_id=job.operation.operation_id,
            )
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

    async def test_mock_transport_actual_claim_and_settlement(self):
        job = await self.reserve()
        requests = []

        def respond(request):
            requests.append(request)
            self.assertEqual(request.headers["Authorization"], "Bearer synthetic-draft-key-never-sent")
            return httpx.Response(
                200,
                json={
                    "status": "completed",
                    "model": "gpt-6-luna",
                    "output": [
                        {
                            "type": "message",
                            "role": "assistant",
                            "status": "completed",
                            "content": [{"type": "output_text", "text": "OK"}],
                        }
                    ],
                    "usage": {
                        "input_tokens": 20,
                        "output_tokens": 4,
                        "input_tokens_details": {"cached_tokens": 0},
                        "output_tokens_details": {"reasoning_tokens": 2},
                    },
                },
            )

        transport = httpx.MockTransport(respond)
        status = await provider_draft_dispatch.execute_reserved_draft_offline(
            self.browser, self.store, job, self.cache, self.rows, transport=transport
        )
        self.assertEqual(status["status"], "model_responded")
        self.assertTrue(status["physical_receipt_verified"])
        self.assertEqual(len(requests), 1)
        with cloud_research._transaction() as db:
            row = db.execute(
                "SELECT state,funding,charged_units,conflict FROM provider_attempts_v1 "
                "WHERE attempt_id=?",
                (job.attempt_id,),
            ).fetchone()
            self.assertEqual(tuple(row), ("settled", "api_key", 4500, 0))
        self.assertEqual(self.store.selection(self.browser.owner), self.selection)
        async with provider_api_key.credential_fence(self.browser) as credential:
            self.assertIsNone(credential)
        with self.assertRaises(ProjectError):
            await provider_draft_dispatch.execute_reserved_draft_offline(
                self.browser, self.store, job, self.cache, self.rows, transport=transport
            )
        self.assertEqual(len(requests), 1)
        ready = await provider_key_draft.update_key_draft(
            self.browser, self.store, self.draft["draft_id"]
        )
        self.assertEqual(ready["commit_policy"], "automatic")
        self.assertEqual(ready["step"], "commit_ready")
        self.assertTrue(ready["generation_verified"])
        self.assertFalse(ready["committed"])
        # Crash after durable prepare, before settings CAS. Recovery must
        # retain the committed key/PMT and suppress automatic publication.
        with patch.object(self.store, "mutate", side_effect=RuntimeError("fixture crash")):
            with self.assertRaises(RuntimeError):
                await provider_draft_publication.publish_verified_draft(
                    self.browser, self.store, self.draft["draft_id"],
                    revision=self.draft["revision"], operation_id=job.operation.operation_id,
                )
        recovered = await provider_key_draft.update_key_draft(
            self.browser, self.store, self.draft["draft_id"]
        )
        self.assertEqual(recovered["commit_policy"], "retry_only")
        self.assertFalse(recovered["committed"])
        self.assertEqual(self.store.selection(self.browser.owner), self.selection)
        receipt = await provider_draft_publication.publish_verified_draft(
            self.browser,
            self.store,
            self.draft["draft_id"],
            revision=self.draft["revision"],
            operation_id=job.operation.operation_id,
            retry=True,
        )
        self.assertEqual(receipt["status"], "applied")
        self.assertEqual(
            self.store.selection(self.browser.owner).requested, self.draft["connection_id"]
        )
        self.assertEqual(
            self.store.preference(self.browser.owner, self.draft["connection_id"]).model_id,
            "gpt-6-luna",
        )
        async with provider_api_key.credential_fence(self.browser) as credential:
            assert credential is not None
            self.assertEqual(credential.context["token"], "synthetic-draft-key-never-sent")
            self.assertEqual(credential.generation, self.scope.authorization_generation)
        replay = await provider_draft_publication.publish_verified_draft(
            self.browser,
            self.store,
            self.draft["draft_id"],
            revision=self.draft["revision"],
            operation_id=job.operation.operation_id,
        )
        self.assertEqual(replay, receipt)
        self.assertEqual(len(requests), 1)

    async def test_cancel_before_claim_never_sends(self):
        job = await self.reserve()
        await provider_key_draft.update_key_draft(
            self.browser,
            self.store,
            self.draft["draft_id"],
            revision=self.draft["revision"],
            action="cancel",
        )

        def forbidden(_request):
            raise AssertionError("Cancelled draft must not dispatch")

        with self.assertRaises(ProjectError):
            await provider_draft_dispatch.execute_reserved_draft_offline(
                self.browser,
                self.store,
                job,
                self.cache,
                self.rows,
                transport=httpx.MockTransport(forbidden),
            )
        self.assertEqual(
            provider_draft_ledger.original_draft_status(self.browser, job.operation.operation_id),
            {"operation_id": job.operation.operation_id, "status": "unknown"},
        )

    async def test_unknown_transport_retains_original_hold(self):
        job = await self.reserve()
        sends = []

        def timeout(request):
            sends.append(request)
            raise httpx.ReadTimeout("fixture", request=request)

        with self.assertRaises(httpx.ReadTimeout):
            await provider_draft_dispatch.execute_reserved_draft_offline(
                self.browser, self.store, job, self.cache, self.rows,
                transport=httpx.MockTransport(timeout),
            )
        status = provider_draft_ledger.original_draft_status(
            self.browser, job.operation.operation_id
        )
        self.assertEqual(status["status"], "unknown_held")
        self.assertEqual(len(sends), 1)
        with self.assertRaises(ProjectError):
            await provider_draft_publication.publish_verified_draft(
                self.browser, self.store, self.draft["draft_id"],
                revision=self.draft["revision"], operation_id=job.operation.operation_id,
            )
        self.assertEqual(self.store.selection(self.browser.owner), self.selection)
