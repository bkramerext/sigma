"""Adversarial proposal and replay tests for obligation attention (#979)."""

import json
import unittest
from copy import deepcopy

from sigma.research_obligation_curation import (
    combine_checkpoints,
    curated_dispatch_rows,
    deterministic_curation,
    ledger_revision,
    restore_aliases,
    validate_curation,
)


def row(identifier, text, **fields):
    return {
        "obligation_id": identifier,
        "text": text,
        "text_complete": True,
        "status": "unresolved",
        "scope_assumptions": ["x > 0"],
        "source_refs": [
            {"project_id": "project", "strategy_id": "strategy", "artifact_id": identifier}
        ],
        **fields,
    }


def proposal(ledger, ids, operation="equivalence"):
    return {
        "base_revision": ledger_revision(ledger),
        "operations": [
            {
                "operation": operation,
                "obligation_ids": ids,
                "rationale": "These requests have the same scoped proposition.",
            }
        ],
    }


class CurationTests(unittest.TestCase):
    def test_canonical_identity_and_replay_preserve_originals(self):
        ledger = [
            row("b", "Verify whether x is finite"),
            row("a", "Check whether x is finite"),
        ]
        original = deepcopy(ledger)
        checkpoint = validate_curation(ledger, proposal(ledger, ["b", "a"]))
        self.assertEqual(checkpoint, validate_curation(ledger[::-1], proposal(ledger, ["a", "b"])))
        self.assertEqual(restore_aliases(ledger, json.loads(json.dumps(checkpoint))), {"b": "a"})
        self.assertEqual(ledger, original)
        self.assertEqual([item["status"] for item in ledger], ["unresolved", "unresolved"])

    def test_exact_conjunction_subsumption_preserves_stronger_id_and_originals(self):
        rows = [
            row("a", "Prove that x is positive"),
            row("b", "Prove that x is finite"),
            row("z", "Prove that (x is positive) and (x is finite)"),
        ]
        before = deepcopy(rows)
        checkpoint = validate_curation(rows, proposal(rows, ["a", "b", "z"], "subsumption"))
        self.assertEqual(restore_aliases(rows, checkpoint), {"a": "z", "b": "z"})
        selected, aliases = curated_dispatch_rows(rows, checkpoint)
        self.assertEqual([item["obligation_id"] for item in selected], ["z"])
        self.assertEqual(rows, before)
        self.assertEqual(aliases["a"], "z")
        for change in (
            {"scope_assumptions": ["x < 0"]},
            {"text": "Prove that (x is positive) or (x is finite)"},
            {"text": "Prove that (x is not positive) and (x is finite)"},
            {"text": "Verify whether (x is positive) and (x is finite)"},
        ):
            changed = [*rows[:2], {**rows[2], **change}]
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_curation(changed, proposal(changed, ["a", "b", "z"], "subsumption"))
        reopened = combine_checkpoints(
            rows, deterministic_curation(rows), checkpoint, protected_ids=frozenset({"a"})
        )
        self.assertEqual(restore_aliases(rows, reopened), {})

    def test_deterministic_groups_do_not_transfer_closure(self):
        ledger = [
            row("b", "Verify whether x is finite"),
            row("a", "Check whether x is finite"),
            row("c", "Check whether x is finite", status="blocked"),
        ]
        checkpoint = deterministic_curation(ledger)
        selected, aliases = curated_dispatch_rows(ledger, checkpoint)
        self.assertEqual(aliases, {"b": "a"})
        self.assertEqual([item["obligation_id"] for item in selected], ["a", "c"])
        ledger[1]["status"] = "addressed"
        with self.assertRaises(ValueError):
            curated_dispatch_rows(ledger, checkpoint)
        _, aliases = curated_dispatch_rows(ledger, deterministic_curation(ledger))
        self.assertEqual(aliases, {})
        self.assertEqual(ledger[0]["status"], "unresolved")

    def test_distinct_assumptions_negation_scope_dependencies_and_evidence(self):
        first = row("a", "Check whether x is finite")
        second = row("b", "Verify whether x is finite")
        variants = (
            {"scope_assumptions": ["x < 0"]},
            {"text": "Verify whether x is not finite"},
            {"source_refs": [{"project_id": "project", "strategy_id": "other"}]},
            {"depends_on": ["missing"]},
            {"basis_artifact_ids": ["different-evidence"]},
            {"text_complete": False},
            {"importance": {"level": "objective_blocking"}},
            {"status": "addressed"},
            {"status": "blocked"},
        )
        for fields in variants:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                ledger = [first, {**second, **fields}]
                validate_curation(ledger, proposal(ledger, ["a", "b"]))

    def test_reject_closure_unknown_id_overlap_stale_and_subsumption(self):
        ledger = [
            row("a", "Check whether x is finite"),
            row("b", "Verify whether x is finite"),
            row("c", "Determine whether x is finite"),
        ]
        for ids, operation in (
            (["a", "foreign"], "equivalence"),
            (["a", "a"], "equivalence"),
            (["a", "b"], "subsumption"),
            (["a", "b"], "addressed"),
        ):
            with self.subTest(ids=ids, operation=operation), self.assertRaises(ValueError):
                validate_curation(ledger, proposal(ledger, ids, operation))
        raw = proposal(ledger, ["a", "b"])
        raw["operations"].append(proposal(ledger, ["b", "c"])["operations"][0])
        with self.assertRaises(ValueError):
            validate_curation(ledger, raw)
        checkpoint = validate_curation(ledger, proposal(ledger, ["a", "b"]))
        changed = [{**ledger[0], "status": "addressed"}, *ledger[1:]]
        with self.assertRaises(ValueError):
            restore_aliases(changed, checkpoint)
        with self.assertRaises(ValueError):
            restore_aliases(ledger, {**checkpoint, "operation_id": "tampered"})


if __name__ == "__main__":
    unittest.main()
