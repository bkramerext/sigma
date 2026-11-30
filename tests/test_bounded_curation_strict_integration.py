"""Real strict ledger plus actual curation HTTP seam, no registry claim.

Run after both the strict-budget and curation-cap components are integrated.
The fixture models the already validated admission boundary; RED/BLUE own
positive registry, persisted Session and full scheduler acceptance.
"""

import unittest
from copy import deepcopy
from unittest.mock import patch

from test_research_curation_funding import PRICES, BoundedCurationTests, attempt, record

from sigma import research_curation_funding as funding
from sigma import research_curation_service as service
from sigma.research_budget import BudgetExceeded, new_ledger, reserve_before_dispatch, totals
from sigma.research_curation_transport import liability


class StrictCurationIntegrationTests(unittest.TestCase):
    def test_actual_overrun_and_sibling_unknown_survive_restart(self):
        saved = record("api_key")
        hard = new_ledger(
            call_limit=8,
            input_token_limit=100_000,
            output_tokens_per_call=1024,
            total_output_token_limit=4096,
            cost_limit_usd=1,
            input_price_per_million=1,
            output_price_per_million=2,
            strict_output_cap=True,
        )
        saved["hard_budget_ledger"] = hard
        quote = liability(
            7,
            requested_output_bound=1024,
            provider_output_bound=1024,
            mode="api_key",
            prices=PRICES,
        )
        first = attempt("api_key", hosted=False)
        second = {**first, "request_id": "sibling"}
        funding.reserve_local(saved, first, b"fixture", quote)
        funding.reserve_local(saved, second, b"fixture", quote)
        usage: dict[str, int | None] = {
            "input_tokens": 20,
            "output_tokens": 1025,
            "cached_input_tokens": 0,
        }
        self.assertFalse(
            funding.settle(
                saved,
                first,
                usage=usage,
                rejected=False,
                prices=PRICES,
                now=lambda: "fixture-time",
                estimate_cost=lambda *args: 0.00207,
            )
        )
        self.assertEqual(first["attempt_status"], "settled")
        self.assertEqual(first["token_usage"], usage)
        self.assertEqual(hard["calls"][0]["status"], "settled")
        self.assertEqual(hard["calls"][0]["output_tokens"], 1025)
        self.assertAlmostEqual(hard["calls"][0]["cost_bound_usd"], 0.00207)
        self.assertEqual(saved["tokens_reserved"], quote.token_hold)
        self.assertNotIn("delta", first)
        integrity = hard["strict_integrity_error"]
        charged = deepcopy(hard["calls"][0])
        service.recover_interrupted_curation(saved, now=lambda: "fixture-time")
        self.assertEqual(second["attempt_status"], "unknown")
        self.assertEqual(hard["calls"][1]["status"], "unknown")
        self.assertEqual(hard["calls"][0], charged)
        self.assertEqual(hard["blocked_reason"], integrity)
        self.assertEqual(totals(hard)["output_tokens_used_or_reserved"], 2049)
        checkpoint = deepcopy(saved)
        service.recover_interrupted_curation(saved, now=lambda: "fixture-time")
        self.assertEqual(saved, checkpoint)
        with self.assertRaises(BudgetExceeded):
            reserve_before_dispatch(hard, call_id="no-replay", request_body=b"{}")
        self.assertEqual(saved, checkpoint)


class StrictCurationTransportTests(BoundedCurationTests):
    async def test_real_http_against_actual_strict_ledger(self):
        # Reuse the existing real service/HTTP fixture with the production
        # constructor, not a fabricated strict marker or mocked settlement.
        def strict_ledger(**kwargs):
            return new_ledger(**kwargs, strict_output_cap=True)

        with patch("test_research_curation_funding.new_ledger", side_effect=strict_ledger):
            await self._run_bounded_case("valid")
            await self._run_bounded_case("timeout")


if __name__ == "__main__":
    unittest.main()
