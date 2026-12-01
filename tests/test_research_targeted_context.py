"""Question-specific context and peer isolation tests."""

import asyncio
import base64
import hashlib
import json
import os
import unittest
import zlib
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from provider_replay import synthetic_transport
from research_sessions_part1 import (
    execution_tool_fixture,
    investigation,
    provider_response,
    setup,
    skeptic,
    wait_for,
)

from sigma import (
    chatgpt_auth,
    global_research_settings,
    project_types,
    research_metrics,
    rq_benchmarks,
    session_log,
)
from sigma import research_sessions as sessions
from sigma import rq_bounded_admission as admission
from sigma.projects import ProjectError, create_strategy
from sigma.research_context_access import _HISTORY_FIELDS
from sigma.research_targeted_context import select_prior_findings, targeted_peer_candidates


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
        self.assertEqual(
            [row["id"] for row in eligible], ["relevant", "unrelated", "contradiction"]
        )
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

    def test_prior_scope_material_history_and_explicit_approval(self):
        rows = [
            artifact("latest", "a", "unrelated latest", 4),
            artifact("relevant", "a", "spectral determinant", 3),
            artifact("required", "a", "necessary premise", 2),
            artifact("unrelated", "a", "coloring", 1),
            artifact("foreign", "b", "spectral determinant", 5),
            artifact("approved", "b", "independent derivation", 6),
        ]
        selected, omitted, excluded = select_prior_findings(
            rows,
            receiving_strategy="a",
            question="spectral determinant",
            required_ids={"required", "foreign"},
            approved_ids={"approved"},
        )
        self.assertEqual(
            [row["id"] for row in selected], ["latest", "relevant", "required", "approved"]
        )
        self.assertEqual(omitted, ["unrelated"])
        self.assertEqual(excluded, 1)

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


class TargetedWireTests(unittest.IsolatedAsyncioTestCase):
    async def test_three_strategies_send_relevant_peer_not_unrelated_latest(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "targeted.sigma"
            view, first, credential, config = await setup(path)
            second = create_strategy(
                path, "Spectral route", "Examine spectral determinant."
            ).project.strategies[-1]
            third = create_strategy(
                path, "Coloring route", "Examine combinatorial coloring."
            ).project.strategies[-1]
            strategies = [first, second, third]
            sessions.save_limits(
                str(path),
                {
                    **sessions.NEW_DEFAULT_LIMITS,
                    "research_rounds": 1,
                    "turns_per_round": 2,
                    "model_calls": 4,
                    "maximum_input_tokens_per_session": 600_000,
                    "maximum_estimated_cost_usd": 10.0,
                },
            )
            topic = {
                first.id: "spectral determinant",
                second.id: "spectral determinant",
                third.id: "combinatorial coloring",
            }
            requests = {}

            async def handler(request):
                payload = json.loads(request.content)
                context = json.loads(payload["input"])
                role = payload["text"]["format"]["name"].removeprefix("research_")
                cycle = context["cycle"]
                strategy = context["strategy"]["id"]
                requests[(strategy, role, cycle)] = (context, request.content)
                if role == "investigator":
                    output = investigation(cycle)
                    output["claim"] = f"Candidate {topic[strategy]} relation"
                    output["method"] = f"Analyze {topic[strategy]} under the saved assumptions"
                else:
                    output = skeptic(cycle)
                    output["next_question"] = f"Test {topic[strategy]} with a fresh boundary case"
                return httpx.Response(200, json=provider_response(output))

            with (
                patch.dict(
                    os.environ,
                    {
                        "SIGMA_RESEARCH_CONTEXT_POLICY": "targeted-v1",
                        "SIGMA_RESEARCH_ITERATION_POLICY": "legacy-v1",
                        "SIGMA_OBLIGATION_ATTENTION": "legacy-v1",
                    },
                ),
                synthetic_transport(credential, config, handler),
            ):
                started = await sessions.start_session(
                    str(path),
                    first.id,
                    str(uuid4()),
                    view.project.id,
                    credential["identity"],
                    strategy_ids=[item.id for item in strategies],
                )
                await wait_for(path, started["id"])
                saved = sessions._read(str(path), started["id"])
            self.assertEqual(saved["targeted_context_version"], "targeted-v1")
            self.assertEqual(saved["supervisor_ceiling_calls"], 0)
            self.assertEqual(saved["status"], "ended", saved.get("message"))
            self.assertEqual(len(saved["artifacts"]), 6)
            self.assertEqual(len(requests), 12)
            context, encoded = requests[(first.id, "investigator", 2)]
            peers = context["other_strategy_evidence"]
            self.assertEqual({row["strategy_id"] for row in peers}, {second.id})
            self.assertTrue(
                all(
                    row["approval_status"] == "peer_work_not_researcher_approved_transfer"
                    for row in peers
                )
            )
            self.assertEqual(context["problem"], "A bounded mathematical question")
            self.assertIn("spectral determinant", context["question"])
            self.assertIn("current_peer_access", context)
            self.assertLessEqual(len(encoded), sessions._agent_wire_guard_bytes(saved))
            step = next(
                row
                for row in saved["steps"]
                if row["strategy_id"] == first.id
                and row["role"] == "investigator"
                and row["cycle"] == 2
            )
            self.assertEqual(step["provider_input_audit"]["request_body_bytes"], len(encoded))
            # Reconcile the full actual dispatch inventory, not the initial ranked list.
            for accepted in saved["steps"]:
                key = (accepted["strategy_id"], accepted["role"], accepted["cycle"])
                actual, body = requests[key]
                audit = accepted["provider_input_audit"]
                self.assertEqual(audit["request_body_bytes"], len(body))
                self.assertEqual(audit["request_body_sha256"], hashlib.sha256(body).hexdigest())
                self.assertEqual(accepted["token_usage"]["input_tokens"], 120)
                self.assertEqual(accepted["token_usage"]["output_tokens"], 80)
                self.assertEqual(
                    audit["final_context_access"],
                    actual["context_manifest"]["final_evidence_selection"],
                )
                self.assertLessEqual(len(body), sessions._agent_wire_guard_bytes(saved))
                inventory = audit["final_dispatch_inventory"].get("other_strategy_evidence", {})
                entries = inventory.get("entries", {})
                for identifier, source in actual["evidence_catalog"]["peer"].items():
                    self.assertEqual(
                        entries[identifier]["status"],
                        "conflicted" if source["conflicted"] else source["availability"],
                    )
                    self.assertNotEqual(entries[identifier]["status"], "omitted")
                if accepted["role"] == "skeptic":
                    self.assertEqual(
                        actual["current_peer_access"]["status"], "complete_saved_output_supplied"
                    )
                    self.assertEqual(
                        actual["investigator_output"]["assumptions"],
                        [f"Assumption {accepted['cycle']}"],
                    )

    async def test_peer_transfer_metric_counts_accepted_wire_reviews_only(self):
        """Exercise positive and negative transfers through the real paired worker."""
        with TemporaryDirectory() as directory:
            path = Path(directory) / "transfer-counts.sigma"
            view, source, credential, config = await setup(path)
            narrow = create_strategy(
                path, "Narrow route", "Check the same finite boundary under a restricted premise."
            ).project.strategies[-1]
            reject = create_strategy(
                path, "Distinct route", "Check whether the finite boundary has a domain mismatch."
            ).project.strategies[-1]
            dispositions = {narrow.id: "narrow", reject.id: "reject"}
            sessions.save_limits(
                str(path),
                {
                    **sessions.NEW_DEFAULT_LIMITS,
                    "research_rounds": 1,
                    "turns_per_round": 3,
                    "model_calls": 6,
                    "maximum_input_tokens_per_session": 600_000,
                    "maximum_estimated_cost_usd": 10.0,
                },
            )
            observed = {}

            async def handler(request):
                payload = json.loads(request.content)
                role = payload["text"]["format"]["name"].removeprefix("research_")
                context = json.loads(payload["input"])
                cycle, strategy = context["cycle"], context["strategy"]["id"]
                key = (strategy, role, cycle)
                self.assertNotIn(key, observed)
                observed[key] = context
                if role == "investigator":
                    output = investigation(cycle)
                    output["claim"] = f"Finite boundary recurrence candidate for {strategy}."
                    output["method"] = (
                        "Check the finite boundary recurrence under stated assumptions."
                    )
                else:
                    output = skeptic(cycle)
                    output["next_question"] = "Test the finite boundary recurrence assumptions."
                    if strategy == source.id and cycle == 2:
                        peers = {
                            row["strategy_id"]: row for row in context["other_strategy_evidence"]
                        }
                        self.assertTrue(set(dispositions) <= set(peers))
                        output["cross_strategy_relations"] = [
                            {
                                "strategy_id": target,
                                "artifact_id": peers[target]["artifact_id"],
                                "relation": "complements",
                                "rationale": "Compare the stated finite boundary assumptions.",
                            }
                            for target in dispositions
                        ]
                    if context.get("peer_handoffs"):
                        self.assertIn(strategy, dispositions)
                        self.assertEqual(cycle, 3)
                        output["peer_handoff_reviews"] = [
                            {
                                "handoff_id": handoff["handoff_id"],
                                "disposition": dispositions[strategy],
                                "assumption_comparison": "The source has only a restricted premise.",
                                "rationale": "The shared boundary requires local assumption testing.",
                            }
                            for handoff in context["peer_handoffs"]
                        ]
                return httpx.Response(200, json=provider_response(output))

            with (
                patch.dict(
                    os.environ,
                    {
                        "SIGMA_RESEARCH_CONTEXT_POLICY": "targeted-v1",
                        "SIGMA_RESEARCH_ITERATION_POLICY": "legacy-v1",
                        "SIGMA_OBLIGATION_ATTENTION": "legacy-v1",
                    },
                ),
                synthetic_transport(credential, config, handler),
            ):
                started = await sessions.start_session(
                    str(path),
                    source.id,
                    str(uuid4()),
                    view.project.id,
                    credential["identity"],
                    strategy_ids=[source.id, narrow.id, reject.id],
                )
                await wait_for(path, started["id"])
                saved = sessions._read(str(path), started["id"])
            self.assertEqual(saved["status"], "ended", saved.get("message"))
            self.assertEqual(len(observed), 18)
            self.assertEqual(len(saved["artifacts"]), 9)
            for target in dispositions:
                for role in ("investigator", "skeptic"):
                    self.assertEqual(len(observed[(target, role, 3)]["peer_handoffs"]), 1)

            def measure(record):
                return research_metrics.from_saved_record(
                    record,
                    expand_audit=sessions._expand_role_input_audit,
                    estimate_cost=sessions._estimate_cost,
                )["peer_transfer_counts"]

            before = deepcopy(saved)
            counted = measure(saved)
            self.assertEqual(counted["model_reported_useful_known_subtotal"], 1, counted)
            self.assertEqual(counted["rejected_known_subtotal"], 1)
            self.assertEqual(counted["unresolved_known_subtotal"], 0)
            self.assertEqual(counted["model_reported_useful_total"], 1)
            self.assertEqual(saved, before)
            # Corrupted wire cannot turn an existing accepted review into
            # known delivery; a missing receipt is unknown, not a zero total.
            corrupted = deepcopy(saved)
            narrow_step = next(
                row
                for row in corrupted["steps"]
                if row["strategy_id"] == narrow.id
                and row["role"] == "skeptic"
                and row["cycle"] == 3
            )
            narrow_step["provider_input_audit"]["request_body_compressed"] = "invalid"
            unavailable = measure(corrupted)
            self.assertEqual(unavailable["model_reported_useful_known_subtotal"], 0)
            self.assertEqual(unavailable["rejected_known_subtotal"], 1)
            self.assertIsNone(unavailable["model_reported_useful_total"])
            # A saved review does not authorize an unrelated artifact identity.
            foreign = deepcopy(saved)
            review_pair = next(
                row
                for row in foreign["artifacts"]
                if row["strategy_id"] == narrow.id and row["strategy_cycle"] == 3
            )
            review_pair["peer_handoffs_prompted"][0]["source_artifact_id"] = str(uuid4())
            inaccessible = measure(foreign)
            self.assertEqual(inaccessible["model_reported_useful_known_subtotal"], 0)
            self.assertIsNone(inaccessible["model_reported_useful_total"])
            for variant in ("missing", "empty", "retracted", "duplicate_source"):
                changed = deepcopy(saved)
                step = next(
                    row
                    for row in changed["steps"]
                    if row["strategy_id"] == narrow.id
                    and row["role"] == "skeptic"
                    and row["cycle"] == 3
                )
                pair = next(
                    row
                    for row in changed["artifacts"]
                    if row["strategy_id"] == narrow.id and row["strategy_cycle"] == 3
                )
                if variant == "missing":
                    changed["steps"].remove(step)
                    changed["calls_used"] -= 1
                elif variant == "empty":
                    step["output"]["peer_handoff_reviews"] = []
                    audit = step["provider_input_audit"]
                    sessions._expand_role_input_audit(audit)
                    payload = audit.pop("request_body")
                    context = json.loads(payload["input"])
                    context["peer_handoffs"] = []
                    payload["input"] = json.dumps(context, ensure_ascii=False)
                    raw = sessions._serialized_role_request(payload)
                    audit.update(
                        request_body_compressed=base64.b64encode(zlib.compress(raw)).decode(),
                        request_body_sha256=hashlib.sha256(raw).hexdigest(),
                        request_body_bytes=len(raw),
                    )
                elif variant == "retracted":
                    pair["peer_handoffs_prompted"][0]["retracted"] = True
                else:
                    source_id = pair["peer_handoffs_prompted"][0]["source_artifact_id"]
                    original = next(row for row in changed["artifacts"] if row["id"] == source_id)
                    changed["artifacts"].append(deepcopy(original))
                measured = measure(changed)
                self.assertEqual(
                    measured["model_reported_useful_known_subtotal"], 0, (variant, measured)
                )
                self.assertIsNone(measured["model_reported_useful_total"], variant)
                if variant in ("missing", "empty"):
                    self.assertGreater(measured["unreconciled_peer_pair_count"], 0, variant)

    async def test_requested_oversized_saved_history_delivered_as_incomplete_extract(self):
        """Exercise an actual role request against a saved >48KB historical artifact."""
        with TemporaryDirectory() as directory:
            path = Path(directory) / "historical.sigma"
            view, strategy, credential, config = await setup(path)
            sid, aid, foreign_id = (str(uuid4()) for _ in range(3))
            foreign = create_strategy(
                path, "Unrelated route", "Check an independent finite example."
            ).project.strategies[-1]
            original = {
                "id": aid,
                "session_id": sid,
                "project_id": view.project.id,
                "strategy_id": strategy.id,
                "sequence": 1,
                "created_at": "2026-01-01T00:00:00+00:00",
                "claim_or_question": "Historical finite positive-product boundary",
                "method": "Check exact finite integer products.",
                "assumptions": ["n is a positive integer"],
                "evidence_status": "unverified",
                "objections": ["Finite checks do not establish a universal theorem."],
                "reasoning_steps": [
                    {
                        "title": f"Finite block {block}",
                        "argument": " ".join(
                            f"For n={n}, n(n+1)={n * (n + 1)} is even and positive."
                            for n in range(block * 160 + 1, (block + 1) * 160 + 1)
                        ),
                    }
                    for block in range(8)
                ],
            }
            history = {
                "id": sid,
                "project_id": view.project.id,
                "project_path": str(path.resolve()),
                "session_number": 1,
                "status": "ended",
                "strategy_id": strategy.id,
                "strategy_title": strategy.title,
                "created_at": "2026-01-01T00:00:00+00:00",
                "updated_at": "2026-01-02T00:00:00+00:00",
                "model": config["model"],
                "reasoning_effort": config["reasoning_effort"],
                "mode": "api_key",
                "steps": [],
                "artifacts": [
                    original,
                    {
                        **original,
                        "id": foreign_id,
                        "strategy_id": foreign.id,
                        "sequence": 2,
                    },
                ],
                "outcome": {},
            }
            member = path / "research-sessions" / f"{sid}.json"
            member.parent.mkdir(parents=True, exist_ok=True)
            member.write_text(json.dumps(history))
            before = member.read_bytes()
            projected = {key: original[key] for key in _HISTORY_FIELDS if key in original}
            projected["retrieval_requested"] = True
            encoded_original = json.dumps(projected, ensure_ascii=False, sort_keys=True).encode(
                "utf-8"
            )
            self.assertGreater(len(encoded_original), 48_000)
            digest = hashlib.sha256(encoded_original).hexdigest()
            sessions.save_limits(
                str(path),
                {
                    **sessions.NEW_DEFAULT_LIMITS,
                    "research_rounds": 1,
                    "turns_per_round": 1,
                    "model_calls": 2,
                    "maximum_input_tokens_per_session": 600_000,
                    "maximum_estimated_cost_usd": 10.0,
                },
            )
            requests = {}

            async def handler(request):
                payload = json.loads(request.content)
                context = json.loads(payload["input"])
                role = payload["text"]["format"]["name"].removeprefix("research_")
                requests[role] = (context, request.content)
                if role == "investigator":
                    output = investigation(1)
                    output["context_requests"] = [
                        {"kind": "historical_artifact", "target": aid},
                        {"kind": "historical_artifact", "target": foreign_id},
                    ]
                else:
                    output = skeptic(1)
                return httpx.Response(200, json=provider_response(output))

            with (
                patch.dict(
                    os.environ,
                    {
                        "SIGMA_RESEARCH_CONTEXT_POLICY": "targeted-v1",
                        "SIGMA_RESEARCH_ITERATION_POLICY": "legacy-v1",
                        "SIGMA_OBLIGATION_ATTENTION": "attention-v2",
                        "SIGMA_OBLIGATION_MODEL_CURATION": "false",
                    },
                ),
                synthetic_transport(credential, config, handler),
            ):
                started = await sessions.start_session(
                    str(path),
                    strategy.id,
                    str(uuid4()),
                    view.project.id,
                    credential["identity"],
                )
                await wait_for(path, started["id"])
                saved = sessions._read(str(path), started["id"])
            self.assertEqual(saved["status"], "ended", saved.get("message"))
            self.assertEqual(set(requests), {"investigator", "skeptic"})
            context, wire = requests["skeptic"]
            outcomes = {row["target"]: row for row in context["context_retrieval_results"]}
            self.assertEqual(outcomes[aid]["status"], "selected_for_dispatch")
            self.assertEqual(outcomes[aid]["representation"], "bounded_saved_extract")
            self.assertEqual(outcomes[aid]["source_digest"], digest)
            self.assertEqual(outcomes[foreign_id]["status"], "not_found_or_inaccessible")
            row = next(item for item in context["prior_session_findings"] if item["id"] == aid)
            self.assertEqual(row["retrieval_source_digest"], digest)
            self.assertIs(row["extract_complete"], False)
            self.assertEqual(
                row["evidence_availability"], "incomplete_extract_original_not_supplied"
            )
            self.assertEqual(row["assumptions"], original["assumptions"])
            self.assertEqual(row["objections"], original["objections"])
            self.assertNotIn(foreign_id, context["evidence_catalog"]["prior"])
            self.assertEqual(context["evidence_catalog"]["prior"][aid]["availability"], "extract")
            self.assertLessEqual(len(wire), sessions._agent_wire_guard_bytes(saved))
            step = next(item for item in saved["steps"] if item["role"] == "skeptic")
            audit = step["provider_input_audit"]
            self.assertEqual(audit["request_body_bytes"], len(wire))
            self.assertEqual(audit["request_body_sha256"], hashlib.sha256(wire).hexdigest())
            self.assertEqual(audit["context_retrieval_outcomes"][0]["source_digest"], digest)
            self.assertEqual(member.read_bytes(), before)


class BoundedArmExternalGuardTests(unittest.IsolatedAsyncioTestCase):
    """Real registry positives and corrupt read-only negatives at worker boundaries."""

    @contextmanager
    def _isolated(self, root):
        with (
            patch.dict(
                os.environ,
                {
                    "SIGMA_PROJECTS_ROOT": str(root),
                    "SIGMA_RQ_BOUNDED_ARMS_ENABLED": "1",
                    "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
                    "OPENAI_API_KEY": "fixture-token",
                },
            ),
            patch.object(
                chatgpt_auth, "preferences", new=AsyncMock(return_value={"mode": "api_key"})
            ),
            patch.object(project_types, "_store_path", return_value=root / "types.json"),
            patch.object(global_research_settings, "_path", return_value=root / "settings.json"),
        ):
            common = project_types.common_references()["research_standards_references"]
            mathematical = next(
                item for item in project_types.builtin_types() if item.id == "mathematical"
            )
            project_types.replace_custom_types(
                [],
                reference_preferences_update={
                    "common": {"research_standards_references": [row["url"] for row in common]},
                    mathematical.id: {
                        "research_standards_references": [
                            row["url"] for row in mathematical.research_standards_references
                        ]
                    },
                },
            )
            try:
                yield
            finally:
                session_log.flush()

    async def _start_saved(self, path, view, strategy, credential, config, *, marked=False):
        sessions.save_limits(
            str(path),
            {
                **sessions.NEW_DEFAULT_LIMITS,
                "research_rounds": 1,
                "turns_per_round": 1,
                "model_calls": 2,
                "session_duration_minutes": 10,
                "maximum_input_tokens_per_session": 600_000,
                "maximum_estimated_cost_usd": 10.0,
                "output_tokens_per_call": 4000,
            },
        )

        async def defer_worker(*_args):
            return None

        identifier, key, slot = (str(uuid4()) for _ in range(3))
        settings = {"turn_limit": 1, "supervisor_mode": "none"}
        marker = None
        if marked:
            preview = await sessions.preview_bounded_arm(
                str(path),
                strategy.id,
                key,
                view.project.id,
                session_id=identifier,
                model=config["model"],
                reasoning_effort=config["reasoning_effort"],
                deadline_at=(datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
                session_settings=settings,
                total_output_token_limit=16_000,
            )
            marker = admission.marker_from_preview(
                preview, slot_id=slot, manifest_digest=rq_benchmarks.freeze(preview)
            )
            admission.register_arm(
                marker, credential_digest=admission.credential_fingerprint(credential["token"])
            )
        with patch.object(sessions, "_worker", new=defer_worker):
            started = await sessions.start_session(
                str(path),
                strategy.id,
                key,
                view.project.id,
                "api_key" if marked else credential["identity"],
                session_settings=settings,
                matched_arm_slot=slot if marked else None,
            )
        await asyncio.sleep(0)
        record = sessions._read(str(path), started["id"])
        if marked:
            assert marker is not None
            self.assertEqual(started["id"], identifier)
            self.assertEqual(admission.validate_saved_arm(record, str(path)), marker)
        return record

    async def test_marked_role_wire_denies_optional_retrieval_and_runtime_probe(self):
        for marked in (False, True):
            with self.subTest(marked=marked), TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                with self._isolated(root):
                    path = root / "external-role.sigma"
                    view, strategy, credential, config = await setup(path)
                    contexts = []

                    async def handler(request, captured=contexts):
                        payload = json.loads(request.content)
                        self.assertEqual(payload["text"]["format"]["name"], "research_investigator")
                        captured.append(json.loads(payload["input"]))
                        response = provider_response(investigation(1))
                        response["model"] = payload["model"]
                        response["usage"] = {"input_tokens": 10, "output_tokens": 5}
                        return httpx.Response(200, json=response)

                    with (
                        patch.dict(
                            os.environ,
                            {
                                "SIGMA_RESEARCH_CONTEXT_POLICY": "targeted-v1",
                                "SIGMA_RESEARCH_ITERATION_POLICY": "legacy-v1",
                                "SIGMA_OBLIGATION_ATTENTION": "legacy-v1",
                            },
                        ),
                        synthetic_transport(credential, config, handler),
                    ):
                        record = await self._start_saved(
                            path, view, strategy, credential, config, marked=marked
                        )
                        self.assertEqual(record["research_context_version"], 3)
                        record["status"] = "running"
                        sessions._save(str(path), record)
                        with (
                            patch.object(
                                sessions, "_service_optional_role_evidence", new_callable=AsyncMock
                            ) as retrieval,
                            patch.object(
                                sessions,
                                "execution_capabilities",
                                return_value=execution_tool_fixture(True),
                            ) as probe,
                        ):
                            result = await sessions._portfolio_role_call(
                                record["id"],
                                str(path),
                                strategy.id,
                                "investigator",
                                1,
                                asyncio.Semaphore(1),
                                asyncio.Lock(),
                            )
                        self.assertIs(result, True)
                        self.assertEqual(len(contexts), 1)
                        context = contexts[0]
                        if marked:
                            retrieval.assert_not_awaited()
                            probe.assert_not_called()
                            self.assertEqual(
                                context["external_evidence_acquisition"]["status"], "unavailable"
                            )
                            self.assertEqual(
                                {tool["request_field"] for tool in context["execution_tools"]},
                                {"python_code", "sage_code"},
                            )
                            self.assertTrue(
                                all(not tool["available"] for tool in context["execution_tools"])
                            )
                        else:
                            retrieval.assert_awaited_once()
                            probe.assert_called_once()
                            self.assertNotIn("external_evidence_acquisition", context)
                            self.assertTrue(context["execution_tools"][0]["available"])

    async def test_marked_saved_proposals_never_execute_or_invent_result(self):
        for variant in ("registered", "null", "unknown"):
            for runtime in ("python", "sage"):
                with (
                    self.subTest(variant=variant, runtime=runtime),
                    TemporaryDirectory() as directory,
                ):
                    root = Path(directory).resolve()
                    with self._isolated(root):
                        path = root / "external-computation.sigma"
                        view, strategy, credential, config = await setup(path)

                        def forbidden(_request):
                            raise AssertionError("Unexpected provider request")

                        with synthetic_transport(credential, config, forbidden):
                            record = await self._start_saved(
                                path, view, strategy, credential, config, marked=True
                            )
                            record["status"] = "running"
                            output = {**investigation(1), runtime + "_code": "print(2 + 2)"}
                            branch = record["strategy_runs"][0]
                            branch.update(cycle=1, status="running", pending_investigation=output)
                            identifier = str(uuid4())
                            record["steps"].append(
                                {
                                    "id": identifier,
                                    "strategy_id": strategy.id,
                                    "role": "investigator",
                                    "cycle": 1,
                                    "status": "completed",
                                    "output": deepcopy(output),
                                }
                            )
                            sessions._save(str(path), record)
                            before = sessions._read(str(path), record["id"])
                            with (
                                patch.object(sessions, "find_session_execution") as lookup,
                                patch.object(
                                    sessions, "execute_research_code", new_callable=AsyncMock
                                ) as run,
                            ):
                                if variant == "registered":
                                    for _ in range(2):
                                        await sessions._execute_pending_python(
                                            record["id"], str(path), strategy.id, 1, asyncio.Lock()
                                        )
                                else:
                                    invalid = deepcopy(before)
                                    invalid[admission.KEY] = (
                                        None if variant == "null" else {"version": "unknown"}
                                    )
                                    with self.assertRaises(ProjectError):
                                        sessions._save(str(path), invalid)
                                    with (
                                        patch.object(sessions, "_read", return_value=invalid),
                                        self.assertRaises(ProjectError),
                                    ):
                                        await sessions._execute_pending_python(
                                            record["id"], str(path), strategy.id, 1, asyncio.Lock()
                                        )
                                lookup.assert_not_called()
                                run.assert_not_awaited()
                            saved = sessions._read(str(path), record["id"])
                        step = next(item for item in saved["steps"] if item["id"] == identifier)
                        self.assertEqual(step["output"], output)
                        self.assertEqual(saved["strategy_runs"][0]["pending_investigation"], output)
                        self.assertNotIn(runtime + "_execution", step["output"])
                        if variant == "registered":
                            self.assertIn("bounded_arm_execution_unavailable", step)
                            self.assertEqual(
                                sum(
                                    event["kind"].endswith(".unavailable")
                                    for event in saved["events"]
                                ),
                                1,
                            )
                        else:
                            self.assertEqual(saved, before)

    async def test_worker_external_compilers_are_fenced_before_invocation(self):
        variants = ("ordinary", "marked", "upload", "compiler", "malformed")
        for variant in variants:
            with self.subTest(variant=variant), TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                with self._isolated(root):
                    path = root / "external-worker.sigma"
                    view, strategy, credential, config = await setup(path)

                    def forbidden(_request):
                        raise AssertionError("Unexpected provider request")

                    with synthetic_transport(credential, config, forbidden):
                        record = await self._start_saved(
                            path, view, strategy, credential, config, marked=variant != "ordinary"
                        )
                        self.assertEqual(record["status"], "queued")
                        before = deepcopy(record)
                        if variant == "upload":
                            record["uploaded_project_evidence"] = [{"id": "pending-source"}]
                        if variant == "compiler":
                            record["reference_compilation"]["status"] = "pending"
                        if variant == "malformed":
                            record[admission.KEY] = None
                        with (
                            patch.object(
                                sessions,
                                "_ensure_supplied_evidence_compilation",
                                new_callable=AsyncMock,
                                return_value=True,
                            ) as upload,
                            patch.object(
                                sessions,
                                "_ensure_reference_compilation",
                                new_callable=AsyncMock,
                                return_value=True,
                            ) as compiler,
                            patch.object(
                                sessions,
                                "_ensure_mandatory_dispatch_preflight",
                                new_callable=AsyncMock,
                                return_value=True,
                            ),
                            patch.object(
                                sessions, "_portfolio_worker", new_callable=AsyncMock
                            ) as portfolio,
                        ):
                            if variant in ("ordinary", "marked"):
                                await sessions._worker(record["id"], str(path))
                            else:
                                self.assertIn(
                                    "Bounded arm external work denied",
                                    sessions._bounded_arm_compiler_block_reason(record) or "",
                                )
                                with (
                                    patch.object(sessions, "_read", return_value=record),
                                    patch.object(sessions, "_save") as save_denial,
                                ):
                                    try:
                                        route = await sessions._prepare_worker_external_work(
                                            record["id"], str(path)
                                        )
                                    except ProjectError:
                                        save_denial.assert_not_called()
                                    else:
                                        self.assertEqual(route, "blocked")
                                        save_denial.assert_called_once()
                                        denied = save_denial.call_args.args[1]
                                        self.assertEqual(denied["status"], "paused")
                                        self.assertIn(
                                            "Bounded arm external work denied", denied["message"]
                                        )
                                        self.assertEqual(denied["calls_used"], 0)
                                        self.assertFalse(denied["steps"])
                        saved = sessions._read(str(path), record["id"])
                    if variant == "ordinary":
                        upload.assert_awaited_once()
                        compiler.assert_awaited_once()
                        portfolio.assert_awaited_once()
                    else:
                        upload.assert_not_awaited()
                        compiler.assert_not_awaited()
                        if variant == "marked":
                            portfolio.assert_awaited_once()
                        else:
                            portfolio.assert_not_awaited()
                            self.assertEqual(saved, before)
                            self.assertEqual(saved["calls_used"], 0)
                            self.assertFalse(saved["steps"])


if __name__ == "__main__":
    unittest.main()
