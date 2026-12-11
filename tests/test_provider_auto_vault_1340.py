"""Offline Auto priority race with the actual encrypted Gemini vault and signed-in registry."""

import unittest
from uuid import uuid4

import test_registered_gemini_paper_http_1341 as gemini_fixture

from sigma import cloud_research, cloud_workspaces, gemini_connection, projects
from sigma.provider_inventory import opaque_connection_id


class RegisteredAutoVaultTests(unittest.IsolatedAsyncioTestCase):
    async def test_auto_rechecks_competing_vault_before_sponsored_claim(self):
        fixture = gemini_fixture.make_gemini_fixture()
        try:
            await fixture.asyncSetUp()
            vertex = fixture.connection
            workspace = cloud_workspaces.current()
            assert workspace is not None
            sponsor = opaque_connection_id(
                fixture.owner, "chatgpt_sponsored", "cloud_service_api_key:owner-hash"
            )
            # Use the existing sponsor-only fixture to save the reviewed preference.
            fixture.connection = sponsor
            await fixture.select()
            fixture.connection = vertex
            await fixture.select_gemini()
            registration = fixture.registration
            store = registration.store
            saved = store.initialize(fixture.owner)
            result = store.mutate(
                fixture.owner,
                fixture.browser.generation,
                str(uuid4()),
                action="select",
                expected_revision=saved.revision,
                connection_id=None,
                verified_connections={vertex: "gemini", sponsor: "chatgpt_sponsored"},
            )
            self.assertEqual(result["status"], "applied")
            # Proof visibility changes after the original sponsored lease was resolved.
            # The immutable underlying signed fixture remains cryptographically checked.
            proof_visible = False
            verifier = registration._vertex_scope_verifier
            assert verifier is not None

            def verify(scope, project_id=None):
                return proof_visible and verifier(scope, project_id)

            registration._vertex_scope_verifier = verify
            resolver = registration._resolver(fixture.browser)
            stale = await resolver.route(fixture.request)
            self.assertEqual(stale.binding.connection_id, sponsor)
            lease = await stale.authority.resolve(stale.binding)
            proof_visible = True
            with self.assertRaisesRegex(projects.ProjectError, "Saved provider selection changed"):
                await stale.authority.before_dispatch(fixture.wire(stale.binding), lease, "stale")
            with cloud_research._transaction() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)

            fresh = await resolver.route(fixture.request)
            self.assertEqual(fresh.binding.connection_id, vertex)
            fresh_lease = await fresh.authority.resolve(fresh.binding)
            self.assertEqual(fresh_lease.binding, fresh.binding)
            # Real disconnect serializes with the same owner vault writer lock.
            async with gemini_connection.service_for_verified_principal(
                fixture.principal, browser_binding=fixture.raw
            ) as service:
                await service.disconnect(vertex, fixture.raw, operation_id=str(uuid4()))
            # A fresh operation may now select the remaining provider. It never
            # changes the already resolved Vertex binding or silently sends it.
            successor = await resolver.route(fixture.request)
            self.assertEqual(successor.binding.connection_id, sponsor)
            self.assertEqual(fresh.binding.connection_id, vertex)
            with cloud_research._transaction() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)
        finally:
            try:
                if hasattr(fixture, "google"):
                    await fixture.google.client.aclose()
                    fixture.google.tmp.cleanup()
            finally:
                fixture.doCleanups()


if __name__ == "__main__":
    unittest.main()
