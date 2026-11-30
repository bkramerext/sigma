"""Evidence dependency identity and outcome tests; no network or paid inference."""

import unittest

from sigma.research_evidence_dependencies import annotate_final_outcomes, blocked_outcome


class EvidenceDependencyTests(unittest.TestCase):
    def outcome(self, strategy="a", cycle=1, **fields):
        record = {"project_id": "project", "id": "session", "strategy_id": strategy}
        row = {
            "kind": "external_evidence",
            "target": "https://example.org/source",
            "request_id": f"request-{cycle}",
            "status": "missing",
            **fields,
        }
        context = {"context_retrieval_results": [row]}
        annotate_final_outcomes(record, context)
        return row

    def test_stable_key_across_cycles_and_scope_isolation(self):
        first = self.outcome()
        later = self.outcome(cycle=2)
        peer = self.outcome(strategy="b")
        self.assertNotEqual(first["request_id"], later["request_id"])
        self.assertEqual(first["dependency_key"], later["dependency_key"])
        self.assertEqual(first["condition_fingerprint"], later["condition_fingerprint"])
        self.assertNotEqual(first["dependency_key"], peer["dependency_key"])
        self.assertTrue(blocked_outcome(first))

    def test_changed_result_and_final_omission(self):
        first = self.outcome()
        delivered = self.outcome(status="available", passage_ids=["passage-a"], source_digest="a")
        omitted = self.outcome(
            status="omitted_dispatch_budget", passage_ids=["passage-a"], source_digest="a"
        )
        self.assertEqual(first["dependency_key"], delivered["dependency_key"])
        self.assertNotEqual(first["condition_fingerprint"], delivered["condition_fingerprint"])
        self.assertFalse(blocked_outcome(delivered))
        self.assertTrue(blocked_outcome(omitted))
        self.assertEqual(omitted["dependency_outcome"], "budget_or_size")
        self.assertIn("not a negative scientific test", omitted["dependency_qualification"])

    def test_no_access_granted_by_annotation(self):
        denied = self.outcome(status="missing", acquisition_status="denied")
        pending = self.outcome(status="missing", acquisition_status="pending")
        self.assertEqual(denied["dependency_outcome"], "inaccessible")
        self.assertEqual(pending["dependency_outcome"], "uncertain_delivery")
        self.assertNotIn("passage_ids", denied)
        self.assertEqual(denied["status"], "missing")


if __name__ == "__main__":
    unittest.main()
