"""Reversible draft storage using real settings and owner files, offline."""

from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from sigma import ai_store, cloud_workspaces, provider_api_key, provider_key_draft
from sigma.projects import ProjectError
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_settings import ProviderSettings


class KeyDraftTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.browser = BrowserAuthority("owner", "session", "proof")
        self.other = BrowserAuthority("other", "session-other", "proof-other")
        for browser in (self.browser, self.other):
            (self.root / browser.owner).mkdir(mode=0o700)
        self.store = ProviderSettings(self.root / "settings.sqlite3", explicit_only=True)
        self.selection = self.store.initialize(self.browser.owner)
        self.store.initialize(self.other.owner)
        self.key = "synthetic-existing-test-key-only"
        self.replacement = "synthetic-replacement-test-key-only"

        def workspace(browser):
            return cloud_workspaces.Workspace(
                browser.owner,
                browser.owner,
                self.root / browser.owner,
                verified_subject=browser.owner,
            )

        for fixture in (
            patch.object(provider_api_key, "_workspace", side_effect=workspace),
            patch.object(provider_api_key, "role_fence", return_value=nullcontext()),
            patch.object(provider_api_key, "_require_configuration_allowed"),
            patch.object(
                ai_store, "personal_directory_for_subject", side_effect=lambda s: self.root / s
            ),
        ):
            fixture.start()
            self.addCleanup(fixture.stop)
        current = await provider_api_key.configure_key(
            self.browser,
            self.store,
            key=self.key,
            expected_revision=self.selection.revision,
            expected_key_revision="0",
        )
        self.key_revision = current["revision"]

    async def begin(self, **changes):
        arguments = {
            "slot": "primary",
            "key": self.replacement,
            "expected_revision": self.selection.revision,
            "expected_key_revision": self.key_revision,
            **changes,
        }
        return await provider_key_draft.begin_key_draft(self.browser, self.store, **arguments)

    async def update(self, draft, **changes):
        return await provider_key_draft.update_key_draft(
            self.browser, self.store, draft["draft_id"], revision=draft["revision"], **changes
        )

    async def assert_committed_unchanged(self):
        self.assertEqual(self.store.selection(self.browser.owner), self.selection)
        async with provider_api_key.credential_fence(self.browser) as credential:
            assert credential is not None
            self.assertEqual(credential.context["token"], self.key)
            self.assertEqual(credential.generation, self.key_revision)

    async def test_cancel_back_and_restart_preserve_old_key(self):
        draft = await self.begin()
        self.assertEqual(draft["step"], "model_selection")
        self.assertNotIn(self.replacement, repr(draft))
        self.assertNotIn("test", draft["actions"])
        self.assertNotIn("commit", draft["actions"])
        await self.assert_committed_unchanged()
        selected = await self.update(draft, action="choose_model", model="gpt-6-luna", effort="low")
        self.assertEqual(selected["maximum_reviewed_liability_usd"], "0.001792")
        self.assertFalse(selected["execution_available"])
        self.assertFalse(selected["generation_verified"])
        self.assertEqual(selected["operation_id"], draft["operation_id"])
        with self.assertRaises(ProjectError):
            await self.update(draft, action="cancel")
        with self.assertRaises(ProjectError):
            await self.update(selected, action="commit")
        backed = await self.update(selected, action="back")
        self.assertEqual(backed["step"], "model_selection")
        self.assertIsNone(backed["model"])
        cancelled = await self.update(backed, action="cancel")
        self.assertEqual(cancelled["step"], "cancelled")
        reopened = ProviderSettings(self.root / "settings.sqlite3", explicit_only=True)
        after = await provider_key_draft.update_key_draft(
            self.browser, reopened, draft["draft_id"]
        )
        self.assertEqual(after, cancelled)
        self.assertEqual(after["operation_id"], draft["operation_id"])
        async with ai_store.transaction_at(self.root / self.browser.owner) as state:
            saved = state[provider_key_draft._DRAFTS][draft["draft_id"]]
            self.assertNotIn("token", saved)
        await self.assert_committed_unchanged()

    async def test_owner_session_and_expiry(self):
        draft = await self.begin()
        for browser in (
            self.other,
            BrowserAuthority(self.browser.owner, "another-session", "another-proof"),
        ):
            with self.assertRaises(ProjectError):
                await provider_key_draft.update_key_draft(
                    browser, self.store, draft["draft_id"]
                )
        with patch.object(provider_key_draft.time, "time", return_value=10**12):
            expired = await self.update(draft)
        self.assertEqual(expired["step"], "expired")
        self.assertEqual(expired["operation_id"], draft["operation_id"])
        self.assertEqual(expired["actions"], [])
        await self.assert_committed_unchanged()

    async def test_rotation_invalidates_draft_even_same_key(self):
        draft = await self.begin()
        changed = await provider_api_key.configure_key(
            self.browser,
            self.store,
            key=self.key,
            expected_revision=self.selection.revision,
            expected_key_revision=self.key_revision,
        )
        self.assertNotEqual(changed["revision"], self.key_revision)
        stale = await self.update(draft)
        self.assertEqual(stale["step"], "stale")
        self.assertFalse(stale["credential_configured"])
        self.assertEqual(stale["operation_id"], draft["operation_id"])

    async def test_shared_rotation_denied_and_selection_cas(self):
        draft = await self.begin()
        receipt = self.store.mutate(
            self.browser.owner,
            self.browser.generation,
            "select-secondary",
            action="select",
            expected_revision=self.selection.revision,
            connection_id=draft["connection_id"],
            verified_connections={draft["connection_id"]: "chatgpt"},
            slot="secondary",
        )
        self.assertEqual(receipt["status"], "applied")
        stale = await self.update(draft)
        self.assertEqual(stale["step"], "stale")
        self.selection = self.store.selection(self.browser.owner)
        with self.assertRaises(ProjectError):
            await self.begin()
        reused = await self.begin(key=None)
        self.assertEqual(reused["step"], "model_selection")
        await self.assert_committed_unchanged()
