"""Evidence dependency identity and outcome tests; no network or paid inference."""

import asyncio
import unittest
from copy import deepcopy
from typing import Any
from unittest.mock import patch

from sigma import research_sessions, research_supplied_evidence
from sigma.research_evidence_dependencies import (
    acquisition_condition,
    acquisition_decision,
    annotate_final_outcomes,
    blocked_outcome,
)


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

    def test_final_portfolio_context_resolves_strategy_without_cross_scope(self):
        record = {
            "project_id": "project",
            "id": "session",
            "strategy_runs": [{"strategy_id": "a"}, {"strategy_id": "b"}],
        }
        for strategy in ("a", "foreign"):
            row = {
                "kind": "external_evidence",
                "target": "https://example.org/source",
                "request_id": "request",
                "status": "missing",
            }
            annotate_final_outcomes(
                record, {"strategy": {"id": strategy}, "context_retrieval_results": [row]}
            )
            self.assertEqual("dependency_key" in row, strategy == "a")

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


class AcquisitionPolicyTests(unittest.IsolatedAsyncioTestCase):
    def test_retry_does_not_cross_dependency_or_condition(self):
        prior = {
            "dependency_key": "key",
            "acquisition_condition": "condition",
            "request_id": "request-a",
            "status": "unavailable",
            "retryable": True,
        }
        self.assertEqual(
            acquisition_decision([prior], key="key", condition="condition", request_id="request-a")[
                0
            ],
            "suppress_unchanged_blocker",
        )
        self.assertEqual(
            acquisition_decision([prior], key="key", condition="condition", request_id="request-b")[
                0
            ],
            "bounded_transient_retry",
        )
        for key, condition in (("peer", "condition"), ("key", "changed")):
            self.assertEqual(
                acquisition_decision([prior], key=key, condition=condition, request_id="b")[0],
                "evaluate_changed_or_new_condition",
            )
        pending = {**prior, "status": "pending"}
        self.assertEqual(
            acquisition_decision(
                [pending], key="key", condition="condition", request_id="request-b"
            )[0],
            "suppress_uncertain_delivery",
        )
        self.assertNotEqual(
            acquisition_condition(None, {"status": "missing"}),
            acquisition_condition(
                (frozenset({"https://example.org/source"}), 4), {"status": "missing"}
            ),
        )

    async def test_actual_optional_service_suppresses_then_reopens_on_access_change(self):
        url = "https://example.org/source"
        record: dict[str, Any] = {"project_id": "project", "id": "session"}
        authorities = [(frozenset({url}), 3)]
        cycle = [1]
        calls = []

        def slot(saved, strategy_id, role, target_cycle):
            return {**saved, "strategy_id": strategy_id, "current_question": "specific evidence"}

        def requests(saved, role, target_cycle):
            return [
                {
                    "request_id": f"{target_cycle:064x}",
                    "kind": "external_evidence",
                    "target": url,
                }
            ]

        def save(path, updated):
            record.clear()
            record.update(deepcopy(updated))

        def acquire(*args, **kwargs):
            calls.append(kwargs["attempt_limit"])
            if len(calls) == 1:
                return {"status": "unavailable", "reason": "http_404", "sources": []}
            return {
                "status": "available",
                "reason": None,
                "sources": [{"id": "external:fixture", "status": "retrieved"}],
            }

        with (
            patch.object(research_sessions, "_read", side_effect=lambda *args: deepcopy(record)),
            patch.object(research_sessions, "_save", side_effect=save),
            patch.object(
                research_supplied_evidence,
                "_optional_authority",
                side_effect=lambda *args: authorities[0],
            ),
            patch.object(research_supplied_evidence, "_optional_role_slot", side_effect=slot),
            patch.object(
                research_supplied_evidence, "acquire_external_evidence", side_effect=acquire
            ),
            patch.object(
                research_supplied_evidence.research_source_quality,
                "lookup_saved_passages",
                return_value={"status": "missing", "passages": []},
            ),
        ):

            async def service():
                await research_supplied_evidence.service_optional_role_evidence(
                    "/fixture",
                    "session",
                    "strategy",
                    "investigator",
                    cycle[0],
                    asyncio.Lock(),
                    request_resolver=requests,
                )

            await service()
            cycle[0] = 2
            await service()
            self.assertEqual(calls, [3])
            self.assertEqual(
                record["optional_external_evidence_requests"][-1]["acquisition_decision"],
                "suppress_unchanged_blocker",
            )
            # Changed authority re-enters the existing acquisition service;
            # that service, not this policy, decides whether transport is allowed.
            authorities[0] = (frozenset({url}), 4)
            cycle[0] = 3
            await service()
            self.assertEqual(calls, [3, 4])
            self.assertEqual(
                record["optional_external_evidence_requests"][-1]["status"], "available"
            )
            self.assertEqual(record["optional_external_evidence"][0]["id"], "external:fixture")


if __name__ == "__main__":
    unittest.main()
