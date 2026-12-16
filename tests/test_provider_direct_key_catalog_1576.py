"""Direct API-key catalog isolation and same-key rotation without network I/O."""

from contextlib import asynccontextmanager
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from sigma import cloud_auth, cloud_workspaces, openai_connection, provider_inventory
from sigma.provider_api_key import ApiKeyCredential
from sigma.provider_catalog_cache import CatalogCache
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_routing import ConnectionOption


class DirectKeyCatalogTest(IsolatedAsyncioTestCase):
    async def test_owner_and_generation_fence_same_key_catalog(self):
        from pathlib import Path

        key = "synthetic-not-a-real-api-key"
        owner = BrowserAuthority("owner-a", "browser-a", "proof-a")
        other = BrowserAuthority("owner-b", "browser-b", "proof-b")

        def credential(browser: BrowserAuthority, generation: str) -> ApiKeyCredential:
            return ApiKeyCredential(
                openai_connection.AuthContext(
                    token=key,
                    mode="api_key",
                    status="connected",
                    identity=f"cloud_personal_api_key:{browser.owner}",
                ),
                generation,
            )

        def row(browser: BrowserAuthority, current: ApiKeyCredential):
            scope = provider_inventory.api_key_scope(browser.owner, current)
            return provider_inventory.DiscoveredConnection(
                ConnectionOption(
                    browser.owner,
                    scope.connection_id,
                    "chatgpt",
                    "available",
                    True,
                    connection_method="api_key",
                ),
                scope,
            )

        active = {
            owner.owner: credential(owner, "a" * 32),
            other.owner: credential(other, "b" * 32),
        }

        @asynccontextmanager
        async def fence(browser: BrowserAuthority):
            yield active[browser.owner]

        def workspace(browser: BrowserAuthority):
            return cloud_workspaces.Workspace(
                browser.owner,
                browser.owner,
                Path("/unused-fixture"),
                verified_subject=browser.owner,
            )

        cache = CatalogCache()
        first = row(owner, active[owner.owner])
        upstream = AsyncMock(
            return_value=openai_connection._CatalogResult(
                {"status": "connected"}, {"gpt-6.1-sol"}
            )
        )
        with (
            patch.object(provider_inventory, "api_key_fence", side_effect=fence),
            patch.object(openai_connection, "_check", upstream),
            patch.object(
                provider_inventory,
                "models",
                side_effect=AssertionError("Legacy token-keyed cache must not be used"),
            ),
            patch.object(
                cloud_auth,
                "verified_provider_session_generation",
                side_effect=lambda proof: {
                    owner.proof: owner.generation,
                    other.proof: other.generation,
                }[proof],
            ),
            patch.object(cloud_workspaces, "current", return_value=workspace(owner)) as current,
        ):
            before = await provider_inventory.discover_catalog(owner, first, cache)
            again = await provider_inventory.discover_catalog(owner, first, cache)
            self.assertIs(before, again)
            self.assertEqual(upstream.await_count, 1)
            self.assertTrue(any(evidence.admission_eligible for _, evidence in before))
            self.assertFalse(any(evidence.access_verified for _, evidence in before))
            active[owner.owner] = credential(owner, "c" * 32)
            rotated = row(owner, active[owner.owner])
            with self.assertRaises(ValueError):
                await provider_inventory.discover_catalog(owner, first, cache)
            upstream.return_value = openai_connection._CatalogResult({"status": "limited"})
            after = await provider_inventory.discover_catalog(owner, rotated, cache)
            self.assertEqual(upstream.await_count, 2)
            self.assertTrue(all(evidence.health == "temporarily_throttled" for _, evidence in after))
            self.assertFalse(any(evidence.admission_eligible for _, evidence in after))
            current.return_value = workspace(other)
            upstream.return_value = openai_connection._CatalogResult(
                {"status": "connected"}, {"gpt-6.1-sol"}
            )
            other_rows = await provider_inventory.discover_catalog(
                other, row(other, active[other.owner]), cache
            )
            self.assertEqual(upstream.await_count, 3)
            self.assertTrue(all(evidence.scope.owner == other.owner for _, evidence in other_rows))
            self.assertTrue(any(evidence.admission_eligible for _, evidence in other_rows))
