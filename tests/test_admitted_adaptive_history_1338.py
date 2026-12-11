"""Real registered wire/ledger boundary for adaptive evidence (offline transport).

Focused prerequisite to adaptive scheduling acceptance, not a claim that the
currently excluded adaptive configuration is supported by public ingress.
"""

import hashlib
import json
import unittest
from dataclasses import asdict

import httpx
from test_provider_sponsored_route_1340 import SponsoredRouteTests as _Fixture

from sigma import cloud_research, research_role_ingress
from sigma.inference_adapter import Limits, dispatch_openai, prepare_openai
from sigma.provider_registration import ExecutionBudget
from sigma.provider_settlement_proof import read_research_settlement
from sigma.research_admitted_evidence import FIELD, accepted_evidence, settled_evidence


class AdmittedAdaptiveEvidenceTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = _Fixture.asyncSetUp
    select = _Fixture.select

    async def _exercise(self, *, missing_usage=False, ambiguous=False):
        limits = Limits(10, 4096, 4096, 50)
        budget = ExecutionBudget(
            self.request.call_limit,
            self.request.token_limit,
            self.request.cost_limit,
            self.request.cost_scope,
            limits,
        )
        lifecycle = self.registration.research_jobs(self.browser, budget=budget)
        record = {
            "id": self.run_id,
            "idempotency_key": "adaptive-evidence",
            "project_id": self.view.project.id,
            "project_path": self.view.path,
            "inference_admission_version": research_role_ingress.VERSION,
            "status": "interrupted",
        }
        with cloud_research._transaction() as db:
            db.execute("DELETE FROM jobs WHERE session_id=?", (self.run_id,))
        self.assertTrue(lifecycle.prepare_and_claim(self.view.path, record, 1))
        route = await self.select()
        binding = route.binding
        semantic = {
            "instructions": "Synthetic investigator evidence check.",
            "input": json.dumps(
                {
                    "context_retrieval_results": [
                        {
                            "request_id": "retrieval-1",
                            "dependency_key": "source-1",
                            "condition_fingerprint": "condition-1",
                            "dependency_outcome": "unavailable",
                            "kind": "source_passage",
                            "status": "unavailable",
                            "target": "private excerpt omitted from projection",
                        }
                    ]
                }
            ),
            "text": {"format": {"name": "research_investigator"}},
        }
        prepared = prepare_openai(
            binding,
            {
                **semantic,
                "model": binding.model,
                "reasoning": {"effort": binding.effort},
                "max_output_tokens": 50,
                "store": False,
            },
            limits,
        )
        projections = []
        observations = []
        sends = []
        authority = research_role_ingress._RoleAuthority(route.authority, semantic, projections)

        async def handler(request):
            wire_hash = hashlib.sha256(request.content).hexdigest()
            sends.append(wire_hash)
            with cloud_research._transaction() as db:
                row = db.execute(
                    "SELECT state,wire_sha,claim_id FROM provider_attempts_v1 WHERE attempt_id=?",
                    (binding.attempt_id,),
                ).fetchone()
                self.assertEqual(tuple(row)[:2], ("intent", wire_hash))
                self.assertTrue(row[2])
            if ambiguous:
                raise httpx.ReadTimeout("Synthetic ambiguous send", request=request)
            usage = {
                "input_tokens": 40,
                "output_tokens": 10,
                "input_tokens_details": {"cached_tokens": 0},
                "output_tokens_details": {"reasoning_tokens": 0},
            }
            if missing_usage:
                del usage["input_tokens"]
            return httpx.Response(
                200,
                json={
                    "status": "completed",
                    "model": binding.model,
                    "usage": usage,
                    "output": [
                        {"type": "message", "content": [{"type": "output_text", "text": "{}"}]}
                    ],
                },
            )

        async def send():
            return await dispatch_openai(
                prepared,
                limits=limits,
                authority=authority,
                transport=httpx.MockTransport(handler),
                on_observation=observations.append,
            )

        def ledger():
            with cloud_research._transaction() as db:
                row = db.execute(
                    "SELECT p.state,p.wire_sha,p.claim_id,p.held_units,p.charged_units,"
                    "p.token_hold,p.receipt_digest,c.status "
                    "FROM provider_attempts_v1 p JOIN calls c ON c.call_id=p.attempt_id "
                    "WHERE p.attempt_id=? AND p.job_id=?",
                    (binding.attempt_id, self.run_id),
                ).fetchone()
                self.assertIsNotNone(row)
                return tuple(row)

        try:
            if ambiguous:
                with self.assertRaises(httpx.ReadTimeout):
                    await send()
            else:
                await send()
            self.assertEqual(len(sends), 1)
            self.assertEqual(len(projections), 1)
            self.assertEqual(len(observations), 1)
            projection = projections[0]
            observation = observations[0]
            self.assertEqual(projection["wire_sha256"], sends[0])
            self.assertEqual(observation.request_sha256, sends[0])
            self.assertEqual(
                projection["context_retrieval_outcomes"],
                [
                    {
                        "request_id": "retrieval-1",
                        "dependency_key": "source-1",
                        "condition_fingerprint": "condition-1",
                        "dependency_outcome": "unavailable",
                        "kind": "source_passage",
                        "status": "unavailable",
                    }
                ],
            )
            before = ledger()
            self.assertEqual(before[1:3], (sends[0], observation.claim_id))
            self.assertGreater(before[3], 0)
            self.assertGreater(before[5], 0)
            if missing_usage or ambiguous:
                self.assertEqual(before[0], "unknown")
                self.assertEqual(before[7], "unknown")
                self.assertIsNone(before[4])
            else:
                self.assertEqual(before[0], "settled")
                self.assertGreater(before[4], 0)
                self.assertIsNotNone(before[6])
                with cloud_research._transaction() as db:
                    receipt = db.execute(
                        "SELECT state,input_tokens,output_tokens,cached_input_tokens,"
                        "reasoning_output_tokens,invalid FROM provider_receipt_evidence_v1 "
                        "WHERE attempt_id=? AND digest=?",
                        (binding.attempt_id, before[6]),
                    ).fetchone()
                    self.assertEqual(tuple(receipt), ("terminal", 40, 10, 0, 0, 0))

            # Read accounting proof independently of the domain delivery projection.
            # A terminal but incomplete usage receipt may support delivery facts,
            # yet cannot support settled adaptive history.
            proof_args = {
                "path": self.view.path,
                "project_id": binding.project,
                "session_id": self.run_id,
                "attempt_id": binding.attempt_id,
                "claim_id": observation.claim_id,
                "wire_sha256": observation.request_sha256,
                "family": binding.family,
                "model": binding.model,
                "effort": binding.effort,
                "budget": budget.auxiliary_budget(),
            }
            proof = read_research_settlement(**proof_args)
            if missing_usage or ambiguous:
                self.assertIsNone(proof)
            else:
                assert proof is not None
                self.assertEqual(proof.usage, observation.receipt.usage)
                self.assertEqual(proof.receipt_digest, before[6])
                self.assertEqual(proof.charged_units, before[4])
            self.assertEqual(ledger(), before)

            # The actual observation and native projection can be projected
            # into a domain-shaped record for validation; this is deliberately
            # not a persisted, accepted scheduler step or a financial proof.
            step = {
                "id": binding.attempt_id,
                "role": "investigator",
                "reasoning_effort": binding.effort,
                "token_usage_status": "reported" if proof is not None else "unavailable",
                "token_usage": {
                    "input_tokens": observation.receipt.usage.input_tokens,
                    "output_tokens": observation.receipt.usage.output_tokens,
                    "cached_input_tokens": observation.receipt.usage.cached_input_tokens,
                    "reasoning_tokens": observation.receipt.usage.reasoning_output_tokens,
                },
                "status": "interrupted" if ambiguous else "completed",
                "inference_admission_version": research_role_ingress.VERSION,
                "semantic_checkpoint": research_role_ingress._checkpoint("investigator", semantic),
                "provenance": {
                    "provider": binding.family,
                    "model": binding.model,
                    "reasoning_effort": binding.effort,
                    "attempt_id": binding.attempt_id,
                },
                "inference_observation": {
                    "attempt_id": binding.attempt_id,
                    "claim_id": observation.claim_id,
                    "provider": binding.family,
                    "model": binding.model,
                    "request_sha256": observation.request_sha256,
                    "receipt_state": observation.receipt.state,
                    "usage": asdict(observation.receipt.usage),
                },
                FIELD: projection,
            }
            scope = {
                "path": self.view.path,
                "project_id": binding.project,
                "session_id": self.run_id,
                "budget": budget.auxiliary_budget(),
            }
            if proof is None:
                self.assertIsNone(settled_evidence(step, **scope))
            else:
                self.assertEqual(settled_evidence(step, **scope), projection)
                for field, replacement in (
                    ("claim_id", "different-claim"),
                    ("usage", {**step["inference_observation"]["usage"], "input_tokens": 41}),
                ):
                    receipt = step["inference_observation"]
                    original = receipt[field]
                    receipt[field] = replacement
                    self.assertIsNone(settled_evidence(step, **scope))
                    receipt[field] = original
                self.assertEqual(settled_evidence(step, **scope), projection)
            if ambiguous:
                self.assertIsNone(accepted_evidence(step))
            else:
                self.assertIsNotNone(accepted_evidence(step))
                # Terminal delivery facts are not a financial certificate.
                self.assertEqual(observation.receipt.state, "terminal")
                step["semantic_checkpoint"]["sha256"] = "0" * 64
                self.assertIsNone(accepted_evidence(step))
            with self.assertRaisesRegex(
                cloud_research.CloudResearchUnavailable, "Provider attempt already claimed"
            ):
                await send()
            self.assertEqual(len(sends), 1)
            self.assertEqual(ledger(), before)
            self.assertEqual(read_research_settlement(**proof_args), proof)
        finally:
            lifecycle.finish(self.view.path, record)

    async def test_settled_exact_wire_and_retrieval_projection(self):
        await self._exercise()

    async def test_terminal_missing_usage_retains_unknown_liability(self):
        await self._exercise(missing_usage=True)

    async def test_ambiguous_send_cannot_be_replayed_or_accepted(self):
        await self._exercise(ambiguous=True)


if __name__ == "__main__":
    unittest.main()
