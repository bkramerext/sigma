"""Evidence dependency identity and outcome tests; no network or paid inference."""

import ast
import asyncio
import base64
import hashlib
import json
import os
import unittest
import zlib
from collections import Counter
from copy import deepcopy
from dataclasses import FrozenInstanceError
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import httpx
from provider_replay import ReplayMismatch, synthetic_transport
from research_sessions_part1 import (
    execution_tool_fixture,
    investigation,
    provider_response,
    setup,
    skeptic,
    wait_for,
)

from sigma import (
    project_evidence,
    project_transfer,
    python_sandbox,
    research_adaptive_iteration_records,
    research_batch,
    research_sessions,
    research_source_quality,
    research_supplied_evidence,
)
from sigma.context_optimization import compact_json, pipeline, structural
from sigma.context_optimization.wire_context import decode_context
from sigma.projects import ProjectError, create_strategy, initialize_project
from sigma.research_adaptive_schedule import diagnostics
from sigma.research_evidence_dependencies import (
    AcquisitionObservation,
    EvidenceScope,
    LookupFacts,
    acquisition_condition,
    acquisition_decision,
    acquisition_history,
    annotate_final_outcomes,
    blocked_outcome,
    dependency_key,
    evidence_scope,
    legacy_acquisition_conditions,
    lookup_facts,
)
from sigma.research_iteration import AcceptedRole, PairObservation, Scope
from sigma.research_verification_observations import (
    VERIFICATION_VERSION,
    VerificationFacts,
    _verification_fingerprint,
    accepted_verification_audit,
    accepted_verification_outcomes,
    annotate_verification_outcomes,
    valid_verification_outcome,
    verification_context_facts,
    verification_enabled,
    verification_facts,
)
from sigma.rq_architecture_profiles import profiles
from sigma.rq_matched_runs import _wire_diagnostics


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
        annotate_final_outcomes(evidence_scope(record, context), context)
        return context["context_retrieval_results"][0]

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
            context = {"strategy": {"id": strategy}, "context_retrieval_results": [row]}
            annotate_final_outcomes(evidence_scope(record, context), context)
            self.assertEqual(
                "dependency_key" in context["context_retrieval_results"][0], strategy == "a"
            )
            self.assertNotIn("dependency_key", row)

    def test_wire_annotation_does_not_mutate_shared_saved_history(self):
        row = {
            "kind": "external_evidence",
            "target": "https://example.org/source",
            "status": "available",
            "passage_ids": ["passage"],
        }
        record = {
            "project_id": "project",
            "id": "session",
            "strategy_id": "strategy",
            "saved_rows": [row],
        }
        before = deepcopy(record)
        context = {"context_retrieval_results": record["saved_rows"]}
        annotate_final_outcomes(evidence_scope(record, context), context)
        annotated = context["context_retrieval_results"][0]
        self.assertEqual(annotated["dependency_outcome"], "delivered")
        annotated["passage_ids"].append("foreign")
        self.assertEqual(record, before)
        invalid = {"context_retrieval_results": [{**row, "kind": " "}]}
        annotate_final_outcomes(evidence_scope(record, invalid), invalid)
        self.assertNotIn("dependency_key", invalid["context_retrieval_results"][0])

    def test_evidence_adapter_import_boundary(self):
        root = Path(__file__).resolve().parents[1] / "src/sigma"
        allowed = {
            "research_evidence_dependencies": set(),
            "research_verification_observations": {
                # Pure wire decoding is allowed; policy/storage authority is not.
                "sigma.context_optimization",
                "sigma.projects",
                "sigma.python_sandbox",
                "sigma.research_evidence_catalog",
                "sigma.research_evidence_dependencies",
            },
        }
        for module, expected in allowed.items():
            with self.subTest(module=module):
                actual = set()
                for node in ast.walk(ast.parse((root / f"{module}.py").read_text())):
                    if isinstance(node, ast.ImportFrom):
                        if node.level or node.module == "sigma":
                            self.fail("Unexpected relative or ambient package import")
                        if node.module and node.module.startswith("sigma."):
                            actual.add(node.module)
                    elif isinstance(node, ast.Import):
                        actual.update(
                            alias.name for alias in node.names if alias.name.startswith("sigma")
                        )
                self.assertEqual(actual, expected)

    def test_supplied_evidence_io_port_has_no_reverse_dependency(self):
        root = Path(__file__).resolve().parents[1] / "src/sigma"
        tree = ast.parse((root / "research_supplied_evidence.py").read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                self.assertNotIn("research_sessions", node.module or "")
                self.assertNotIn("research_context_access", node.module or "")
                self.assertFalse(
                    {"research_sessions", "research_context_access"}
                    & {alias.name for alias in node.names}
                )
            elif isinstance(node, ast.Import):
                self.assertFalse(
                    any(
                        name in alias.name
                        for alias in node.names
                        for name in ("research_sessions", "research_context_access")
                    )
                )
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                self.assertNotIn(node.func.id, {"import_module", "find_spec", "__import__"})

    def test_typed_facts_reject_mutable_and_incomplete_proposals(self):
        record = {"project_id": "project", "id": "session", "strategy_id": "a"}
        context = {"strategy": {"id": "a"}}
        scope = evidence_scope(record, context)
        assert scope is not None
        with self.assertRaises(FrozenInstanceError):
            scope.strategy_id = "foreign"  # type: ignore[misc]
        record["strategy_id"] = "b"
        self.assertEqual(scope.strategy_id, "a")
        self.assertIsNone(evidence_scope(record, context))
        with self.assertRaises(ValueError):
            EvidenceScope("project", "", "a")
        with self.assertRaises(ValueError):
            LookupFacts("available", [], "null")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            AcquisitionObservation("key", "condition", None, "pending", None, 1)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            VerificationFacts(True, "p", "s", "a", "/fixture", "step", [])  # type: ignore[arg-type]
        lookup = {
            "status": "available",
            "passages": [{"id": "passage", "content_sha256": "digest", "extract_sha256": "span"}],
            "source_access": {"scope": ["allowed"]},
        }
        facts = lookup_facts(lookup)
        condition = acquisition_condition(None, facts)
        lookup["source_access"]["scope"].append("foreign")
        self.assertEqual(acquisition_condition(None, facts), condition)
        self.assertNotEqual(acquisition_condition(None, lookup_facts(lookup)), condition)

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
    async def test_evidence_io_port_frozen_and_missing_resolver_fails_closed(self):
        saved = {"project_id": "project", "id": "session"}
        with (
            patch.object(research_supplied_evidence, "_optional_role_slot", return_value=saved),
            patch.object(research_supplied_evidence, "acquire_external_evidence") as acquire,
        ):

            def read(path, identifier):
                return deepcopy(saved)

            def save(path, record):
                self.fail("Missing resolver must not write session state")

            def authority(path, identifier, record):
                return frozenset({"https://example.org/source"}), 2

            port = research_supplied_evidence.EvidenceIOPort(read, save, authority, None)
            with self.assertRaises(FrozenInstanceError):
                port.resolve_requests = lambda *args: []  # type: ignore[misc]
            with self.assertRaises(ValueError):
                research_supplied_evidence.EvidenceIOPort(
                    None,  # type: ignore[arg-type]
                    save,
                    authority,
                    None,
                )
            with self.assertRaises(ValueError):
                research_supplied_evidence.EvidenceIOPort(
                    read,
                    save,
                    authority,
                    [],  # type: ignore[arg-type]
                )
            await research_supplied_evidence.service_optional_role_evidence(
                "/fixture", "session", "strategy", "investigator", 1, asyncio.Lock(), port=port
            )
            acquire.assert_not_called()
            self.assertEqual(saved, {"project_id": "project", "id": "session"})

    def test_retry_does_not_cross_dependency_or_condition(self):
        prior = {
            "dependency_key": "key",
            "acquisition_condition": "condition",
            "request_id": "request-a",
            "status": "unavailable",
            "retryable": True,
        }
        self.assertEqual(
            acquisition_decision(
                acquisition_history([prior]),
                key="key",
                condition="condition",
                request_id="request-a",
            )[0],
            "suppress_unchanged_blocker",
        )
        self.assertEqual(
            acquisition_decision(
                acquisition_history([prior]),
                key="key",
                condition="condition",
                request_id="request-b",
            )[0],
            "bounded_transient_retry",
        )
        for key, condition in (("peer", "condition"), ("key", "changed")):
            self.assertEqual(
                acquisition_decision(
                    acquisition_history([prior]), key=key, condition=condition, request_id="b"
                )[0],
                "evaluate_changed_or_new_condition",
            )
        pending = {**prior, "status": "pending"}
        self.assertEqual(
            acquisition_decision(
                acquisition_history([pending]),
                key="key",
                condition="condition",
                request_id="request-b",
            )[0],
            "suppress_uncertain_delivery",
        )
        self.assertNotEqual(
            acquisition_condition(None, lookup_facts({"status": "missing"})),
            acquisition_condition(
                (frozenset({"https://example.org/source"}), 4), lookup_facts({"status": "missing"})
            ),
        )

    def test_acquisition_decision_returns_detached_history_observation(self):
        prior = {
            "dependency_key": "key",
            "acquisition_condition": "condition",
            "request_id": "request-a",
            "status": "unavailable",
            "details": {"attempts": ["first"]},
        }
        history = [prior]
        before = deepcopy(history)
        decision, observed = acquisition_decision(
            acquisition_history(history), key="key", condition="condition", request_id="request-b"
        )
        self.assertEqual(decision, "suppress_unchanged_blocker")
        assert observed is not None
        with self.assertRaises(FrozenInstanceError):
            observed.status = "available"  # type: ignore[misc]
        self.assertFalse(hasattr(observed, "details"))
        self.assertEqual(history, before)
        prior["status"] = "available"
        self.assertEqual(observed.status, "unavailable")

    def test_historical_condition_and_own_failure_do_not_authorize_retry(self):
        authority = (frozenset({"https://example.org/source"}), 2)
        missing = {"status": "missing", "passages": []}
        failed = {"status": "inaccessible", "passages": [], "unusable_source_count": 1}
        condition = acquisition_condition(authority, lookup_facts(missing))
        self.assertEqual(condition, acquisition_condition(authority, lookup_facts(failed)))
        old = next(iter(legacy_acquisition_conditions(authority, lookup_facts(failed))))
        self.assertNotEqual(old, condition)
        self.assertEqual(
            acquisition_decision(
                acquisition_history(
                    [
                        {
                            "dependency_key": "key",
                            "acquisition_condition": old,
                            "status": "unavailable",
                        }
                    ]
                ),
                key="key",
                condition=condition,
                request_id="later",
                legacy_conditions=legacy_acquisition_conditions(authority, lookup_facts(failed)),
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
                    port=research_supplied_evidence.EvidenceIOPort(
                        read=research_sessions._read,
                        save=research_sessions._save,
                        current_authority=research_supplied_evidence._optional_authority,
                        resolve_requests=requests,
                    ),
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
                        port=research_supplied_evidence.EvidenceIOPort(
                            read=research_sessions._read,
                            save=research_sessions._save,
                            current_authority=research_supplied_evidence._optional_authority,
                            resolve_requests=requests,
                        ),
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
                        port=research_sessions._evidence_io_port(),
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
                    "port": research_sessions._evidence_io_port(),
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


class VerificationTrajectoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_durable_verification_recovery(self):
        for scenario in ("completed", "interrupted", "no_visible_result"):
            with self.subTest(scenario=scenario):
                await self._verification_recovery(scenario=scenario)

    async def _verification_recovery(self, *, scenario):
        interrupted = scenario == "interrupted"
        empty_result = scenario == "no_visible_result"
        with TemporaryDirectory() as directory:
            path = Path(directory) / "verification.sigma"
            view, strategy, credential, config = await setup(path)
            profile = profiles()["combined_deterministic_v2"]
            research_sessions.save_limits(
                str(path),
                {
                    **research_sessions.NEW_DEFAULT_LIMITS,
                    "research_rounds": 1,
                    "turns_per_round": 1,
                    "model_calls": 2,
                    "maximum_input_tokens_per_session": 600_000,
                    "maximum_estimated_cost_usd": 10.0,
                },
            )
            code = "x = 2 + 2" if empty_result else "print(2 + 2 == 5)"
            contexts = []
            checkpoints = []
            calls = []
            crashed = False
            original_save = research_sessions._save
            session_id = ""

            async def handler(request):
                payload = json.loads(request.content)
                role = payload["text"]["format"]["name"].removeprefix("research_")
                context = decode_context(payload["input"])
                contexts.append((role, context))
                if role == "investigator":
                    output = {**investigation(1), "python_code": code}
                    output["next_opportunities"] = []
                    output["context_requests"] = []
                else:
                    output = skeptic(1, "stop", "no_progress")
                    output["next_opportunities"] = []
                    output["context_requests"] = []
                    output["prior_opportunity_outcome"] = None
                return httpx.Response(200, json=provider_response(output))

            async def fixture(source):
                self.assertEqual(source, code)
                calls.append(source)
                if interrupted:
                    # The real service already persisted the reservation.
                    raise asyncio.CancelledError
                return python_sandbox.ExecutionResult(
                    "completed", 0, "" if empty_result else "False\n", "", 50, "sha256:" + "a" * 64
                )

            async def execute_then_capture(*args, **kwargs):
                try:
                    return await python_sandbox.execute_research_code(*args, **kwargs)
                finally:
                    checkpoints.append(research_sessions._read(str(path), session_id))

            def save_then_interrupt(project_path, record):
                nonlocal crashed
                original_save(project_path, record)
                if (
                    checkpoints
                    and not interrupted
                    and not crashed
                    and record["status"] == "running"
                    and len(contexts) == 1
                    and any(
                        isinstance(step.get("output"), dict)
                        and step["output"].get("python_execution")
                        for step in record.get("steps", [])
                    )
                ):
                    crashed = True
                    raise asyncio.CancelledError

            async def defer_worker(*_args):
                return None

            with (
                patch.dict(os.environ, profile.environment()),
                synthetic_transport(credential, config, handler),
                patch.object(
                    research_sessions,
                    "execution_capabilities",
                    return_value=execution_tool_fixture(True),
                ),
                patch.object(python_sandbox, "execute", side_effect=fixture),
                patch.object(
                    research_sessions, "execute_research_code", side_effect=execute_then_capture
                ),
            ):
                with patch.object(research_sessions, "_worker", new=defer_worker):
                    started = await research_sessions.start_session(
                        str(path),
                        strategy.id,
                        str(uuid4()),
                        view.project.id,
                        credential["identity"],
                    )
                session_id = started["id"]
                with patch.object(research_sessions, "_save", side_effect=save_then_interrupt):
                    worker = asyncio.create_task(research_sessions._worker(session_id, str(path)))
                    research_sessions._tasks[session_id] = worker
                    await wait_for(path, session_id)
                self.assertEqual(len(checkpoints), 1)
                self.assertEqual(len(contexts), 1)
                self.assertEqual(calls, [code])
                checkpoint = checkpoints[0]
                self.assertEqual(
                    checkpoint["verification_dependency_version"], VERIFICATION_VERSION
                )
                self.assertNotIn(
                    "python_execution", checkpoint["strategy_runs"][0]["pending_investigation"]
                )
                stored = python_sandbox.list_executions(path)
                self.assertEqual(len(stored), 1)
                self.assertEqual(stored[0]["status"], "interrupted" if interrupted else "completed")
                original_save(str(path), checkpoint)
                recovered = research_sessions._recover(
                    research_sessions._read(str(path), session_id)
                )
                self.assertEqual(recovered["status"], "paused")
                with patch.object(
                    research_sessions,
                    "execute_research_code",
                    side_effect=AssertionError("Saved execution must not be dispatched again"),
                ):
                    await research_sessions.control_session(str(path), session_id, "resume")
                    await wait_for(path, session_id)

            final = research_sessions._read(str(path), session_id)
            self.assertIn(final["status"], ("ended", "completed"), final["message"])
            self.assertEqual([role for role, _ in contexts], ["investigator", "skeptic"])
            self.assertEqual(calls, [code])
            self.assertNotIn("verification_dependency_outcomes", contexts[0][1])
            row = contexts[1][1]["verification_dependency_outcomes"][0]
            expected = {
                "completed": "verification_result",
                "interrupted": "uncertain_delivery",
                "no_visible_result": "budget_or_size",
            }[scenario]
            expected_blocked = expected != "verification_result"
            self.assertEqual(row["dependency_outcome"], expected)
            self.assertEqual(row["execution_id"], stored[0]["id"])
            self.assertEqual(row["source_sha256"], hashlib.sha256(code.encode()).hexdigest())
            self.assertEqual(blocked_outcome(row), expected_blocked)
            investigator, reviewer = final["steps"]
            self.assertEqual(row["origin_step_id"], investigator["id"])
            self.assertEqual(
                reviewer["provider_input_audit"]["verification_dependency_outcomes"], [row]
            )
            scope = Scope(session_id, strategy.id, 1)
            pair = PairObservation(
                scope,
                AcceptedRole(scope, "investigator", investigator["id"]),
                AcceptedRole(scope, "skeptic", reviewer["id"]),
            )
            known, blocked, fingerprints = (
                research_adaptive_iteration_records._retrieval_dependencies(
                    final,
                    pair,
                    verification_rows=research_sessions._accepted_pair_verification_outcomes(
                        final, pair
                    ),
                )
            )
            self.assertEqual(
                known[row["dependency_key"]].condition_fingerprint, row["condition_fingerprint"]
            )
            self.assertIn(row["condition_fingerprint"], fingerprints)
            self.assertEqual(
                any(dep.dependency_id == row["dependency_key"] for dep in blocked), expected_blocked
            )
            self.assertFalse(
                valid_verification_outcome(
                    verification_facts(final, strategy.id, investigator["id"]),
                    {**row, "strategy_id": "foreign"},
                )
            )
            # The decoder sees only immutable wire envelope fields; returned
            # observations never alias the authoritative accepted step.
            before = deepcopy(final)

            def decode_envelope(envelope):
                self.assertEqual(
                    set(envelope),
                    {"request_body_compressed", "request_body_sha256", "request_body_bytes"},
                )
                research_sessions._expand_role_input_audit(envelope)

            facts = verification_facts(final, strategy.id, investigator["id"])
            audit_facts = accepted_verification_audit(reviewer, strategy.id)
            observations = accepted_verification_outcomes(
                facts, audit_facts, decode_audit=decode_envelope
            )
            self.assertEqual([item.as_row() for item in observations], [row])

            # Replay the native accepted result through all exact wire forms.
            # Use real structural framing, not a mocked decoder. The repeated
            # inert fixture field guarantees a positive structural candidate
            # even if the native scientific context happens to be small.
            expanded = dict(reviewer["provider_input_audit"])
            research_sessions._expand_role_input_audit(expanded)
            payload = expanded["request_body"]
            canonical_context = decode_context(payload["input"])
            canonical_context["verification_fixture_padding"] = [
                "Repeated neutral fixture text. " * 32
            ] * 12
            research_sessions._refresh_context_manifest_bytes(canonical_context)
            canonical = json.dumps(canonical_context, ensure_ascii=False)
            compact = compact_json.encode(canonical)
            encoded = pipeline.HEADER + structural.encode(canonical, len)
            self.assertNotEqual(compact, canonical)
            self.assertLess(len(encoded.encode()), len(canonical.encode()))
            self.assertEqual(decode_context(encoded), canonical_context)
            for wire in (canonical, compact, encoded):
                with self.subTest(wire_size=len(wire.encode())):
                    changed = deepcopy(final)
                    step = changed["steps"][-1]
                    audit = step["provider_input_audit"]
                    body = {**payload, "input": wire}
                    raw = research_sessions._serialized_role_request(body)
                    audit.update(
                        request_body_compressed=base64.b64encode(zlib.compress(raw)).decode(),
                        request_body_sha256=hashlib.sha256(raw).hexdigest(),
                        request_body_bytes=len(raw),
                    )
                    actual = research_sessions._accepted_pair_verification_outcomes(changed, pair)
                    self.assertEqual([item.as_row() for item in actual], [row])
                    # A changed actual wire with its old digest is not delivery.
                    broken = research_sessions._serialized_role_request(
                        {**body, "input": wire + " "}
                    )
                    audit["request_body_compressed"] = base64.b64encode(
                        zlib.compress(broken)
                    ).decode()
                    self.assertEqual(
                        research_sessions._accepted_pair_verification_outcomes(changed, pair),
                        (),
                    )
                    # Even a rehashed malformed framed representation fails closed.
                    if wire == encoded:
                        broken = research_sessions._serialized_role_request(
                            {**body, "input": pipeline.HEADER + "{}"}
                        )
                        audit.update(
                            request_body_compressed=base64.b64encode(
                                zlib.compress(broken)
                            ).decode(),
                            request_body_sha256=hashlib.sha256(broken).hexdigest(),
                            request_body_bytes=len(broken),
                        )
                        self.assertEqual(
                            research_sessions._accepted_pair_verification_outcomes(changed, pair),
                            (),
                        )
            # Canonical manifest integrity is independent of the actual wire hash.
            changed = deepcopy(final)
            changed_context = deepcopy(canonical_context)
            changed_context["context_manifest"]["assembled_context_bytes"] += 1
            bad_manifest = compact_json.encode(json.dumps(changed_context, ensure_ascii=False))
            raw = research_sessions._serialized_role_request({**payload, "input": bad_manifest})
            changed["steps"][-1]["provider_input_audit"].update(
                request_body_compressed=base64.b64encode(zlib.compress(raw)).decode(),
                request_body_sha256=hashlib.sha256(raw).hexdigest(),
                request_body_bytes=len(raw),
            )
            self.assertEqual(
                research_sessions._accepted_pair_verification_outcomes(changed, pair),
                (),
            )
            with self.assertRaises(FrozenInstanceError):
                observations[0].dependency_outcome = "forged"  # type: ignore[misc]
            observations[0].as_row()["dependency_outcome"] = "forged"
            self.assertEqual(observations[0].dependency_outcome, row["dependency_outcome"])
            with self.assertRaises(FrozenInstanceError):
                facts.strategy_id = "foreign"  # type: ignore[misc]
            computation = facts.unique_step(investigator["id"])
            assert computation is not None
            computation.computation().clear()
            self.assertTrue(computation.computation())
            self.assertEqual(final, before)
            duplicated = deepcopy(final)
            duplicated["steps"].append(deepcopy(investigator))
            self.assertEqual(
                accepted_verification_outcomes(
                    verification_facts(duplicated, strategy.id, investigator["id"]),
                    audit_facts,
                    decode_audit=decode_envelope,
                ),
                (),
            )
            # Rehashed classifications and duplicates cannot influence the
            # policy, even if the mutable audit projection claims delivery.
            for variant in ("relabel", "duplicate", "relabel_wire", "duplicate_wire", "corrupt"):
                changed_record = deepcopy(final)
                changed_step = changed_record["steps"][-1]
                audit = changed_step["provider_input_audit"]
                changed_row = audit["verification_dependency_outcomes"][0]
                if variant in ("duplicate", "duplicate_wire"):
                    audit["verification_dependency_outcomes"].append(deepcopy(changed_row))
                elif variant == "corrupt":
                    audit["request_body_compressed"] = "invalid"
                else:
                    changed_row["dependency_outcome"] = (
                        "verification_result" if expected_blocked else "unavailable"
                    )
                    changed_row["qualification"] = (
                        "Executed bounded test result, including possible negative findings; "
                        "not a proof."
                        if expected_blocked
                        else "Environmental or delivery limitation, not a negative scientific test."
                    )
                    changed_row["condition_fingerprint"] = _verification_fingerprint(changed_row)
                if variant in ("relabel_wire", "duplicate_wire"):
                    decoded = dict(audit)
                    research_sessions._expand_role_input_audit(decoded)
                    payload = decoded["request_body"]
                    wire_context = decode_context(payload["input"])
                    wire_context["verification_dependency_outcomes"] = audit[
                        "verification_dependency_outcomes"
                    ]
                    research_sessions._refresh_context_manifest_bytes(wire_context)
                    payload["input"] = json.dumps(wire_context, ensure_ascii=False)
                    raw = research_sessions._serialized_role_request(payload)
                    audit.update(
                        request_body_compressed=base64.b64encode(zlib.compress(raw)).decode(),
                        request_body_sha256=hashlib.sha256(raw).hexdigest(),
                        request_body_bytes=len(raw),
                    )
                self.assertEqual(
                    accepted_verification_outcomes(
                        verification_facts(changed_record, strategy.id, investigator["id"]),
                        accepted_verification_audit(changed_step, strategy.id),
                        decode_audit=research_sessions._expand_role_input_audit,
                    ),
                    (),
                )
                known_changed, _, _ = research_adaptive_iteration_records._retrieval_dependencies(
                    changed_record,
                    pair,
                    verification_rows=research_sessions._accepted_pair_verification_outcomes(
                        changed_record, pair
                    ),
                )
                self.assertNotIn(row["dependency_key"], known_changed)
            # Proposed code without the saved execution and foreign scope never
            # produce an observation; a historical session keeps its old wire.
            for variant in ("proposal", "foreign", "historical"):
                changed = deepcopy(contexts[1][1])
                changed.pop("verification_dependency_outcomes")
                snapshot = deepcopy(final)
                if variant == "proposal":
                    changed["investigator_output"].pop("python_execution")
                elif variant == "foreign":
                    changed["strategy"]["id"] = str(uuid4())
                else:
                    snapshot.pop("verification_dependency_version")
                annotate_verification_outcomes(
                    verification_context_facts(snapshot, changed), changed
                )
                self.assertNotIn("verification_dependency_outcomes", changed)
            with self.assertRaises(ProjectError):
                verification_enabled({**final, "verification_dependency_version": "unknown"})
            with self.assertRaises(ProjectError):
                research_sessions._assert_session_build_immutable(
                    final,
                    {
                        key: value
                        for key, value in final.items()
                        if key != "verification_dependency_version"
                    },
                )
            bundle = json.loads(project_transfer.export_project(path))
            members = project_transfer.decode_bundle(bundle)
            exported = json.loads(members[f"research-sessions/{session_id}.json"])
            self.assertEqual(
                exported["steps"][-1]["provider_input_audit"]["verification_dependency_outcomes"],
                [row],
            )
            imported = Path(directory) / "verification-import.sigma"
            project_transfer.import_project(bundle, imported)
            restored = research_sessions._all(str(imported))[0]
            self.assertEqual(restored["verification_dependency_version"], VERIFICATION_VERSION)
            self.assertEqual(
                restored["steps"][-1]["provider_input_audit"]["verification_dependency_outcomes"],
                [row],
            )
            restored_execution = python_sandbox.get_execution(imported, row["execution_id"])
            self.assertEqual(restored_execution["source_sha256"], row["source_sha256"])
            self.assertEqual(restored_execution["session_id"], restored["id"])
            self.assertFalse(
                valid_verification_outcome(
                    verification_facts(restored, strategy.id, investigator["id"]),
                    row,
                )
            )


class EvidenceTrajectoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_three_lanes_failed_source_reopens_after_changed_authority(self):
        uninterrupted = await self._exercise_external_reopening(restart=False)
        resumed = await self._exercise_external_reopening(restart=True)
        self.assertEqual(uninterrupted, resumed)

    async def _exercise_external_reopening(self, *, restart):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "external-reopen.sigma"
            view, first, credential, config = await setup(path)
            second = create_strategy(
                path, "Productive", "Derive another finite boundary consequence."
            ).project.strategies[-1]
            third = create_strategy(
                path, "Reframe", "Construct an independent finite example."
            ).project.strategies[-1]
            lanes = {first.id: "blocked", second.id: "productive", third.id: "reframe"}
            research_sessions.save_limits(
                str(path),
                {
                    **research_sessions.NEW_DEFAULT_LIMITS,
                    "research_rounds": 1,
                    "turns_per_round": 3,
                    "model_calls": 6,
                    "maximum_input_tokens_per_session": 600_000,
                    "maximum_estimated_cost_usd": 10.0,
                },
            )
            profile = profiles()["combined_deterministic_v2"]
            url = "https://example.invalid/discriminator"
            alternative = "https://example.invalid/authorized-alternative"
            source_bytes = b"An exact finite discriminator: a conditional mathematical boundary."
            request_spec = {"kind": "external_evidence", "target": url}
            questions = {
                "blocked": "Evaluate the source's finite discriminator.",
                "productive": "Derive a fresh boundary consequence from the finite case.",
                "reframe": "Construct a distinct finite counterexample family.",
            }
            seen = {}
            acquisitions = []
            crash_images = []
            original_save = research_sessions._save
            session_id = ""
            authority = "SIGMA_OPTIONAL_EVIDENCE_AUTHORITY"

            def save_then_interrupt(project_path, record):
                original_save(project_path, record)
                if (
                    restart
                    and not crash_images
                    and record["status"] == "running"
                    and len(record["artifacts"]) == 5
                    and all(step.get("status") != "running" for step in record["steps"])
                    and record["strategy_runs"][0].get("adaptive_schedule", {}).get("state")
                    == "reopened"
                ):
                    crash_images.append(research_sessions._read(str(path), record["id"]))
                    raise asyncio.CancelledError

            def fetch(target):
                if target != url or len(acquisitions) >= 2:
                    raise ReplayMismatch("Unexpected or repeated external transport")
                acquisitions.append(target)
                if len(acquisitions) == 1:
                    raise ValueError("http_403")
                return source_bytes, "text/plain", target

            async def handler(request):
                payload = json.loads(request.content)
                role = payload["text"]["format"]["name"].removeprefix("research_")
                context = decode_context(payload["input"])
                lane = lanes[context["strategy"]["id"]]
                cycle = context["cycle"]
                key = (lane, role, cycle)
                if (
                    str(request.url) != "https://api.openai.com/v1/responses"
                    or role not in {"investigator", "skeptic"}
                    or cycle not in {1, 2}
                    or key in seen
                    or role == "skeptic"
                    and (lane, "investigator", cycle) not in seen
                ):
                    raise ReplayMismatch(f"Unexpected provider slot: {key}")
                seen[key] = (context, hashlib.sha256(request.content).hexdigest())
                output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                output["next_opportunities"] = []
                output["context_requests"] = []
                if role == "investigator":
                    if lane == "blocked" and cycle == 1:
                        output["context_requests"] = [request_spec]
                    elif lane == "productive" and cycle == 2:
                        saved = research_sessions._read(str(path), session_id)
                        branch = next(
                            row for row in saved["strategy_runs"] if row["strategy_id"] == first.id
                        )
                        parked = branch["adaptive_schedule"]["state"] == "parked"
                        if not parked or acquisitions != [url]:
                            raise ReplayMismatch("Blocked lane reopened before authorized evidence")
                        # Trusted test authority changes only after all initial pairs.
                        # A different runnable lane now legitimately requests the source.
                        os.environ[authority] = json.dumps(
                            {
                                "project_id": saved["project_id"],
                                "project_path": saved["project_path"],
                                "session_id": session_id,
                                "approved_urls": [url, alternative],
                                "attempt_limit": 2,
                                "allow_live": True,
                            }
                        )
                        output["context_requests"] = [request_spec]
                    if cycle == 2 and context["question"] != questions[lane]:
                        raise ReplayMismatch(f"Unexpected selected question for {lane}")
                    if lane == "blocked" and cycle == 2:
                        delivered = [
                            row
                            for row in context["context_retrieval_results"]
                            if row["target"] == url
                        ]
                        if not delivered or not all(
                            row["dependency_outcome"] == "delivered" and row.get("passage_ids")
                            for row in delivered
                        ):
                            raise ReplayMismatch(
                                "Reopened Investigator lacks actual source passage"
                            )
                else:
                    output["prior_opportunity_outcome"] = None
                    output["next_question"] = ""
                    if cycle == 1:
                        dependency = None
                        if lane == "blocked":
                            matches = [
                                row
                                for row in context["context_retrieval_results"]
                                if row["target"] == url
                            ]
                            if not matches or any(
                                row["dependency_outcome"] == "delivered" for row in matches
                            ):
                                raise ReplayMismatch("Failed initial acquisition was delivered")
                            dependency = matches[0]["request_id"]
                            output["context_requests"] = [request_spec]
                        mode = {"blocked": "acquire", "productive": "deepen", "reframe": "reframe"}
                        output["next_opportunities"] = [
                            {
                                "mode": mode[lane],
                                "question": questions[lane],
                                "reason": "Distinct bounded scientific direction.",
                                "expected_progress": "A concrete finite test.",
                                "dependency_request_id": dependency,
                            }
                        ]
                return httpx.Response(200, json=provider_response(output))

            async def defer_worker(*_args):
                return None

            with (
                patch.dict(os.environ, {**profile.environment(), authority: ""}),
                synthetic_transport(credential, config, handler),
                research_supplied_evidence.optional_acquisition_test_transport(fetch),
                patch.object(
                    research_supplied_evidence,
                    "_fetch_url_once",
                    side_effect=ReplayMismatch("Unexpected live acquisition"),
                ) as live,
                patch.object(research_sessions, "_save", side_effect=save_then_interrupt),
            ):
                with patch.object(research_sessions, "_worker", new=defer_worker):
                    started = await research_sessions.start_session(
                        str(path),
                        first.id,
                        str(uuid4()),
                        view.project.id,
                        credential["identity"],
                        strategy_ids=list(lanes),
                    )
                session_id = started["id"]
                os.environ[authority] = json.dumps(
                    {
                        "project_id": view.project.id,
                        "project_path": str(path.resolve()),
                        "session_id": session_id,
                        "approved_urls": [url],
                        "attempt_limit": 2,
                        "allow_live": True,
                    }
                )
                worker = asyncio.create_task(research_sessions._worker(session_id, str(path)))
                research_sessions._tasks[session_id] = worker
                await wait_for(path, session_id)
                if restart:
                    self.assertEqual(len(crash_images), 1)
                    crash = crash_images[0]
                    self.assertEqual(len(seen), 10)
                    self.assertEqual(acquisitions, [url, url])
                    self.assertEqual(len(crash["optional_external_evidence"]), 2)
                    original_save(str(path), crash)
                    recovered = research_sessions._recover(
                        research_sessions._read(str(path), session_id)
                    )
                    self.assertEqual(recovered["status"], "paused")
                    self.assertEqual(recovered["hard_budget_ledger"], crash["hard_budget_ledger"])
                    os.environ.update(profiles()["paired_control"].environment())
                    await research_sessions.control_session(str(path), session_id, "resume")
                    await wait_for(path, session_id)
                final = research_sessions._read(str(path), session_id)
                live.assert_not_called()

            profile.verify_saved(final)
            self.assertEqual(final["status"], "ended", final["message"])
            self.assertEqual(acquisitions, [url, url])
            self.assertEqual(len(seen), 12)
            self.assertEqual(len(final["artifacts"]), 6)
            self.assertEqual(len({row["id"] for row in final["artifacts"]}), 6)
            self.assertEqual(final["strategy_ids"], list(lanes))
            self.assertEqual(final["cycle_limit"], 3)
            self.assertEqual(final["call_limit"], 18)
            self.assertEqual(final["supervisor_ceiling_calls"], 0)
            self.assertEqual(final["calls_used"], 12)
            self.assertFalse(final["supervisor_reviews"])
            self.assertEqual(len(final["optional_external_evidence"]), 2)
            evidence = final["optional_external_evidence"][-1]
            self.assertEqual(evidence["content_sha256"], hashlib.sha256(source_bytes).hexdigest())
            raw = project_evidence._read(
                str(path),
                f"artifacts/source_material/snapshots/{session_id}/optional/acquisition.json",
            )
            assert raw is not None
            ledger = json.loads(raw)
            self.assertEqual(ledger["attempt_limit"], 2)
            self.assertEqual(len(ledger["attempts"]), 2)
            self.assertEqual(ledger["attempts"][0]["status"], "finished")
            self.assertEqual(ledger["attempts"][0]["source"]["status"], "unavailable")
            self.assertEqual(ledger["attempts"][1]["source"]["status"], "retrieved")
            self.assertNotEqual(
                ledger["attempts"][0]["retry_condition"], ledger["attempts"][1]["retry_condition"]
            )
            self.assertEqual(
                project_evidence._read(str(path), evidence["snapshot_path"]), source_bytes
            )
            report = diagnostics(final)
            self.assertEqual(report["completed_pairs"], 6)
            self.assertEqual(report["pair_ceiling"], 9)
            self.assertEqual(report["hard_budget"]["settled_calls"], 12)
            self.assertEqual(report["hard_budget"]["unknown_calls"], 0)
            self.assertFalse(report["redistribution"])
            batch_report = research_batch._report(
                research_batch._snapshot(
                    {
                        "name": "Three-lane research",
                        "project_path": str(path),
                        "project_id": final["project_id"],
                        "session_id": session_id,
                        "additional_calls": 0,
                    }
                )
            )
            self.assertEqual(batch_report["accepted_turns"], 12)
            self.assertEqual(batch_report["target_turns"], 18)
            self.assertEqual(batch_report["percent_complete"], 66)
            initial_context = seen[("blocked", "skeptic", 1)][0]
            reopened_context = seen[("blocked", "investigator", 2)][0]
            initial = next(
                row for row in initial_context["context_retrieval_results"] if row["target"] == url
            )
            delivered = next(
                row for row in reopened_context["context_retrieval_results"] if row["target"] == url
            )
            self.assertEqual(initial["dependency_key"], delivered["dependency_key"])
            self.assertNotEqual(
                initial["condition_fingerprint"], delivered["condition_fingerprint"]
            )
            self.assertNotEqual(initial["dependency_outcome"], "delivered")
            self.assertTrue(delivered["passage_ids"])
            for (lane, _, _), (context, _) in seen.items():
                if lane == "reframe":
                    self.assertFalse(context.get("retrieved_source_passages"))
            members = project_transfer.decode_bundle(
                json.loads(project_transfer.export_project(path))
            )
            exported = json.loads(members[f"research-sessions/{session_id}.json"])
            self.assertEqual(
                exported["optional_external_evidence_requests"],
                final["optional_external_evidence_requests"],
            )
            self.assertEqual(members[evidence["snapshot_path"]], source_bytes)
            imported = Path(directory) / "imported.sigma"
            project_transfer.import_project(
                json.loads(project_transfer.export_project(path)), imported
            )
            restored = research_sessions._all(str(imported))[0]
            self.assertEqual(restored["source_session_id"], session_id)
            self.assertNotEqual(restored["id"], session_id)
            self.assertNotEqual(restored["project_id"], final["project_id"])
            self.assertEqual(
                restored["optional_external_evidence_requests"],
                final["optional_external_evidence_requests"],
            )
            copied = restored["optional_external_evidence"][-1]
            self.assertEqual(copied["id"], evidence["id"])
            self.assertEqual(copied["content_sha256"], evidence["content_sha256"])
            self.assertEqual(copied["excerpt_sha256"], evidence["excerpt_sha256"])
            self.assertEqual(
                copied["snapshot_path"],
                evidence["snapshot_path"].replace(session_id, restored["id"]),
            )
            self.assertEqual(
                project_evidence._read(str(imported), copied["snapshot_path"]), source_bytes
            )
            recovered_passages = research_source_quality.lookup_saved_passages(
                restored, query=url, limit=2, byte_limit=8000
            )
            self.assertEqual(recovered_passages["status"], "available")
            self.assertEqual(
                {row["id"] for row in recovered_passages["passages"]},
                set(delivered["passage_ids"]),
            )
            new_key = dependency_key(
                restored["project_id"], restored["id"], first.id, "external_evidence", url
            )
            self.assertNotEqual(new_key, delivered["dependency_key"])
            first_pair = next(row for row in final["artifacts"] if row["strategy_id"] == first.id)
            self.assertEqual(first_pair["adaptive_schedule"]["state"], "parked")
            self.assertTrue(any(event["kind"] == "iteration.reopened" for event in final["events"]))
            if restart:
                self.assertEqual(final["artifacts"][:5], crash_images[0]["artifacts"])
                self.assertEqual(
                    final["hard_budget_ledger"]["calls"][:10],
                    crash_images[0]["hard_budget_ledger"]["calls"],
                )
            for step in final["steps"]:
                key = (lanes[step["strategy_id"]], step["role"], step["cycle"])
                self.assertEqual(step["status"], "completed")
                self.assertEqual(step["provider_input_audit"]["request_body_sha256"], seen[key][1])
            # F09: compare measured diagnostics with independent actual HTTP inputs,
            # not with the derived audit rows used by the diagnostic itself.
            expected = Counter(
                row["dependency_outcome"]
                for context, _ in seen.values()
                for row in context.get("context_retrieval_results", [])
                if isinstance(row.get("dependency_outcome"), str)
            )
            self.assertGreater(expected["delivered"], 0)
            self.assertGreater(expected[initial["dependency_outcome"]], 0)
            self.assertTrue(blocked_outcome(initial))
            self.assertEqual(delivered["dependency_outcome"], "delivered")
            classifications = {
                "delivered",
                "budget_or_size",
                "inaccessible",
                "uncertain_delivery",
                "transient_failure",
                "absent_or_inaccessible",
                "absent",
                "unavailable",
            }
            self.assertIn(initial["dependency_outcome"], classifications - {"delivered"})

            def classified_inventory(context):
                rows = context.get("context_retrieval_results")
                return isinstance(rows, list) and all(
                    isinstance(row, dict)
                    and isinstance(row.get("dependency_outcome"), str)
                    and row["dependency_outcome"] in classifications
                    for row in rows
                )

            expected_coverage = sum(classified_inventory(context) for context, _ in seen.values())
            output_limit = final["hard_budget_ledger"]["output_tokens_per_call"]
            measured = _wire_diagnostics(final, output_limit)
            self.assertEqual(measured["retrieval_outcome_occurrences"], dict(expected))
            self.assertEqual(measured["role_context_attempts_observed"], len(seen))
            self.assertEqual(measured["role_context_attempts_parsed"], len(seen))
            self.assertEqual(measured["retrieval_context_attempts_observed"], expected_coverage)
            self.assertIs(
                measured["retrieval_outcome_occurrences_complete"],
                expected_coverage == len(seen),
            )

            # Independently aggregate the actual attention manifests and wire
            # obligations from captured HTTP, not the saved diagnostic adapter.
            def attention_from_http(exclude=None):
                projected = Counter()
                observed = 0
                for key, (context, _) in seen.items():
                    if key == exclude:
                        continue
                    manifest = context.get("context_manifest", {})
                    attention = manifest.get("obligation_attention")
                    if not isinstance(attention, dict):
                        continue
                    self.assertEqual(attention["version"], "attention-v2")
                    observed += 1
                    for field in (
                        "available_ledger_count",
                        "open_count",
                        "active_count_before_wire_budget",
                        "deferred_count",
                        "deprioritized_count",
                        "prerequisite_deferred_count",
                        "protected_overflow",
                    ):
                        projected[field] += attention[field]
                    projected["alias_count"] += attention.get("alias_count", 0)
                    projected["wire_obligation_count"] += len(context["obligation_ledger"])
                return dict(projected), observed

            projected, projections = attention_from_http()
            self.assertGreater(projections, 0)
            self.assertEqual(measured["attention_projection_attempts_observed"], projections)
            self.assertEqual(measured["attention_projection_counts_known"], projected)
            self.assertEqual(
                measured["attention_projection_counts"],
                projected if projections == len(seen) else None,
            )
            # Actual positive and failed retrievals are counted as distinct wire
            # outcomes; no source URL, source text or dependency identity is exposed.
            retrieval_json = json.dumps(measured["retrieval_outcome_occurrences"])
            self.assertNotIn(url, retrieval_json)
            self.assertNotIn(source_bytes.decode(), retrieval_json)
            self.assertNotIn(delivered["dependency_key"], retrieval_json)
            # Missing audit is unknown, not evidence that the request did not occur.
            missing = deepcopy(final)
            lost = next(
                step
                for step in missing["steps"]
                if step["strategy_id"] == first.id
                and step["role"] == "investigator"
                and step["cycle"] == 2
            )
            lost.pop("provider_input_audit")
            incomplete = _wire_diagnostics(missing, output_limit)
            remaining = expected.copy()
            remaining.subtract(
                row["dependency_outcome"]
                for row in reopened_context.get("context_retrieval_results", [])
                if isinstance(row.get("dependency_outcome"), str)
            )
            self.assertEqual(
                incomplete["retrieval_outcome_occurrences"],
                {key: count for key, count in remaining.items() if count},
            )
            self.assertEqual(incomplete["role_context_attempts_observed"], len(seen) - 1)
            self.assertEqual(incomplete["role_context_attempts_parsed"], len(seen) - 1)
            self.assertEqual(
                incomplete["retrieval_context_attempts_observed"],
                expected_coverage - int(classified_inventory(reopened_context)),
            )
            self.assertFalse(incomplete["retrieval_outcome_occurrences_complete"])
            partial_projection, partial_count = attention_from_http(
                exclude=("blocked", "investigator", 2)
            )
            self.assertEqual(incomplete["attention_projection_attempts_observed"], partial_count)
            self.assertEqual(
                incomplete["attention_projection_counts_known"],
                partial_projection if partial_count else None,
            )
            self.assertIsNone(incomplete["attention_projection_counts"])
            self.assertIsNone(incomplete["role_context_bytes"])
            self.assertFalse(incomplete["all_dispatch_caps_observed"])
            # Compare logical trajectories across independent sessions; exact IDs
            # and hashes are checked against the actual saved prefix within each.
            return (
                sorted(
                    (lane, role, cycle, value[0]["question"])
                    for (lane, role, cycle), value in seen.items()
                ),
                sorted(
                    (
                        lanes[row["strategy_id"]],
                        row["strategy_cycle"],
                        row["adaptive_schedule"]["state"],
                    )
                    for row in final["artifacts"]
                ),
                report["hard_budget"]["calls_including_unknown"],
                report["hard_budget"]["input_tokens_used_or_reserved"],
                report["hard_budget"]["output_tokens_used_or_reserved"],
                report["hard_budget"]["cost_usd_used_or_reserved"],
            )


if __name__ == "__main__":
    unittest.main()
