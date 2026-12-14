"""Pure reporting tests: no provider I/O, no credential or ledger changes."""

from decimal import Decimal
from unittest import TestCase

from sigma.provider_vertex_models import VERTEX_MODELS, vertex_rate_equivalent


class RateEquivalentTests(TestCase):
    def test_every_reviewed_model_uses_its_own_tariff_without_openai_context_multiplier(self):
        for model, reviewed in VERTEX_MODELS.items():
            with self.subTest(model=model):
                tariff = reviewed.tariff
                usage: dict[str, int | None] = {
                    "input_tokens": 300_000,
                    "output_tokens": 1200,
                    "cached_input_tokens": 0,
                    "reasoning_tokens": 1000,
                }
                expected = (300_000 * tariff.input_rate + 1200 * tariff.output_rate) / Decimal(
                    1_000_000
                )
                self.assertEqual(vertex_rate_equivalent(model, usage), expected)
                usage["cached_input_tokens"] = 100_000
                assert tariff.cached_input_rate is not None
                cached = (
                    200_000 * tariff.input_rate
                    + 100_000 * tariff.cached_input_rate
                    + 1200 * tariff.output_rate
                ) / Decimal(1_000_000)
                self.assertEqual(vertex_rate_equivalent(model, usage), cached)
                usage["cached_input_tokens"] = None
                self.assertEqual(vertex_rate_equivalent(model, usage), expected)
                self.assertIsNone(usage["cached_input_tokens"])

    def test_reported_gemini_receipt(self):
        self.assertEqual(
            vertex_rate_equivalent(
                "gemini-3.7-flash",
                {"input_tokens": 119, "output_tokens": 30, "reasoning_tokens": 28},
            ),
            Decimal("0.0004035"),
        )

    def test_invalid_or_incomplete_counts_never_become_a_zero_estimate(self):
        valid = {"input_tokens": 119, "output_tokens": 30}
        for changes in (
            {"input_tokens": None},
            {"output_tokens": None},
            {"input_tokens": True},
            {"input_tokens": -1},
            {"cached_input_tokens": 120},
            {"cached_input_tokens": False},
            {"reasoning_tokens": 31},
            {"invalid": True},
        ):
            with self.subTest(changes=changes):
                self.assertIsNone(vertex_rate_equivalent("gemini-3.7-flash", {**valid, **changes}))
        self.assertIsNone(vertex_rate_equivalent("gemini-unreviewed", valid))
