"""Evidence dependency identity and outcome tests; no network or paid inference."""

import asyncio
import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from sigma import project_evidence, research_sessions, research_supplied_evidence
from sigma.projects import initialize_project
from sigma.research_evidence_dependencies import (
    acquisition_condition,
    acquisition_decision,
    annotate_final_outcomes,
    blocked_outcome,
    legacy_acquisition_conditions,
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

    def test_historical_condition_and_own_failure_do_not_authorize_retry(self):
        authority = (frozenset({"https://example.org/source"}), 2)
        missing = {"status": "missing", "passages": []}
        failed = {"status": "inaccessible", "passages": [], "unusable_source_count": 1}
        condition = acquisition_condition(authority, missing)
        self.assertEqual(condition, acquisition_condition(authority, failed))
        old = next(iter(legacy_acquisition_conditions(authority, failed)))
        self.assertNotEqual(old, condition)
        self.assertEqual(
            acquisition_decision(
                [{"dependency_key": "key", "acquisition_condition": old, "status": "unavailable"}],
                key="key",
                condition=condition,
                request_id="later",
                legacy_conditions=legacy_acquisition_conditions(authority, failed),
            )[0],
            "suppress_unchanged_blocker",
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

    async def test_real_durable_failure_reopens_only_changed_trusted_condition(self):
        url = "https://example.org/evidence"
        second = "https://example.org/approved-alternative"
        session_id = str(uuid4())
        record: dict[str, Any] = {"project_id": "project", "id": session_id}
        authority = [(frozenset({url}), 2)]
        cycle = [1]
        calls = []
        body = b"Exact conditional boundary evidence from the saved source."

        def slot(saved, strategy_id, role, target_cycle):
            return {**saved, "strategy_id": strategy_id, "current_question": "conditional boundary"}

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

        def transport(target):
            calls.append(target)
            if len(calls) == 1:
                raise ValueError("http_403")
            return body, "text/plain", target

        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "durable.sigma"
            initialize_project(path, "Durable evidence", "Conditional boundary")
            with (
                patch.object(
                    research_sessions, "_read", side_effect=lambda *args: deepcopy(record)
                ),
                patch.object(research_sessions, "_save", side_effect=save),
                patch.object(
                    research_supplied_evidence,
                    "_optional_authority",
                    side_effect=lambda *args: authority[0],
                ),
                patch.object(research_supplied_evidence, "_optional_role_slot", side_effect=slot),
                patch.object(
                    research_supplied_evidence,
                    "_fetch_url_once",
                    side_effect=AssertionError("Unexpected live call"),
                ),
            ):

                async def service():
                    await research_supplied_evidence.service_optional_role_evidence(
                        str(path),
                        session_id,
                        "strategy",
                        "investigator",
                        cycle[0],
                        asyncio.Lock(),
                        request_resolver=requests,
                        transport=transport,
                    )

                await service()
                first = record["optional_external_evidence_requests"][-1]
                self.assertEqual(first["status"], "unavailable")
                self.assertEqual(calls, [url])
                cycle[0] = 2
                await service()
                suppressed = record["optional_external_evidence_requests"][-1]
                self.assertEqual(
                    suppressed["acquisition_condition"], first["acquisition_condition"]
                )
                self.assertEqual(suppressed["acquisition_decision"], "suppress_unchanged_blocker")
                self.assertEqual(calls, [url])
                # Only a changed trusted policy can reopen a permanent failure.
                authority[0] = (frozenset({url, second}), 2)
                cycle[0] = 3
                await service()
                delivered = record["optional_external_evidence_requests"][-1]
                self.assertEqual(delivered["status"], "available")
                self.assertNotEqual(
                    delivered["acquisition_condition"], first["acquisition_condition"]
                )
                self.assertEqual(calls, [url, url])
                ledger_member = (
                    f"artifacts/source_material/snapshots/{session_id}/optional/acquisition.json"
                )
                raw = project_evidence._read(str(path), ledger_member)
                assert raw is not None
                ledger = json.loads(raw)
                self.assertEqual(ledger["attempt_limit"], 2)
                self.assertEqual(len(ledger["attempts"]), 2)
                source = ledger["attempts"][1]["source"]
                self.assertEqual(project_evidence._read(str(path), source["snapshot_path"]), body)
                lookup = research_supplied_evidence.research_source_quality.lookup_saved_passages(
                    record, query=url
                )
                self.assertEqual(lookup["status"], "available")
                self.assertEqual(lookup["passages"][0]["text"], body.decode())
                cycle[0] = 4
                await service()
                self.assertEqual(calls, [url, url])
                self.assertEqual(
                    record["optional_external_evidence_requests"][-1]["acquisition_decision"],
                    "reuse_verified_snapshot",
                )
                self.assertEqual(project_evidence._read(str(path), ledger_member), raw)

    def test_durable_condition_cycle_cap_revocation_and_pending(self):
        url = "https://example.org/evidence"
        session_id = str(uuid4())
        calls = []

        def fail(target):
            calls.append(target)
            raise ValueError("http_403")

        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "retry-fences.sigma"
            initialize_project(path, "Retry fences", "Conditional evidence")
            with patch.object(research_sessions, "_read", return_value={"id": session_id}):

                def acquire(condition, *, allowed=True, cap=3, transport=fail):
                    return research_supplied_evidence.acquire_external_evidence(
                        str(path),
                        session_id,
                        url,
                        query="conditional evidence",
                        approved_urls=frozenset({url}),
                        attempt_limit=cap,
                        transport=transport,
                        retry_condition=condition,
                        authority_check=lambda: allowed,
                    )

                a, b, c = "a" * 64, "b" * 64, "c" * 64
                self.assertEqual(acquire(a)["status"], "unavailable")
                self.assertEqual(acquire(a)["status"], "unavailable")
                self.assertEqual(acquire(b, allowed=False)["status"], "denied")
                self.assertEqual(calls, [url])
                self.assertEqual(acquire(b)["status"], "unavailable")
                self.assertEqual(acquire(a)["status"], "unavailable")
                self.assertEqual(calls, [url, url])

                def interrupted(target):
                    calls.append(target)
                    raise KeyboardInterrupt

                with self.assertRaises(KeyboardInterrupt):
                    acquire(c, transport=interrupted)
                self.assertEqual(acquire("d" * 64)["status"], "pending")
                self.assertEqual(calls, [url, url, url])

    def test_conditionless_legacy_failure_and_immutable_cap(self):
        url = "https://example.org/evidence"
        session_id = str(uuid4())
        calls = []

        def fail(target):
            calls.append(target)
            raise ValueError("http_403")

        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "legacy-fences.sigma"
            initialize_project(path, "Legacy fences", "Conditional evidence")
            with patch.object(research_sessions, "_read", return_value={"id": session_id}):
                kwargs: dict[str, Any] = {
                    "query": "conditional evidence",
                    "approved_urls": frozenset({url}),
                    "transport": fail,
                    "authority_check": lambda: True,
                }
                first = research_supplied_evidence.acquire_external_evidence(
                    str(path), session_id, url, attempt_limit=1, **kwargs
                )
                later = research_supplied_evidence.acquire_external_evidence(
                    str(path),
                    session_id,
                    url,
                    attempt_limit=4,
                    retry_condition="a" * 64,
                    **kwargs,
                )
                self.assertEqual(first, later)
                self.assertEqual(calls, [url])


if __name__ == "__main__":
    unittest.main()
