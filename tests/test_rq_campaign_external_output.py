"""Passive external-work accounting must include held cumulative output."""

import unittest
from typing import Any

from sigma import rq_benchmarks as rq
from sigma.research_budget import new_ledger, reserve_before_dispatch, settle_after_response
from sigma.rq_matched_runs import OVERHEAD_VERSION, account_experiment_usage


class CumulativeExternalOutputTests(unittest.TestCase):
    def test_aggregate_output_includes_external_unknown_and_excludes_reviewer(self):
        ledger = new_ledger(
            call_limit=4,
            input_token_limit=100000,
            output_tokens_per_call=32,
            total_output_token_limit=32,
            cost_limit_usd=1.0,
            input_price_per_million=1.0,
            output_price_per_million=2.0,
            strict_output_cap=True,
        )
        row = reserve_before_dispatch(ledger, call_id="role", request_body=b"{}")
        row["purpose"] = "role"
        settle_after_response(ledger, call_id="role", input_tokens=10, output_tokens=20)
        result = {
            "hard_budget_ledger": ledger,
            "calls_used": 1,
            "steps": [
                {"id": "role", "role": "investigator", "provider_response_id": "role-receipt"}
            ],
        }
        run = {
            "sha256": "a" * 64,
            "usage": {"reported_total_tokens": None},
            "budget_exceeded": False,
        }
        for held, exceeded in ((12, False), (16, True)):
            with self.subTest(held=held):
                overhead: dict[str, Any] = {
                    "version": OVERHEAD_VERSION,
                    "run_sha256": run["sha256"],
                    "packet_sha256": "b" * 64,
                    "review_sha256": "c" * 64,
                    "categories": {
                        purpose: {"inventory_status": "complete", "calls": []}
                        for purpose in ("retrieval", "tool", "synthesis", "independent_review")
                    },
                }
                for purpose, output in (("synthesis", held), ("independent_review", 32)):
                    overhead["categories"][purpose]["calls"].append(
                        {
                            "call_id": purpose,
                            "purpose": purpose,
                            "status": "unknown",
                            "input_token_bound": 5,
                            "output_token_reservation": output,
                            "cost_bound_usd": 0.001,
                        }
                    )
                report = account_experiment_usage(
                    result,
                    run,
                    packet_sha256=overhead["packet_sha256"],
                    review_sha256=overhead["review_sha256"],
                    recorded=overhead,
                    expected_sha256=rq.freeze(overhead),
                )
                self.assertEqual(report["treatment_known_and_held"]["known_output_tokens"], 20)
                self.assertEqual(report["treatment_known_and_held"]["held_output_tokens"], held)
                self.assertEqual(report["treatment_budget_exceeded"], exceeded)
                self.assertFalse(report["combined_pre_dispatch_cap_verified"])
                self.assertIsNone(report["recorded_treatment_tokens"])


if __name__ == "__main__":
    unittest.main()
