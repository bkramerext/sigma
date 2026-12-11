"""Actual registered research auxiliary authority; offline claim and receipt only."""

import unittest
from decimal import Decimal
from uuid import uuid4

import test_provider_sponsored_route_1340 as sponsored_fixture

from sigma import cloud_auth, cloud_research, projects, research_role_ingress
from sigma.inference_adapter import AttemptReceipt, Limits, UsageObservation
from sigma.provider_project_fence import ExecutionIdentity
from sigma.provider_registration import ExecutionBudget
from sigma.provider_research_auxiliary import (
    ResearchAuxiliaryIntent,
    research_auxiliary_scope,
)
from sigma.provider_resolver import AttemptRequest


class RegisteredAuxiliaryTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = sponsored_fixture.SponsoredRouteTests.asyncSetUp
    select = sponsored_fixture.SponsoredRouteTests.select
    wire = sponsored_fixture.SponsoredRouteTests.wire

    async def _prepare(self):
        await self.select()
        budget = ExecutionBudget(4, 100000, Decimal("0.25"), "metered", Limits(10, 4096, 4096, 50))
        jobs = self.registration.research_jobs(self.browser, budget=budget)
        record = {
            "id": self.run_id,
            "project_id": self.view.project.id,
            "project_path": self.view.path,
            "idempotency_key": "auxiliary-registry",
            "inference_admission_version": research_role_ingress.VERSION,
            "status": "interrupted",
        }
        with cloud_research._transaction() as db:
            db.execute("DELETE FROM jobs WHERE session_id=?", (self.run_id,))
        self.assertTrue(jobs.prepare_and_claim(self.view.path, record, 1))
        return budget, jobs, record

    def _intent(self, task):
        return ResearchAuxiliaryIntent(
            self.view.path,
            self.view.project.id,
            self.run_id,
            task,
            uuid4().hex,
            "reference_compiler",
            "a" * 64,
        )

    async def test_registered_auxiliary_claim_rechecks_checkpoint_and_revocation(self):
        budget, jobs, record = await self._prepare()
        checkpoint = True

        def verify():
            if not checkpoint:
                raise projects.ProjectError("Saved auxiliary checkpoint changed.")

        def lifecycle(intent):
            return self.registration.research_auxiliary_lifecycle(
                self.browser, budget, intent, verify_checkpoint=verify
            )

        async with lifecycle(self._intent("stale")) as route:
            lease = await route.authority.resolve(route.binding)
            checkpoint = False
            with self.assertRaisesRegex(projects.ProjectError, "checkpoint changed"):
                await route.authority.before_dispatch(self.wire(route.binding), lease, "stale")
        checkpoint = True
        async with lifecycle(self._intent("accepted")) as route:
            lease = await route.authority.resolve(route.binding)
            await route.authority.before_dispatch(self.wire(route.binding), lease, "accepted")
            await route.authority.finish(
                route.binding,
                AttemptReceipt("terminal", UsageObservation(100, 10, 0, 0)),
                "accepted",
            )
        async with lifecycle(self._intent("revoked")) as route:
            lease = await route.authority.resolve(route.binding)
            with cloud_auth._db(cloud_auth.config()) as db:
                db.execute("DELETE FROM sessions WHERE subject=?", (self.owner,))
            with self.assertRaises(projects.ProjectError):
                await route.authority.before_dispatch(self.wire(route.binding), lease, "revoked")
        jobs.finish(self.view.path, record)
        with cloud_research._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 1)
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM admitted_research_auxiliary_intents_v1 WHERE closed=1"
                ).fetchone()[0],
                3,
            )

    async def test_worker_exit_closes_orphan_and_preserves_unknown(self):
        budget, jobs, record = await self._prepare()
        intent = self._intent("orphan")

        def verify():
            return None

        # Simulate a process-local interrupted scope, before its Python finally.
        scope = research_auxiliary_scope(
            self.browser,
            intent,
            budget=budget.auxiliary_budget(),
            funding="sponsored",
            verify_checkpoint=verify,
        )
        scope.__enter__()
        route = await self.registration._resolver(self.browser).route(
            AttemptRequest(
                intent.project_id,
                intent.path,
                intent.session_id,
                intent.session_id,
                budget.call_limit,
                budget.token_limit,
                budget.cost_limit,
                budget.cost_scope,
                ExecutionIdentity("session", intent.session_id),
                intent.attempt_id,
            ),
            require_intent=lambda binding: verify(),
            research_auxiliary=intent,
        )
        lease = await route.authority.resolve(route.binding)
        await route.authority.before_dispatch(self.wire(route.binding), lease, "orphan")
        jobs.finish(self.view.path, record)
        with cloud_research._transaction() as db:
            self.assertEqual(
                db.execute("SELECT closed FROM admitted_research_auxiliary_intents_v1").fetchone()[0],
                1,
            )
            self.assertEqual(db.execute("SELECT status FROM calls").fetchone()[0], "unknown")
            self.assertEqual(
                db.execute("SELECT state FROM provider_attempts_v1").fetchone()[0], "unknown"
            )
        self.assertTrue(jobs.prepare_and_claim(self.view.path, record, 1))
        with self.assertRaisesRegex(projects.ProjectError, "claim identity changed"):
            await route.authority.before_dispatch(self.wire(route.binding), lease, "escaped")
        with self.assertRaisesRegex(projects.ProjectError, "closure identity changed"):
            scope.__exit__(None, None, None)
        jobs.finish(self.view.path, record)
