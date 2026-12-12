"""Offline ordinary budget arithmetic and immutable cap regression."""

import unittest
from decimal import Decimal
from pathlib import Path

from sigma import cloud_workspaces, projects
from sigma.provider_admission import FencedQuota, ProviderLimitError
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

    def test_common_limit_is_not_provider_fallback(self):
        common = ProviderLimitError("gemini", "operation_cap", "Operation limit")
        sponsor = ProviderLimitError("chatgpt_sponsored", "sponsored_allowance", "Allowance")
        self.assertEqual(common.availability()["scope"], "shared")
        self.assertEqual(sponsor.availability()["scope"], "provider")

    def test_restore_original_scope_and_cap(self):
        budget = _restore_cap((4, 10000, "metered", 123456789), _limits("research"))
        self.assertEqual(budget.auxiliary_budget(), (4, 10000, "metered", Decimal("0.123456789")))
        for row in (None, (4, 0, "metered", 1), (4, 100, "unknown", 1)):
            with self.assertRaises(projects.ProjectError):
                _restore_cap(row, _limits("research"))
