"""Registered provider selection boundaries, not simulated provider parity."""

import unittest
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi import FastAPI
from test_provider_sponsored_route_1340 import SponsoredRouteTests

from sigma import cloud_auth, cloud_research, projects
from sigma.inference_adapter import Limits
from sigma.provider_registration import ExecutionBudget
from sigma.research_role_scheduler import RoleIdentity


class RegisteredProviderBoundaryTests(SponsoredRouteTests):
    async def test_explicit_unavailable_history_never_falls_back_to_sponsor(self):
        old_route = await self.select()
        old_lease = await old_route.authority.resolve(old_route.binding)
        app = FastAPI()
        app.include_router(self.registration.router())
        budget = ExecutionBudget(4, 100000, Decimal("0.25"), "metered", Limits(10, 4096, 4096, 50))
        research = self.registration.research_resolver(self.browser, budget)
        paper = self.registration.paper_selection(self.browser)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost:9999"
        ) as client:
            with patch.object(cloud_auth, "_raw_session", return_value=self.raw):
                for kind, historical_id in (
                    ("gemini", "formerly-authorized-gemini"),
                    ("chatgpt", "formerly-authorized-personal"),
                ):
                    before = (await client.get("/api/ai/providers")).json()
                    # Seed a historical settings receipt, not current catalog or
                    # credential authority. Every subsequent read and route
                    # uses real registration with current account inventory.
                    saved = self.store.mutate(
                        self.owner,
                        self.browser.generation,
                        str(uuid4()),
                        action="select",
                        expected_revision=before["revision"],
                        connection_id=historical_id,
                        verified_connections={historical_id: kind},
                    )
                    self.assertEqual(saved["status"], "applied")
                    response = await client.get("/api/ai/providers")
                    self.assertEqual(response.status_code, 200)
                    inventory = response.json()
                    self.assertEqual(inventory["requested_connection_id"], historical_id)
                    self.assertIsNone(inventory["effective_connection_id"])
                    self.assertEqual(
                        inventory["unavailable_reason"], "explicit_connection_unavailable"
                    )
                    self.assertIn(
                        self.connection,
                        [
                            row["connection_id"]
                            for row in inventory["connections"]
                            if row["availability"] == "available"
                        ],
                    )
                    identity = RoleIdentity(
                        self.view.path,
                        self.view.project.id,
                        self.run_id,
                        "strategy",
                        "investigator",
                        1,
                        uuid4().hex,
                    )
                    with self.assertRaisesRegex(
                        ValueError, "Select an authorized provider connection"
                    ):
                        await research(identity)
                    with self.assertRaisesRegex(
                        ValueError, "Select an authorized provider connection"
                    ):
                        await paper(self.view.project.id, self.view.path)
                    with self.assertRaisesRegex(
                        projects.ProjectError, "Saved provider selection changed"
                    ):
                        await old_route.authority.before_dispatch(
                            self.wire(old_route.binding), old_lease, "stale-selection"
                        )
                    with cloud_research._transaction() as db:
                        self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)
                    # An explicit user decision is required to switch payer.
                    response = await client.post(
                        "/api/ai/providers/select",
                        json={
                            "operation_id": str(uuid4()),
                            "expected_revision": inventory["revision"],
                            "connection_id": self.connection,
                        },
                        headers={"Origin": "http://localhost:9999"},
                    )
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json()["status"], "applied")
                    selected = await paper(self.view.project.id, self.view.path)
                    self.assertEqual(selected.connection_id, self.connection)
                    fresh = await research(identity)
                    self.assertEqual(fresh.binding.connection_id, self.connection)
                    self.assertEqual(fresh.binding.funding, "sponsored")
                    self.assertEqual(fresh.binding.attempt_id, identity.attempt_id)
                    with cloud_research._transaction() as db:
                        self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)


if __name__ == "__main__":
    suite = unittest.TestSuite(
        [
            RegisteredProviderBoundaryTests(
                "test_explicit_unavailable_history_never_falls_back_to_sponsor"
            )
        ]
    )
    if not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful():
        raise SystemExit(1)
