"""Offline A–F gateway tariff proof: no credentials, network or provider calls."""

import json
import unittest
from dataclasses import asdict
from decimal import Decimal

from sigma.provider_accounting import (
    CandidateTariff,
    CandidateTariffs,
    ContextRateBand,
    Tariff,
    maximum_liability,
    usage_cost,
)
from sigma.provider_admission import _read_tariff, _tariff_json


class GatewayAccountingTests(unittest.TestCase):
    def setUp(self):
        self.tariff = Tariff(
            "gateway-reviewed-v1",
            Decimal(4),
            Decimal(10),
            Decimal(1),
            Decimal(12),
            cache_write_input_rate=Decimal(6),
        )

    def test_disjoint_read_write_and_inclusive_thinking(self):
        amount = usage_cost(
            self.tariff,
            input_tokens=1000,
            output_tokens=500,
            cached_input_tokens=200,
            cache_write_input_tokens=100,
            reasoning_output_tokens=300,
        )
        # 700*4 + 200*1 + 100*6 + 200*10 + 300*12 = 9200 / million.
        self.assertEqual(amount, Decimal("0.0092"))
        self.assertEqual(
            maximum_liability(self.tariff, 1000, 500),
            Decimal("0.012"),
        )

    def test_absent_write_count_with_distinct_rate_is_unknown(self):
        self.assertIsNone(
            usage_cost(
                self.tariff,
                input_tokens=1000,
                output_tokens=500,
                cached_input_tokens=200,
                cache_write_input_tokens=None,
                reasoning_output_tokens=300,
            )
        )
        self.assertIsNone(
            usage_cost(
                self.tariff,
                input_tokens=1000,
                output_tokens=500,
                cached_input_tokens=950,
                cache_write_input_tokens=100,
                reasoning_output_tokens=300,
            )
        )
        self.assertIsNone(
            usage_cost(
                self.tariff,
                input_tokens=1000,
                output_tokens=500,
                cached_input_tokens=200,
                cache_write_input_tokens=-1,
                reasoning_output_tokens=300,
            )
        )

    def test_price_band_selected_by_measured_input_but_bound_is_worst_case(self):
        high = ContextRateBand(
            500,
            Decimal(8),
            Decimal(25),
            Decimal(3),
            Decimal(25),
            Decimal(11),
        )
        tariff = Tariff(
            "gateway-tier-v1",
            self.tariff.input_rate,
            self.tariff.output_rate,
            self.tariff.cached_input_rate,
            self.tariff.reasoning_output_rate,
            self.tariff.cache_write_input_rate,
            (high,),
        )
        below = usage_cost(
            tariff,
            input_tokens=499,
            output_tokens=100,
            cached_input_tokens=0,
            cache_write_input_tokens=0,
            reasoning_output_tokens=0,
        )
        above = usage_cost(
            tariff,
            input_tokens=500,
            output_tokens=100,
            cached_input_tokens=0,
            cache_write_input_tokens=0,
            reasoning_output_tokens=0,
        )
        self.assertEqual(below, Decimal("0.002996"))
        self.assertEqual(above, Decimal("0.0065"))
        self.assertEqual(maximum_liability(tariff, 499, 100), Decimal("0.004194"))
        # High tier write rate 11; high output rate 25.
        self.assertEqual(maximum_liability(tariff, 500, 100), Decimal("0.008"))
        self.assertEqual(_read_tariff(_tariff_json(tariff)), tariff)

    def test_frozen_candidate_universe_reserves_highest_possible_model(self):
        premium = Tariff(
            "premium",
            Decimal(5),
            Decimal(40),
            Decimal(1),
            Decimal(40),
            cache_write_input_rate=Decimal(7),
        )
        candidates = CandidateTariffs(
            "candidate-set-v1",
            (
                CandidateTariff("vendor/a", "medium", self.tariff),
                CandidateTariff("vendor/b", "high", premium),
            ),
        )
        self.assertEqual(maximum_liability(candidates, 1000, 1000), Decimal("0.047"))
        self.assertEqual(_read_tariff(_tariff_json(candidates)), candidates)
        with self.assertRaisesRegex(ValueError, "Duplicate candidate"):
            CandidateTariffs(
                "bad",
                (CandidateTariff("vendor/a", "medium", self.tariff),) * 2,
            )

    def test_legacy_json_shape_remains_exact_and_no_rates_are_invented(self):
        legacy = Tariff("legacy", Decimal(2), Decimal(10), Decimal(1), Decimal(10))
        expected = json.dumps(
            {
                "revision": "legacy",
                "input_rate": "2",
                "output_rate": "10",
                "cached_input_rate": "1",
                "reasoning_output_rate": "10",
            },
            sort_keys=True,
        )
        self.assertEqual(_tariff_json(legacy), expected)
        self.assertEqual(_read_tariff(expected), legacy)
        self.assertEqual(
            usage_cost(
                legacy,
                input_tokens=100,
                output_tokens=50,
                cached_input_tokens=20,
                reasoning_output_tokens=0,
            ),
            Decimal("0.00068"),
        )
        self.assertEqual(
            set(asdict(legacy)),
            {
                "revision",
                "input_rate",
                "output_rate",
                "cached_input_rate",
                "reasoning_output_rate",
                "cache_write_input_rate",
                "context_bands",
            },
        )


    def test_research_headroom_includes_the_maximum_gateway_candidate(self):
        from sigma.inference_adapter import Limits
        from sigma.provider_pricing import research_headroom_upper_bound

        limits = Limits(5, 20000, 20000, 100)
        rates = CandidateTariffs(
            "headroom-gateway-v1",
            (
                CandidateTariff(
                    "vendor-cheap/model",
                    "medium",
                    Tariff(
                        "cheap-v1",
                        Decimal(1),
                        Decimal(1),
                        Decimal("0.5"),
                        Decimal(1),
                        Decimal("0.8"),
                    ),
                ),
                CandidateTariff(
                    "vendor-expensive/model",
                    "high",
                    Tariff(
                        "expensive-v1",
                        Decimal(100),
                        Decimal(500),
                        Decimal(80),
                        Decimal(500),
                        Decimal(600),
                    ),
                ),
            ),
        )
        ordinary = research_headroom_upper_bound(limits, vertex_enabled=False)
        gateway = research_headroom_upper_bound(
            limits, vertex_enabled=False, gateway_tariffs=rates
        )
        expected_gateway = maximum_liability(
            rates,
            min(limits.max_request_bytes, 4_000_000) + 8192,
            limits.output_tokens,
        )
        self.assertEqual(gateway[0], ordinary[0])
        self.assertGreater(gateway[1], ordinary[1])
        self.assertEqual(gateway[1], max(ordinary[1], expected_gateway))


if __name__ == "__main__":
    unittest.main()
