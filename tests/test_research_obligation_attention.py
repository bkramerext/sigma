"""Provider-free attention projection tests; integration remains in #979."""

import unittest
from copy import deepcopy

from sigma.research_obligation_attention import project_attention


def row(identifier, **fields):
    return {
        "obligation_id": identifier,
        "text": f"Research requirement {identifier}",
        "status": "unresolved",
        "text_complete": True,
        **fields,
    }


class AttentionTests(unittest.TestCase):
    def test_projection_does_not_mutate_or_close_authoritative_rows(self):
        ledger = [
            row("critical", importance={"level": "objective_blocking"}),
            row("admin", kind="administrative", importance={"level": "nonblocking_followup"}),
            row("unknown"),
            row("dependency"),
            row(
                "current",
                depends_on=["dependency"],
                epistemic_status="current_investigator_open_obligation",
            ),
            row("closed", status="addressed"),
        ]
        before = deepcopy(ledger)
        result = project_attention(ledger, active_limit=2)
        self.assertEqual(ledger, before)
        self.assertEqual(result.active_ids, ("critical", "dependency", "current"))
        self.assertEqual(result.protected_overflow, 1)
        self.assertEqual(
            {item.obligation_id: item.state for item in result.entries},
            {
                "critical": "active",
                "admin": "deprioritized",
                "unknown": "deferred",
                "dependency": "active",
                "current": "active",
            },
        )

    def test_onp_shaped_capacity_does_not_delete_history(self):
        ledger = [row(f"o{n}") for n in range(1, 152)]
        ledger.extend(
            row(
                f"o{n}",
                kind="administrative",
                importance={"level": "nonblocking_followup"},
            )
            for n in range(152, 200)
        )
        before = deepcopy(ledger)
        result = project_attention(ledger)
        self.assertEqual(len(result.entries), 199)
        self.assertEqual(len(result.active_ids), 48)
        self.assertEqual(sum(item.state == "deprioritized" for item in result.entries), 48)
        self.assertEqual(ledger, before)

    def test_ambiguous_admin_and_incomplete_text_are_not_low_value(self):
        ledger = [
            row("unknown-admin", kind="administrative"),
            row(
                "incomplete",
                kind="administrative",
                importance={"level": "nonblocking_followup"},
                text_complete=False,
            ),
        ]
        self.assertEqual(project_attention(ledger).active_ids, ("unknown-admin", "incomplete"))

    def test_invalid_identity_or_cap_rejected(self):
        with self.assertRaises(ValueError):
            project_attention([row("same"), row("same")])
        with self.assertRaises(ValueError):
            project_attention([row("a")], protected_ids=frozenset({"foreign"}))
        with self.assertRaises(ValueError):
            project_attention([row("a")], active_limit=0)


if __name__ == "__main__":
    unittest.main()
