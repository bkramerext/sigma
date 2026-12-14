"""Offline ordinary budget arithmetic and immutable cap regression."""

import sqlite3
import unittest
from decimal import Decimal
from pathlib import Path
from typing import Literal

from sigma import cloud_workspaces, projects
from sigma.provider_accounting import covers_requested_cost
from sigma.provider_admission import FencedQuota, ProviderLimitError
from sigma.provider_job_lifecycle import FundedResearchJobs, require_cumulative_input_limit
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_ordinary_budget import _fresh_budget, _limits, _restore_cap


class OrdinaryBudgetTests(unittest.TestCase):
    def quota(self, *, admin=False):
        workspace = cloud_workspaces.Workspace(
            "workspace", "hash", Path("/tmp"), "a@invalid", "owner"
        )
        return FencedQuota(workspace, admin, False, 100, 100, 2_000_000, None, True)

    def test_finite_job_cap_and_subscription_scope(self):
        budget = _fresh_budget("workspace", 1, self.quota(), {}, _limits("workspace"))
        self.assertEqual(budget.call_limit, 1)
        self.assertEqual(budget.cost_scope, "metered")
        self.assertLessEqual(budget.token_limit, 2_000_000)
        assert budget.cost_limit is not None
        self.assertGreater(budget.cost_limit, Decimal(0))

    def test_explicit_user_cap_is_not_widened(self):
        settings = {"maximum_estimated_cost_usd": 0.25, "maximum_input_tokens_per_session": 4096}
        budget = _fresh_budget("research", 10, self.quota(), settings, _limits("research"))
        self.assertEqual(budget.cost_scope, "all_provider")
        self.assertEqual(budget.cost_limit, Decimal("0.25"))
        self.assertEqual(budget.token_limit, 4096)
        self.assertEqual(budget.cumulative_input_limit, 4096)

    def test_common_limit_is_not_provider_fallback(self):
        common = ProviderLimitError("gemini", "operation_cap", "Operation limit")
        sponsor = ProviderLimitError("chatgpt_sponsored", "sponsored_allowance", "Allowance")
        self.assertEqual(common.availability()["scope"], "shared")
        self.assertEqual(sponsor.availability()["scope"], "provider")

    def test_requested_cost_is_covered_only_by_finite_all_provider_budget(self):
        for requested in (0, -1, True, "1.00", float("nan"), float("inf")):
            self.assertFalse(covers_requested_cost(Decimal("0.25"), requested))
        self.assertFalse(covers_requested_cost(None, 0.25))
        self.assertFalse(covers_requested_cost(Decimal("0.250000001"), 0.25))
        self.assertTrue(covers_requested_cost(Decimal("0.25"), 0.25))
        self.assertTrue(covers_requested_cost(Decimal("0.10"), 0.25))
        self.assertTrue(covers_requested_cost(None, None))

        browser = BrowserAuthority("owner", "generation", "fixture")
        for funding in ("sponsored", "google_project"):
            jobs = FundedResearchJobs(
                browser, (10, 2_000_000, "all_provider", Decimal("0.25")), funding=funding
            )
            jobs.validate_requested_cost({"maximum_estimated_cost_usd": 0.25})
            with self.assertRaises(projects.ProjectError):
                jobs.validate_requested_cost({"maximum_estimated_cost_usd": 0.10})
        personal = FundedResearchJobs(
            browser, (10, 2_000_000, "metered", Decimal("0.25")), funding="personal"
        )
        with self.assertRaises(projects.ProjectError):
            personal.validate_requested_cost({"maximum_estimated_cost_usd": 0.25})
        personal.validate_requested_cost({"maximum_estimated_cost_usd": None})

    def test_lifecycle_freezes_cap_before_first_attempt(self):
        browser = BrowserAuthority("owner", "generation", "fixture")
        budget: tuple[int, int, Literal["all_provider", "metered"], Decimal | None] = (
            10,
            1000,
            "metered",
            Decimal("0.25"),
        )
        jobs = FundedResearchJobs(browser, budget, cumulative_input_limit=150)
        with sqlite3.connect(":memory:") as db:
            db.execute("CREATE TABLE calls (session_id TEXT)")
            jobs._check_budget(db, "workspace", "run", creating=True)
            jobs._check_budget(db, "workspace", "run")
            jobs.validate_requested_input({"maximum_input_tokens_per_session": 150})
            for changed_input in (None, 151, True):
                with self.assertRaises(projects.ProjectError):
                    jobs.validate_requested_input(
                        {"maximum_input_tokens_per_session": changed_input}
                    )
            for cap in (None, 151):
                changed = FundedResearchJobs(browser, budget, cumulative_input_limit=cap)
                with self.assertRaises(projects.ProjectError):
                    changed._check_budget(db, "workspace", "run")
            legacy = FundedResearchJobs(browser, budget)
            legacy._check_budget(db, "workspace", "legacy", creating=True)
            with self.assertRaises(projects.ProjectError):
                jobs._check_budget(db, "workspace", "legacy")
            self.assertEqual(
                db.execute(
                    "SELECT input_limit FROM provider_job_input_policy_v1 WHERE job_id='legacy'"
                ).fetchone(),
                (None,),
            )
            db.execute("DELETE FROM provider_job_input_caps_v1 WHERE job_id='run'")
            with self.assertRaises(projects.ProjectError):
                legacy._check_budget(db, "workspace", "run")

    def test_effective_input_cap_contract(self):
        for expected, requested in ((None, None), (150, 150), (2**63 - 1, 2**63 - 1)):
            require_cumulative_input_limit(expected, requested)
        for expected, requested in (
            (None, 150),
            (150, None),
            (150, 151),
            (1, True),
            (150, 150.0),
            (None, False),
            (0, 0),
            (2**63, 2**63),
        ):
            with (
                self.subTest(expected=expected, requested=requested),
                self.assertRaises(projects.ProjectError),
            ):
                require_cumulative_input_limit(expected, requested)
        browser = BrowserAuthority("owner", "generation", "fixture")
        jobs = FundedResearchJobs(
            browser, (10, 1000, "metered", Decimal("0.25")), cumulative_input_limit=150
        )
        self.assertEqual(jobs.cumulative_input_limit, 150)
        with sqlite3.connect(":memory:") as db:
            db.execute("CREATE TABLE calls (session_id TEXT)")
            jobs._check_budget(db, "workspace", "run", creating=True)
            db.execute("DELETE FROM provider_job_input_policy_v1")
            with self.assertRaises(projects.ProjectError):
                jobs._check_budget(db, "workspace", "run")

    def test_restore_original_scope_and_cap(self):
        budget = _restore_cap((4, 10000, "metered", 123456789), _limits("research"))
        self.assertEqual(budget.auxiliary_budget(), (4, 10000, "metered", Decimal("0.123456789")))
        for row in (None, (4, 0, "metered", 1), (4, 100, "unknown", 1)):
            with self.assertRaises(projects.ProjectError):
                _restore_cap(row, _limits("research"))
