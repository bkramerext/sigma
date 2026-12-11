"""Focused registered adaptive native projection contracts (no provider calls)."""

import json
import unittest

from sigma import research_admitted_evidence as evidence
from sigma.research_context_access import paired_investigator_binding


class RegisteredAdaptiveProjectionTests(unittest.TestCase):
    def test_visible_and_delivered_lineage_are_distinct(self):
        original = {
            "project_id": "project",
            "session_id": "session",
            "strategy_id": "peer",
            "digest": "a" * 64,
        }
        context = {
            "other_strategy_evidence": [
                {"artifact_id": "delivered", "strategy_id": "peer", "source_session_id": "session"},
                {
                    "artifact_id": "pointer",
                    "strategy_id": "peer",
                    "source_session_id": "session",
                    "evidence_availability": "pointer_only_original_not_supplied",
                },
                {
                    "artifact_id": "foreign",
                    "strategy_id": "foreign",
                    "source_session_id": "session",
                },
            ],
            "context_manifest": {"omitted_peer_evidence": {"artifact_ids": ["omitted"]}},
        }
        result = evidence.adaptive_history_projection(
            context, {key: original for key in ("delivered", "pointer", "omitted", "hidden")}
        )
        self.assertEqual(set(result["peer_lineage"]), {"delivered", "pointer", "omitted"})
        self.assertEqual(result["delivered_peer_ids"], ["delivered"])
        self.assertFalse(
            evidence.valid_adaptive_history({**result, "delivered_peer_ids": ["foreign"]})
        )

    def test_paired_binding_requires_settled_and_scoped_observation(self):
        row = {
            "request_id": "request",
            "kind": "peer_artifact",
            "target": "peer",
            "destination_role": "investigator",
            "destination_cycle": 2,
            "source_digest": "a" * 64,
            "artifact_id": "peer",
        }
        semantic = {
            "input": json.dumps({"context_retrieval_results": [row]}),
            "instructions": "Review.",
            "text": {"format": {"name": "research_investigator"}},
        }
        body = json.dumps({"input": semantic["input"], "instructions": "Review."}).encode()
        observed = evidence.observe_wire(body, "openai", semantic, "attempt", peer_lineage={})
        self.assertEqual(observed["adaptive_history"]["retrieval"], [row])
        step = {
            "id": "attempt",
            "role": "investigator",
            "strategy_id": "strategy",
            "cycle": 2,
            "status": "completed",
            "inference_admission_version": 1,
        }
        record = {
            "strategy_id": "strategy",
            "inference_admission_version": 1,
            "steps": [step],
        }
        request = {
            "request_id": "request",
            "paired_replay": True,
            "destination_role": "skeptic",
            "destination_cycle": 2,
        }

        def decode_audit(_audit):
            self.fail("Registered history must never invoke legacy audit decoding.")

        def binding(reader):
            return paired_investigator_binding(
                record, request, decode_audit=decode_audit, settled_reader=reader
            )

        self.assertIsNone(binding(None))
        self.assertIsNone(binding(lambda _step: None))
        self.assertEqual(binding(lambda _step: observed), row)
        other = {
            **observed,
            "adaptive_history": {
                **observed["adaptive_history"],
                "retrieval": [{**row, "destination_cycle": 1}],
            },
        }
        self.assertIsNone(binding(lambda _step: other))
        record["steps"].append(dict(step))
        self.assertIsNone(binding(lambda _step: observed))


if __name__ == "__main__":
    unittest.main()
