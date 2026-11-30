"""Adversarial proposal and replay tests for obligation attention (#979)."""

import json
import unittest
from copy import deepcopy
from unittest.mock import patch

from sigma import research_obligation_curation as curation
from sigma.research_obligation_attention import ATTENTION_V2, ATTENTION_VERSION, dispatch_projection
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
    def test_dispatch_projections_detach_nested_authoritative_state(self):
        for version in (ATTENTION_VERSION, ATTENTION_V2):
            with self.subTest(version=version):
                ledger = [
                    row(
                        "a",
                        "Check whether x is finite",
                        importance={"level": "undetermined"},
                    )
                ]
                original = deepcopy(ledger)
                checkpoint = deterministic_curation(ledger, policy_version=version)
                curated, aliases = curated_dispatch_rows(
                    ledger, checkpoint, policy_version=version
                )
                self.assertEqual(curated, original)
                self.assertEqual(aliases, {})
                selected, omitted, _ = dispatch_projection(
                    curated, active_limit=5, policy_version=version
                )
                self.assertEqual(selected, [{**original[0], "attention_protected": False}])
                self.assertEqual(omitted, [])
                selected[0]["source_refs"][0]["artifact_id"] = "foreign"
                selected[0]["scope_assumptions"].append("changed")
                selected[0]["importance"]["level"] = "objective_blocking"
                self.assertEqual(curated, original)
                self.assertEqual(ledger, original)
                curated[0]["source_refs"][0]["artifact_id"] = "other"
                curated[0]["scope_assumptions"].clear()
                curated[0]["importance"]["level"] = "nonblocking_followup"
                self.assertEqual(ledger, original)
                self.assertEqual(
                    deterministic_curation(ledger, policy_version=version), checkpoint
                )

    def test_sparse_dense_dependency_validation_scaling(self):
        # Measure actual validation work, not timing-sensitive wall-clock gates.
        # 199-row ONP-scale fixture: a shared prerequisite graph plus leaf pairs.
        # Every candidate has a valid scoped dependency on the common graph.
        for shared, leaves in ((24, 24), (48, 48), (99, 100)):
            for dense in (False, True):
                with self.subTest(shared=shared, leaves=leaves, dense=dense):
                    ledger = [
                        row(
                            f"p{index}",
                            f"Verify prerequisite {index}",
                            depends_on=[
                                f"p{parent}"
                                for parent in range(0 if dense else max(0, index - 1), index)
                            ],
                        )
                        for index in range(shared)
                    ]
                    ledger.extend(
                        row(
                            f"l{index}",
                            f"Prove finite bound {index // 2}",
                            depends_on=[f"p{shared - 1}"],
                        )
                        for index in range(leaves)
                    )
                    before = deepcopy(ledger)
                    with patch.object(curation, "_scope", wraps=curation._scope) as scope:
                        checkpoint = deterministic_curation(ledger, policy_version=ATTENTION_V2)
                    count = scope.call_count
                    self.assertEqual(ledger, before)
                    self.assertEqual(
                        restore_aliases(ledger, checkpoint, policy_version=ATTENTION_V2),
                        {
                            group["alias_ids"][0]: group["canonical_id"]
                            for group in checkpoint["groups"]
                        },
                    )
                    self.assertEqual(len(checkpoint["groups"]), min(leaves // 2, 24))
                    self.assertGreaterEqual(count, shared * leaves)
                    edges = sum(len(item["depends_on"]) for item in ledger)
                    print(
                        f"Curation scaling: rows={len(ledger)} edges={edges} "
                        f"dense={dense} scope_calls={count}"
                    )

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

    def test_real_order_semantics_preserve_scope_original_ids_and_reverse_mapping(self):
        # Genuine body paraphrases, not only synonyms of "check whether".
        scope = ["x is real", "parameter a is fixed"]
        rows = [
            row("a", "Prove that x is strictly positive", scope_assumptions=scope),
            row("b", "Show that 0 < x", scope_assumptions=scope),
            row("c", "Prove that x > 0", scope_assumptions=scope),
        ]
        before = deepcopy(rows)
        legacy = deterministic_curation(rows)
        self.assertEqual(legacy["version"], "attention-curation-v1")
        self.assertEqual(legacy["groups"], [])
        checkpoint = deterministic_curation(rows, policy_version=ATTENTION_V2)
        self.assertEqual(checkpoint["version"], "attention-curation-v2")
        with self.assertRaises(ValueError):
            restore_aliases(rows, checkpoint, policy_version="attention-v1")
        self.assertEqual(
            checkpoint, deterministic_curation(rows[::-1], policy_version=ATTENTION_V2)
        )
        group = checkpoint["groups"][0]
        self.assertEqual(group["verification"], "scoped_real_order_v1")
        self.assertEqual(group["canonical_id"], "a")
        self.assertEqual(group["alias_ids"], ["b", "c"])
        saved = json.loads(json.dumps({"ledger": rows, "checkpoint": checkpoint}))
        self.assertEqual(saved["ledger"], before)
        self.assertEqual(
            restore_aliases(saved["ledger"], saved["checkpoint"]), {"b": "a", "c": "a"}
        )
        selected, _ = curated_dispatch_rows(rows, checkpoint)
        self.assertEqual(selected, rows[:1])
        self.assertEqual(rows, before)
        for changes in (
            {"text": "Prove that x >= 0"},
            {"text": "Prove that x is not positive"},
            {"text": "Check whether x > 0"},
            {"text": "Prove that X > 0"},
            {"scope_assumptions": ["x is real"]},
            {"scope_assumptions": ["x is complex"]},
            {"source_refs": [{"project_id": "foreign", "strategy_id": "strategy"}]},
            {"depends_on": ["different-prerequisite"]},
            {"basis_artifact_ids": ["other-evidence"]},
            {"basis_step_ids": ["other-step"]},
            {"importance": {"level": "objective_blocking"}},
        ):
            with self.subTest(changes=changes):
                changed = [rows[0], {**rows[1], **changes}]
                self.assertEqual(
                    deterministic_curation(changed, policy_version=ATTENTION_V2)["groups"], []
                )
                with self.assertRaises(ValueError):
                    validate_curation(
                        changed, proposal(changed, ["a", "b"]), policy_version=ATTENTION_V2
                    )
        for assumptions in ([], ["x is complex"], ["x is real", "x is not real"]):
            changed = [{**item, "scope_assumptions": assumptions} for item in rows[:2]]
            self.assertEqual(
                deterministic_curation(changed, policy_version=ATTENTION_V2)["groups"], []
            )
        reopened = combine_checkpoints(
            rows,
            checkpoint,
            checkpoint,
            protected_ids=frozenset({"b"}),
            policy_version=ATTENTION_V2,
        )
        self.assertEqual(restore_aliases(rows, reopened), {})
        self.assertEqual(rows, before)

    def test_real_order_integer_threshold_and_dependency_integrity(self):
        scope = ["x is real"]
        rows = [
            row("a", "Prove that x is at least 7", scope_assumptions=scope),
            row("b", "Prove that 7 <= x", scope_assumptions=scope),
        ]
        self.assertEqual(
            restore_aliases(rows, deterministic_curation(rows, policy_version=ATTENTION_V2)),
            {"b": "a"},
        )
        for text in ("Prove that x > 7", "Prove that x is at most 7"):
            changed = [rows[0], {**rows[1], "text": text}]
            self.assertEqual(
                deterministic_curation(changed, policy_version=ATTENTION_V2)["groups"], []
            )
        for dependencies in (["foreign"], ["a"], ["p"]):
            changed = [{**item, "depends_on": dependencies} for item in rows]
            if dependencies == ["p"]:
                changed.append(
                    row(
                        "p",
                        "Prove that x is positive",
                        scope_assumptions=scope,
                        depends_on=["q"],
                    )
                )
                changed.append(
                    row(
                        "q",
                        "Prove that x is finite",
                        scope_assumptions=scope,
                        depends_on=["p"],
                    )
                )
            with self.subTest(dependencies=dependencies):
                self.assertEqual(
                    deterministic_curation(changed, policy_version=ATTENTION_V2)["groups"], []
                )
                with self.assertRaises(ValueError):
                    validate_curation(
                        changed, proposal(changed, ["a", "b"]), policy_version=ATTENTION_V2
                    )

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
