"""Offline Auto priority race with the actual encrypted Gemini vault and signed-in registry."""

import hashlib
import unittest
from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import httpx2
import test_registered_gemini_paper_http_1341 as gemini_fixture
from pydantic_ai import ModelRequest

from sigma import (
    cloud_research,
    cloud_workspaces,
    gemini_connection,
    projects,
    research_role_ingress,
)
from sigma.inference_adapter import AttemptReceipt, Limits, UsageObservation, WireAdmission
from sigma.inference_vertex import dispatch_vertex
from sigma.provider_inventory import opaque_connection_id, reviewed_vertex_capability
from sigma.provider_registration import ExecutionBudget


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
            budget = ExecutionBudget(
                4, 20000000, Decimal(100), "all_provider", Limits(30, 4000000, 2000000, 65536)
            )
            request = replace(
                fixture.request,
                call_limit=budget.call_limit,
                token_limit=budget.token_limit,
                cost_limit=budget.cost_limit,
                cost_scope=budget.cost_scope,
            )
            jobs = registration.research_jobs(fixture.browser, budget=budget, funding="sponsored")
            record = {
                "id": fixture.run_id,
                "project_id": fixture.view.project.id,
                "project_path": fixture.view.path,
                "idempotency_key": "auto-vault-fixture",
                "inference_admission_version": research_role_ingress.VERSION,
                "status": "interrupted",
            }
            with cloud_research._transaction() as db:
                db.execute("DELETE FROM jobs WHERE session_id=?", (fixture.run_id,))
            self.assertTrue(jobs.prepare_and_claim(fixture.view.path, record, 1))
            stale = await resolver.route(request)
            self.assertEqual(stale.binding.connection_id, sponsor)
            lease = await stale.authority.resolve(stale.binding)
            proof_visible = True
            with self.assertRaisesRegex(projects.ProjectError, "Saved provider selection changed"):
                await stale.authority.before_dispatch(fixture.wire(stale.binding), lease, "stale")
            with cloud_research._transaction() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)

            fresh = await resolver.route(request)
            sends: list[httpx2.Request] = []

            async def handler(native_request: httpx2.Request):
                sends.append(native_request)
                self.assertIn("/projects/first-project/locations/global/", native_request.url.path)
                return httpx2.Response(
                    200,
                    json={
                        "responseId": fresh.binding.attempt_id,
                        "modelVersion": fresh.binding.model,
                        "candidates": [
                            {
                                "content": {"role": "model", "parts": [{"text": "accepted"}]},
                                "finishReason": "STOP",
                            }
                        ],
                        "usageMetadata": {
                            "promptTokenCount": 100,
                            "candidatesTokenCount": 10,
                            "thoughtsTokenCount": 0,
                            "cachedContentTokenCount": 0,
                            "totalTokenCount": 110,
                        },
                    },
                )

            self.assertEqual(
                await dispatch_vertex(
                    fresh.binding,
                    capability=reviewed_vertex_capability(fresh.binding),
                    messages=[ModelRequest.user_text_prompt("Fixture")],
                    schema=None,
                    limits=budget.limits,
                    authority=fresh.authority,
                    transport=httpx2.MockTransport(handler),
                ),
                "accepted",
            )
            self.assertEqual(len(sends), 1)
            fresh = await resolver.route(request)
            self.assertEqual(fresh.binding.connection_id, vertex)
            fresh_lease = await fresh.authority.resolve(fresh.binding)
            self.assertEqual(fresh_lease.binding, fresh.binding)
            body = sends[0].content
            wire = WireAdmission(
                fresh.binding,
                hashlib.sha256(body).hexdigest(),
                len(body),
                budget.limits.output_tokens,
                body,
            )
            proof_visible = False
            with self.assertRaisesRegex(projects.ProjectError, "entitlement expired or changed"):
                await fresh.authority.before_dispatch(wire, fresh_lease, "stale-vertex")
            proof_visible = True
            # Real disconnect serializes with the same owner vault writer lock.
            assert fixture.principal is not None
            async with gemini_connection.service_for_verified_principal(
                fixture.principal, browser_binding=fixture.raw
            ) as service:
                await service.disconnect(vertex, fixture.raw, operation_id=str(uuid4()))
            # A fresh operation may now select the remaining provider. It never
            # changes the already resolved Vertex binding or silently sends it.
            with self.assertRaises(gemini_connection.GeminiConnectionError):
                await fresh.authority.before_dispatch(wire, fresh_lease, "disconnected-vertex")
            successor = await resolver.route(request)
            self.assertEqual(successor.binding.connection_id, sponsor)
            self.assertEqual(fresh.binding.connection_id, vertex)
            successor_lease = await successor.authority.resolve(successor.binding)
            await successor.authority.before_dispatch(
                fixture.wire(successor.binding), successor_lease, "fresh-sponsor"
            )
            await successor.authority.finish(
                successor.binding,
                AttemptReceipt("terminal", UsageObservation(100, 10, 0, 0)),
                "fresh-sponsor",
            )
            jobs.finish(fixture.view.path, record)
            with cloud_research._transaction() as db:
                rows = db.execute(
                    "SELECT funding,state FROM provider_attempts_v1 ORDER BY funding"
                ).fetchall()
                self.assertEqual(
                    [tuple(row) for row in rows],
                    [("google_project", "settled"), ("sponsored", "settled")],
                )
        finally:
            try:
                if hasattr(fixture, "google"):
                    await fixture.google.client.aclose()
                    fixture.google.tmp.cleanup()
            finally:
                fixture.doCleanups()


if __name__ == "__main__":
    unittest.main()
