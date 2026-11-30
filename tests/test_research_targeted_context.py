"""Question-specific context and peer isolation tests."""

import unittest

from sigma import research_sessions as sessions
from sigma.research_targeted_context import targeted_peer_candidates


def artifact(identifier, strategy, text, sequence, **overrides):
    return {
        "id": identifier,
        "strategy_id": strategy,
        "project_id": "project",
        "session_id": "session",
        "sequence": sequence,
        "claim_or_question": text,
        "method": text,
        "assumptions": ["finite domain"],
        "evidence_status": "unverified",
        **overrides,
    }


class TargetedContextTests(unittest.TestCase):
    def test_relevance_not_latest_peer_and_scope(self):
        local = artifact("own", "a", "spectral determinant", 1)
        relevant = artifact("relevant", "b", "spectral determinant", 2)
        unrelated = artifact("unrelated", "b", "combinatorial coloring", 3)
        contradictory = artifact(
            "contradiction",
            "c",
            "spectral determinant counterexample",
            4,
            coordinator_decision="stop_decisive_counterexample",
        )
        foreign = artifact("foreign", "c", "spectral determinant", 5, project_id="other")
        duplicates = [
            artifact("ambiguous", "b", "spectral determinant", 6),
            artifact("ambiguous", "c", "spectral determinant", 7),
        ]
        rows = [relevant, unrelated, contradictory, foreign, *duplicates]
        record = {
            "id": "session",
            "project_id": "project",
            "strategy_runs": [{"strategy_id": name} for name in ("a", "b", "c")],
            "artifacts": [local, *rows],
        }
        eligible = targeted_peer_candidates(record, "a", rows)
        self.assertEqual([row["id"] for row in eligible], ["relevant", "unrelated", "contradiction"])
        selected, omitted = sessions._select_peer_artifacts(
            eligible,
            query="spectral determinant",
            receiving_strategy_id="a",
            receiving_artifacts=[local],
            targeted=True,
        )
        self.assertEqual([row["id"] for row in selected], ["relevant", "contradiction"])
        self.assertEqual(omitted, ["unrelated"])
        legacy, _ = sessions._select_peer_artifacts(eligible, query="spectral determinant")
        self.assertIn("unrelated", [row["id"] for row in legacy])

    def test_own_latest_retained_but_unrelated_optional_history_not_replayed(self):
        rows = [
            artifact("relevant", "a", "spectral determinant", 1),
            artifact("unrelated", "a", "combinatorial coloring", 2),
            artifact("latest", "a", "integral transform", 3),
        ]
        selected, manifest = sessions._select_context_artifacts(
            rows, "investigator", None, [], query="spectral determinant", targeted=True
        )
        self.assertEqual([row["id"] for row in selected], ["relevant", "latest"])
        self.assertEqual(manifest["omitted_count"], 1)
        self.assertEqual(manifest["policy_version"], "targeted-v1")


if __name__ == "__main__":
    unittest.main()
