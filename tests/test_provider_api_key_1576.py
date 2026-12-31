"""Offline regression of the registered direct key owner-store extension."""

from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from sigma import ai_store, cloud_workspaces, provider_api_key
from sigma.projects import ProjectError
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_settings import ProviderSettings


class RegisteredApiKeyTest(IsolatedAsyncioTestCase):
    async def test_rotation_removal_and_owner_isolation(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            owner = BrowserAuthority("owner-a", "browser-a", "proof-a")
            other = BrowserAuthority("owner-b", "browser-b", "proof-b")
            for browser in (owner, other):
                (root / browser.owner).mkdir(mode=0o700)
            store = ProviderSettings(root / "settings.sqlite3", explicit_only=True)
            selected = store.initialize(owner.owner)
            other_selected = store.initialize(other.owner)

            def workspace(browser: BrowserAuthority):
                return cloud_workspaces.Workspace(
                    browser.owner,
                    browser.owner,
                    root / browser.owner,
                    verified_subject=browser.owner,
                )

            with (
                patch.object(provider_api_key, "_workspace", side_effect=workspace),
                patch.object(provider_api_key, "role_fence", return_value=nullcontext()),
                patch.object(provider_api_key, "_require_configuration_allowed"),
                patch.object(
                    ai_store, "personal_directory_for_subject", side_effect=lambda s: root / s
                ),
            ):
                # Existing local key, billing choice and account stay intact.
                async with ai_store.transaction_at(root / owner.owner) as state:
                    state["api_key"] = "legacy-fixture-not-a-real-key"
                    state["mode"] = "chatgpt"
                self.assertEqual(
                    await provider_api_key.key_status(owner),
                    {"configured": False, "revision": "0", "key_length": 0},
                )
                synthetic = "synthetic-test-only-not-a-real-key"
                first = await provider_api_key.configure_key(
                    owner,
                    store,
                    key=synthetic,
                    expected_revision=selected.revision,
                    expected_key_revision="0",
                )
                self.assertTrue(first["configured"])
                self.assertEqual(first["key_length"], len(synthetic))
                self.assertEqual(await provider_api_key.key_status(owner), first)
                self.assertNotIn(synthetic, repr(first))
                self.assertEqual(
                    await provider_api_key.key_status(other),
                    {"configured": False, "revision": "0", "key_length": 0},
                )
                async with provider_api_key.credential_fence(owner) as credential:
                    assert credential is not None
                    self.assertEqual(credential.context["token"], synthetic)
                    self.assertEqual(credential.generation, first["revision"])
                    self.assertNotIn(synthetic, repr(credential))
                async with provider_api_key.credential_fence(other) as credential:
                    self.assertIsNone(credential)
                with self.assertRaises(ProjectError):
                    await provider_api_key.configure_key(
                        owner,
                        store,
                        key=None,
                        expected_revision=selected.revision,
                        expected_key_revision="0",
                    )
                with self.assertRaises(ProjectError):
                    await provider_api_key.configure_key(
                        owner,
                        store,
                        key=None,
                        expected_revision="0",
                        expected_key_revision=first["revision"],
                    )
                rotated = await provider_api_key.configure_key(
                    owner,
                    store,
                    key=synthetic,
                    expected_revision=selected.revision,
                    expected_key_revision=first["revision"],
                )
                self.assertNotEqual(first["revision"], rotated["revision"])
                removed = await provider_api_key.configure_key(
                    owner,
                    store,
                    key=None,
                    expected_revision=selected.revision,
                    expected_key_revision=rotated["revision"],
                )
                self.assertFalse(removed["configured"])
                self.assertNotEqual(removed["revision"], "0")
                async with provider_api_key.credential_fence(owner) as credential:
                    self.assertIsNone(credential)
                restored = await provider_api_key.configure_key(
                    owner,
                    store,
                    key=synthetic,
                    expected_revision=selected.revision,
                    expected_key_revision=removed["revision"],
                )
                self.assertNotIn(restored["revision"], (first["revision"], rotated["revision"]))
                self.assertEqual(store.selection(owner.owner), selected)
                self.assertEqual(store.selection(other.owner), other_selected)
                async with ai_store.transaction_at(root / owner.owner) as state:
                    self.assertEqual(state["mode"], "chatgpt")
                    self.assertEqual(state["api_key"], "legacy-fixture-not-a-real-key")
                with self.assertRaises(ProjectError) as failure:
                    await provider_api_key.configure_key(
                        owner,
                        store,
                        key="invalid key",
                        expected_revision=selected.revision,
                        expected_key_revision=restored["revision"],
                    )
                self.assertNotIn("invalid key", str(failure.exception))
