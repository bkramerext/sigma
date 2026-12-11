"""Offline adaptive history acceptance against real registered claim/receipt evidence.

This is a boundary test, not proof that the adaptive scheduler is activated.
Use the native wire projection and real durable funding authority separately:
terminal delivery evidence is not a financial settlement certificate.
"""

import hashlib
import json
import unittest
from dataclasses import asdict, replace
from uuid import uuid4

import test_provider_sponsored_route_1340 as sponsored_fixture

from sigma import cloud_research, research_role_ingress
from sigma.inference_adapter import AttemptReceipt, Limits, UsageObservation, WireAdmission
from sigma.provider_registration import ExecutionBudget
from sigma.research_adaptive_iteration_records import _committed_pairs, _retrieval_dependencies
from sigma.research_admitted_evidence import FIELD, accepted_evidence, observe_wire
from sigma.research_iteration import AcceptedRole, PairObservation, Scope


class AdmittedAdaptiveHistoryTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = sponsored_fixture.SponsoredRouteTests.asyncSetUp
    select = sponsored_fixture.SponsoredRouteTests.select

    async def test_native_history_and_durable_liability_are_distinct(self):
        budget = ExecutionBudget(
            self.request.call_limit,
            self.request.token_limit,
            self.request.cost_limit,
            self.request.cost_scope,
            Limits(10, 4096, 4096, 50),
        )
        lifecycle = self.registration.research_jobs(self.browser, budget=budget)
        record = {
            "id": self.run_id,
            "project_id": self.view.project.id,
            "project_path": self.view.path,
            "idempotency_key": "adaptive-evidence-boundary",
            "inference_admission_version": research_role_ingress.VERSION,
            "status": "interrupted",
        }
        with cloud_research._transaction() as db:
            db.execute("DELETE FROM jobs WHERE session_id=?", (self.run_id,))
        self.assertTrue(lifecycle.prepare_and_claim(self.view.path, record, 1))
        await self.select()
        strategy = "fixture-strategy"
        steps = []
        wires = []

        async def attempt(role, receipt, *, cycle, completed):
            route = await self.resolver.route(replace(self.request, attempt_id=uuid4().hex))
            binding = route.binding
            semantic = {
                "instructions": "Fixture role",
                "input": json.dumps(
                    {
                        "context_retrieval_results": [
                            {
                                "request_id": f"request-{cycle}-{role}",
                                "dependency_key": "source",
                                "condition_fingerprint": "unavailable-source",
                                "dependency_outcome": "unavailable",
                                "kind": "source_passage",
                                "status": "unavailable",
                                "target": "not retained in minimized projection",
                            }
                        ]
                    }
                ),
                "text": {"format": {"name": f"research_{role}"}},
            }
            body = json.dumps(
                {
                    "model": binding.model,
                    "max_output_tokens": 50,
                    "input": semantic["input"],
                    "instructions": semantic["instructions"],
                }
            ).encode()
            wire = WireAdmission(binding, hashlib.sha256(body).hexdigest(), len(body), 50, body)
            claim_id = uuid4().hex
            lease = await route.authority.resolve(binding)
            projection = observe_wire(body, binding.family, semantic, binding.attempt_id)
            await route.authority.before_dispatch(wire, lease, claim_id)
            await route.authority.finish(binding, receipt, claim_id)
            step = {
                "id": binding.attempt_id,
                "role": role,
                "strategy_id": strategy,
                "cycle": cycle,
                "status": "completed" if completed else "interrupted",
                "inference_admission_version": research_role_ingress.VERSION,
                "semantic_checkpoint": research_role_ingress._checkpoint(role, semantic),
                "provenance": {
                    "provider": binding.family,
                    "model": binding.model,
                    "attempt_id": binding.attempt_id,
                },
                "inference_observation": {
                    "attempt_id": binding.attempt_id,
                    "claim_id": claim_id,
                    "provider": binding.family,
                    "model": binding.model,
                    "receipt_state": receipt.state,
                    "request_sha256": wire.body_sha256,
                    "usage": asdict(receipt.usage),
                },
            }
            if completed:
                step[FIELD] = projection
            with cloud_research._transaction() as db:
                row = db.execute(
                    "SELECT state,held_units,charged_units,wire_sha,receipt_digest "
                    "FROM provider_attempts_v1 WHERE attempt_id=?",
                    (binding.attempt_id,),
                ).fetchone()
                self.assertEqual(row["wire_sha"], wire.body_sha256)
                self.assertGreater(row["held_units"], 0)
                if row["state"] == "settled":
                    self.assertGreater(row["charged_units"], 0)
                    evidence = db.execute(
                        "SELECT state,input_tokens,output_tokens "
                        "FROM provider_receipt_evidence_v1 WHERE attempt_id=? AND digest=?",
                        (binding.attempt_id, row["receipt_digest"]),
                    ).fetchone()
                    self.assertEqual(tuple(evidence), ("terminal", 100, 10))
                state = row["state"]
            steps.append(step)
            wires.append((route, lease, wire))
            return step, state

        complete = AttemptReceipt("terminal", UsageObservation(100, 10, 0, 0))
        investigator, state = await attempt("investigator", complete, cycle=1, completed=True)
        self.assertEqual(state, "settled")
        skeptic, state = await attempt("skeptic", complete, cycle=1, completed=True)
        self.assertEqual(state, "settled")
        incomplete = AttemptReceipt("terminal", UsageObservation(100, 10, None, 0))
        partial, state = await attempt("investigator", incomplete, cycle=2, completed=True)
        self.assertEqual(state, "unknown")
        # Current projection certifies delivery, not financial settlement.
        self.assertIsNotNone(accepted_evidence(partial))
        interrupted, state = await attempt(
            "skeptic", AttemptReceipt("unknown"), cycle=2, completed=False
        )
        self.assertEqual(state, "unknown")
        self.assertIsNone(accepted_evidence(interrupted))

        def artifact(cycle, left, right):
            return {
                "strategy_cycle": cycle,
                "session_id": self.run_id,
                "project_id": self.view.project.id,
                "strategy_id": strategy,
                "iteration_checkpoint": {
                    "investigator_step_id": left["id"],
                    "skeptic_step_id": right["id"],
                },
            }

        # Only the complete earlier pair is eligible history. The second
        # artifact is a deliberately invalid candidate, not persisted output.
        record["steps"] = steps
        record["artifacts"] = [
            artifact(1, investigator, skeptic),
            artifact(2, partial, interrupted),
        ]
        scope = Scope(self.run_id, strategy, 3)
        pair = PairObservation(
            scope,
            AcceptedRole(scope, "investigator", "next-investigator"),
            AcceptedRole(scope, "skeptic", "next-skeptic"),
        )
        history = _committed_pairs(record, pair)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0][0]["strategy_cycle"], 1)
        known, blocked, _ = _retrieval_dependencies(record, pair, history=history)
        self.assertEqual([item.dependency_id for item in blocked], ["source"])
        self.assertEqual(known["request-1-investigator"], known["request-1-skeptic"])
        self.assertNotIn("target", investigator[FIELD]["context_retrieval_outcomes"][0])
        self.assertNotIn("provider_input_audit", investigator)
        original = skeptic["semantic_checkpoint"]["sha256"]
        skeptic["semantic_checkpoint"]["sha256"] = "0" * 64
        self.assertEqual(_committed_pairs(record, pair), [])
        skeptic["semantic_checkpoint"]["sha256"] = original
        self.assertEqual(len(_committed_pairs(record, pair)), 1)

        # No second physical authorization for an unknown claimed attempt.
        route, lease, wire = wires[-1]
        with self.assertRaisesRegex(cloud_research.CloudResearchUnavailable, "already claimed"):
            await route.authority.before_dispatch(wire, lease, uuid4().hex)
        lifecycle.finish(self.view.path, record)
        with cloud_research._transaction() as db:
            rows = db.execute(
                "SELECT state,held_units,token_hold FROM provider_attempts_v1 WHERE job_id=?",
                (self.run_id,),
            ).fetchall()
            self.assertEqual(len(rows), 4)
            self.assertEqual(sum(row["state"] == "unknown" for row in rows), 2)
            for row in rows:
                self.assertGreater(row["held_units"], 0)
                self.assertGreater(row["token_hold"], 0)


if __name__ == "__main__":
    unittest.main()
