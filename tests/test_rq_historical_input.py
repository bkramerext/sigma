"""Independent projection contract tests (not a positive admission or live run)."""

import unittest
from copy import deepcopy

import test_rq_architecture_profiles as matched_profiles

from sigma.research_method_sources import methodology_digest
from sigma.rq_benchmarks import freeze
from sigma.rq_historical_input import freeze_history_projection, validate_history_projection


class HistoricalInputTests(unittest.TestCase):
    def fixture(self):
        record = matched_profiles.MatchedRunTests().admission()
        record["research_method_sources"]["sha256"] = methodology_digest(
            record["research_method_sources"]
        )
        record.update(
            reference_compilation={"status": "disabled", "attempts": []},
            prior_session_findings=[
                {
                    "id": "finding",
                    "strategy_id": "s",
                    "session_id": "original",
                    "claim_or_question": "Keep the original argument, including its limitation.",
                    "extract_truncated_fields": [],
                    "source_readiness": {"state": "narrative_unverified"},
                }
            ],
            prior_session_obligations=[
                {
                    "obligation_id": "obligation",
                    "strategy_id": "s",
                    "text": "Resolve the boundary case.",
                    "text_complete": True,
                    "source_artifact_ids": ["finding"],
                }
            ],
            prior_session_failures=[
                {"attempt_id": "failure", "strategy_id": "s", "failure_kind": "timeout"}
            ],
            prior_session_findings_omitted=0,
            prior_session_obligations_omitted=0,
            prior_session_failures_omitted=0,
            prior_session_findings_omitted_source_ids=[],
            prior_session_obligation_omitted_ids=[],
            prior_session_failure_omitted_attempt_ids=[],
            prior_session_obligation_omitted_by_strategy={},
            prior_session_obligation_omitted_ids_by_strategy={},
            approved_continuations=[],
            matched_arm_initial_questions=[{"strategy_id": "s", "question": "Test the claim."}],
        )
        source = {"session_id": "original", "artifact_id": "finding"}
        record["initial_question_source"] = source
        record["strategy_runs"][0]["initial_question_source"] = source
        inventory = {
            "prior_session_findings": deepcopy(record["prior_session_findings"]),
            "prior_session_obligations": deepcopy(record["prior_session_obligations"]),
            "prior_session_failures": deepcopy(record["prior_session_failures"]),
            "approved_continuations": [],
            "initial_question_provenance": {
                "primary": deepcopy(source),
                "strategies": [{"strategy_id": "s", "source": deepcopy(source)}],
            },
        }
        access = {
            "mode": "bounded_live",
            "source_sha256": "a" * 64,
            "external_acquisition": False,
            "external_tools": False,
            "external_synthesis": False,
        }
        return record, inventory, access

    def build(self, record, inventory, access):
        return freeze_history_projection(
            record, access=access, expected_source_sha256="a" * 64, history_inventory=inventory
        )

    def test_exact_detached_history_and_physical_identity_independence(self):
        record, inventory, access = self.fixture()
        before = deepcopy(record)
        frozen = self.build(record, inventory, access)
        physical = deepcopy(record)
        physical.update(project_id="different-project", id="different-run")
        actual = validate_history_projection(
            physical, frozen, frozen["sha256"], access=access, history_inventory=inventory
        )
        self.assertEqual(actual["prior_findings"], inventory["prior_session_findings"])
        self.assertEqual(actual["prior_obligations"], inventory["prior_session_obligations"])
        self.assertEqual(actual["prior_failures"], inventory["prior_session_failures"])
        self.assertEqual(
            actual["initial_question_provenance"], inventory["initial_question_provenance"]
        )
        self.assertFalse(frozen["dispatch_authorized"])
        self.assertFalse(frozen["source_bytes_verified_here"])
        actual["prior_findings"][0]["claim_or_question"] = "mutation"
        self.assertEqual(record, before)
        self.assertEqual(frozen, self.build(record, inventory, access))

    def test_omissions_truncation_and_identity_mismatch_fail_closed(self):
        record, inventory, access = self.fixture()
        changes = (
            {"prior_session_findings_omitted": 1},
            {"prior_session_obligations_omitted": True},
            {"prior_session_failure_omitted_attempt_ids": ["failure"]},
            {"prior_session_findings": []},
            {"prior_session_obligations": []},
            {"prior_session_failures": []},
            {"matched_arm_initial_questions": []},
            {"initial_question_source": {"artifact_id": "foreign"}},
        )
        for change in changes:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.build({**record, **change}, inventory, access)
        for field, change in (
            ("prior_session_findings", {"extract_truncated_fields": ["method"]}),
            ("prior_session_obligations", {"source_refs_omitted_count": 1}),
            ("prior_session_obligations", {"text_complete": False}),
        ):
            altered = deepcopy(record)
            altered[field][0].update(change)
            forged_inventory = deepcopy(inventory)
            forged_inventory[field] = deepcopy(altered[field])
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.build(altered, forged_inventory, access)
        altered = deepcopy(record)
        altered.pop("prior_session_failures_omitted")
        with self.assertRaises(ValueError):
            self.build(altered, inventory, access)

    def test_access_change_and_rehashed_projection_do_not_grant_equivalence(self):
        record, inventory, access = self.fixture()
        frozen = self.build(record, inventory, access)
        for change in (
            {"external_acquisition": True},
            {"external_tools": True},
            {"external_synthesis": True},
            {"source_sha256": "b" * 64},
            {"mode": "mock_fixture_only"},
            {"unknown_tool": True},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.build(record, inventory, {**access, **change})
        altered = deepcopy(record)
        altered["uploaded_project_evidence"] = [{"id": "source"}]
        with self.assertRaises(ValueError):
            self.build(altered, inventory, access)
        altered = deepcopy(record)
        altered["research_method_sources"]["sources"] = [{"url": "https://example.invalid"}]
        altered["research_method_sources"]["sha256"] = methodology_digest(
            altered["research_method_sources"]
        )
        with self.assertRaises(ValueError):
            self.build(altered, inventory, access)
        changed = deepcopy(frozen)
        changed["starting_input"]["objective"] = "Different objective"
        changed["sha256"] = freeze(
            {key: value for key, value in changed.items() if key != "sha256"}
        )
        with self.assertRaises(ValueError):
            validate_history_projection(
                record, changed, frozen["sha256"], access=access, history_inventory=inventory
            )
        with self.assertRaises(ValueError):
            validate_history_projection(
                record, changed, changed["sha256"], access=access, history_inventory=inventory
            )


if __name__ == "__main__":
    unittest.main()
