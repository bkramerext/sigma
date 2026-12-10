"""Offline B4 pure contract tests; no credentials, provider or ledger access."""

import unittest
from dataclasses import replace
from decimal import Decimal

from sigma.provider_accounting import Tariff, maximum_liability, usage_cost
from sigma.provider_routing import (
    CatalogScope,
    ConnectionOption,
    ModelEvidence,
    ReviewedCapability,
    inventory_dto,
    model_availability,
    resolve_selection,
    validate_choice,
)


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.personal = ConnectionOption("owner", "p", "chatgpt", "available", True)
        self.gemini = ConnectionOption("owner", "g", "gemini", "available", True)
        self.sponsor = ConnectionOption("owner", "s", "chatgpt_sponsored", "available", True)

    def resolve(self, options, **changes):
        args = {
            "owner": "owner",
            "options": tuple(options),
            "requested": None,
            "last_selected": {},
            "sponsor_eligible": True,
        }
        args.update(changes)
        return resolve_selection(**args)

    def test_precedence_and_eligibility(self):
        self.assertEqual(self.resolve([self.sponsor, self.gemini, self.personal]).effective, "p")
        self.assertEqual(self.resolve([self.sponsor, self.gemini]).effective, "g")
        self.assertEqual(self.resolve([self.sponsor]).effective, "s")
        self.assertIsNone(self.resolve([self.sponsor], sponsor_eligible=False).effective)
        self.assertIsNone(self.resolve([replace(self.gemini, authorized=False)]).effective)

    def test_explicit_unavailable_never_switches(self):
        unavailable = replace(self.gemini, health="temporarily_throttled")
        result = self.resolve([self.personal, unavailable], requested="g")
        self.assertEqual(result.requested, "g")
        self.assertIsNone(result.effective)
        self.assertIsNone(self.resolve([self.personal], requested="missing").effective)
        self.assertEqual(self.resolve([self.personal, unavailable]).effective, "p")

    def test_deterministic_multiple_accounts(self):
        second = replace(self.gemini, connection_id="a")
        self.assertEqual(self.resolve([self.gemini, second]).effective, "a")
        self.assertEqual(
            self.resolve([second, self.gemini], last_selected={"gemini": "g"}).effective, "g"
        )
        self.assertEqual(
            self.resolve(
                [second, replace(self.gemini, health="unavailable")],
                last_selected={"gemini": "g"},
            ).effective,
            "a",
        )
        self.assertIsNone(self.resolve([second], requested="g").effective)

    def test_forced_sponsor_cannot_escape_or_grant_eligibility(self):
        self.assertEqual(
            self.resolve([self.personal, self.sponsor], force_sponsored=True).effective, "s"
        )
        self.assertIsNone(
            self.resolve(
                [self.personal, self.sponsor], force_sponsored=True, requested="p"
            ).effective
        )
        self.assertIsNone(
            self.resolve(
                [self.personal, self.sponsor], force_sponsored=True, sponsor_eligible=False
            ).effective
        )

    def test_fresh_route_ignores_unavailable_historical_provider(self):
        # Simulates accepted imported/restarted work attributed to the old
        # Personal model. Historical metadata is not an admission input.
        historical = {"provider": "chatgpt", "model": "old", "accepted": ["semantic evidence"]}
        result = self.resolve([self.gemini], requested="g")
        self.assertEqual(result.effective, "g")
        self.assertEqual(historical["accepted"], ["semantic evidence"])
        self.assertEqual(historical["model"], "old")

    def test_foreign_and_duplicate_rejected(self):
        with self.assertRaises(ValueError):
            self.resolve([replace(self.gemini, owner="foreign")])
        with self.assertRaises(ValueError):
            self.resolve([self.gemini, self.gemini])

    def test_dto_omits_authority_and_activation(self):
        options = (self.personal, replace(self.gemini, project_id="cloud-project"), self.sponsor)
        dto = inventory_dto(
            owner="owner",
            options=options,
            requested=None,
            last_selected={},
            revision="fixture",
            sponsor_eligible=False,
        )
        self.assertNotIn("provider_ui_version", dto)
        self.assertEqual(dto["connections"][1]["project_id"], "cloud-project")
        self.assertEqual(dto["connections"][2]["availability"], "unavailable")
        for row in dto["connections"]:
            self.assertNotIn("owner", row)
            self.assertNotIn("authorized", row)


class CatalogTests(unittest.TestCase):
    def test_reviewed_compatibility_and_access_separate(self):
        model = ReviewedCapability("m", "M", (("high", "High"),), True, True)
        scope = CatalogScope("o", "c", "openai", "a", None, None, "g", "v")
        evidence = ModelEvidence(scope, "m", True, False, "available")
        self.assertEqual(
            model_availability(model, evidence, scope=scope, require_streaming=True), "advertised"
        )
        with self.assertRaises(ValueError):
            validate_choice(model, evidence, "m", "high", scope=scope, require_streaming=True)
        verified = replace(evidence, access_verified=True)
        validate_choice(model, verified, "m", "high", scope=scope, require_streaming=True)
        with self.assertRaises(ValueError):
            validate_choice(model, verified, "m", "other", scope=scope, require_streaming=True)
        self.assertEqual(
            model_availability(
                replace(model, structured_output=False),
                verified,
                scope=scope,
                require_streaming=True,
            ),
            "unavailable",
        )
        self.assertEqual(
            model_availability(
                model,
                replace(verified, health="temporarily_throttled"),
                scope=scope,
                require_streaming=True,
            ),
            "temporarily_throttled",
        )
        self.assertEqual(
            model_availability(model, verified, scope=scope, require_streaming=True), "available"
        )

    def test_stale_scope_and_duplicate_efforts(self):
        scope = CatalogScope("o", "c", "vertex", "a", "p", "global", "g", "v")
        model = ReviewedCapability("m", "M", (("high", "High"),), True, True)
        evidence = ModelEvidence(scope, "m", True, True, "available")
        for wrong in (
            replace(scope, owner="other"),
            replace(scope, billing_project="other"),
            replace(scope, authorization_generation="other"),
            replace(scope, location="us"),
        ):
            with self.assertRaises(ValueError):
                validate_choice(model, evidence, "m", "high", scope=wrong, require_streaming=True)
        duplicate = replace(model, efforts=(("high", "High"), ("high", "Duplicate")))
        with self.assertRaises(ValueError):
            validate_choice(duplicate, evidence, "m", "high", scope=scope, require_streaming=True)


class AccountingTests(unittest.TestCase):
    def setUp(self):
        self.tariff = Tariff("v1", Decimal(2), Decimal(10), Decimal(1), Decimal(10))

    def cost(
        self,
        *,
        input_tokens: int | None = 1_000_000,
        output_tokens: int | None = 100_000,
        cached_input_tokens: int | None = 500_000,
        reasoning_output_tokens: int | None = 50_000,
        invalid_usage: bool = False,
    ) -> Decimal | None:
        return usage_cost(
            self.tariff,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_input_tokens=cached_input_tokens,
            reasoning_output_tokens=reasoning_output_tokens,
            invalid_usage=invalid_usage,
        )

    def test_inclusive_child_counts(self):
        self.assertEqual(self.cost(), Decimal("2.5"))
        self.assertEqual(self.cost(reasoning_output_tokens=None), Decimal("2.5"))
        self.assertEqual(self.cost(cached_input_tokens=0), Decimal(3))
        self.assertEqual(maximum_liability(self.tariff, 1_000_000, 100_000), Decimal(3))
        free_cache = replace(self.tariff, cached_input_rate=Decimal(0))
        self.assertEqual(maximum_liability(free_cache, 1_000_000, 100_000), Decimal(3))
        cost = self.cost(output_tokens=200_000)
        assert cost is not None
        self.assertGreater(cost, Decimal(3))

    def test_unknown_invalid_and_zero(self):
        for cost in (
            self.cost(input_tokens=None),
            self.cost(invalid_usage=True),
            self.cost(cached_input_tokens=None),
            self.cost(cached_input_tokens=1_000_001),
            self.cost(reasoning_output_tokens=-1),
            self.cost(output_tokens=True),
            self.cost(output_tokens=0),
        ):
            self.assertIsNone(cost)
        self.assertEqual(
            self.cost(
                input_tokens=0, output_tokens=0, cached_input_tokens=0, reasoning_output_tokens=0
            ),
            Decimal(0),
        )
        with self.assertRaises(ValueError):
            maximum_liability(None, 1, 1)
        with self.assertRaises(ValueError):
            maximum_liability(self.tariff, 1, 0)
        with self.assertRaises(ValueError):
            Tariff("bad", Decimal("NaN"), Decimal(1))
        with self.assertRaises(ValueError):
            maximum_liability(Tariff("unknown", Decimal(2), Decimal(10)), 1, 1)

    def test_maximum_includes_more_expensive_child_rate(self):
        tariff = Tariff("v2", Decimal(2), Decimal(10), Decimal(3), Decimal(12))
        self.assertEqual(maximum_liability(tariff, 1_000_000, 100_000), Decimal("4.2"))


if __name__ == "__main__":
    unittest.main()
