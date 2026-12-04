"""Provider-free attention projection tests; integration remains in #979."""

import asyncio
import hashlib
import json
import os
import unittest
from contextlib import AsyncExitStack
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from research_sessions_part1 import (
    REAL_CLIENT,
    investigation,
    provider_response,
    setup,
    skeptic,
    wait_for,
)
from test_research_iteration_contracts import SUPERVISOR_RESPONSE

from sigma import (
    chat,
    papers,
    project_transfer,
    research_curation_service,
    research_sessions,
    session_log,
)
from sigma.context_optimization.wire_context import decode_context
from sigma.projects import ProjectError, create_strategy
from sigma.research_budget import mark_unknown, new_ledger, reserve_before_dispatch, totals
from sigma.research_context_budget import compact_dispatch_context
from sigma.research_curation_funding import reserve_local
from sigma.research_curation_transport import Liability
from sigma.research_obligation_attention import ATTENTION_V2, dispatch_projection, project_attention
from sigma.research_obligation_curation import (
    deterministic_curation,
    ledger_revision,
    restore_aliases,
    validate_curation,
)


def row(identifier, **fields):
    return {
        "obligation_id": identifier,
        "text": f"Research requirement {identifier}",
        "status": "unresolved",
        "text_complete": True,
        **fields,
    }


class AttentionTests(unittest.TestCase):
    def test_projection_does_not_mutate_or_close_authoritative_rows(self):
        ledger = [
            row("critical", importance={"level": "objective_blocking"}),
            row("admin", kind="administrative", importance={"level": "nonblocking_followup"}),
            row("unknown"),
            row("dependency"),
            row(
                "current",
                depends_on=["dependency"],
                epistemic_status="current_investigator_open_obligation",
            ),
            row("closed", status="addressed"),
        ]
        before = deepcopy(ledger)
        result = project_attention(ledger, active_limit=2)
        self.assertEqual(ledger, before)
        self.assertEqual(result.active_ids, ("critical", "dependency", "current"))
        self.assertEqual(result.protected_overflow, 1)
        self.assertEqual(
            {item.obligation_id: item.state for item in result.entries},
            {
                "critical": "active",
                "admin": "deprioritized",
                "unknown": "deferred",
                "dependency": "active",
                "current": "active",
            },
        )

    def test_human_reactivation_preserves_blocked_and_unknown_requirements(self):
        ledger = [
            row("older", status="blocked", depends_on=["prerequisite"]),
            row("prerequisite"),
            row("newer"),
            row("uncertain", status="unknown"),
        ]
        selected, _, diagnostic = dispatch_projection(
            ledger, active_limit=1, protected_ids=frozenset({"older"})
        )
        self.assertEqual(
            {item["obligation_id"] for item in selected},
            {"older", "prerequisite", "uncertain"},
        )
        self.assertEqual(diagnostic["protected_overflow"], 1)
        self.assertEqual(ledger[0]["status"], "blocked")

    def test_onp_shaped_capacity_does_not_delete_history(self):
        ledger = [row(f"o{n}") for n in range(1, 152)]
        ledger.extend(
            row(
                f"o{n}",
                kind="administrative",
                importance={"level": "nonblocking_followup"},
            )
            for n in range(152, 200)
        )
        before = deepcopy(ledger)
        result = project_attention(ledger)
        self.assertEqual(len(result.entries), 199)
        self.assertEqual(len(result.active_ids), 48)
        self.assertEqual(sum(item.state == "deprioritized" for item in result.entries), 48)
        self.assertEqual(ledger, before)

    def test_ambiguous_admin_and_incomplete_text_are_not_low_value(self):
        ledger = [
            row("unknown-admin", kind="administrative"),
            row(
                "incomplete",
                kind="administrative",
                importance={"level": "nonblocking_followup"},
                text_complete=False,
            ),
        ]
        self.assertEqual(project_attention(ledger).active_ids, ("unknown-admin", "incomplete"))

    def test_soft_budget_retains_protected_and_transitive_prerequisites(self):
        ledger = [
            row("root", status="addressed"),
            row("middle", status="addressed", depends_on=["root"]),
            row(
                "critical",
                depends_on=["middle"],
                text="x" * 4000,
                importance={"level": "objective_blocking"},
            ),
            row("routine", text="y" * 4000),
        ]
        selected, _, diagnostic = dispatch_projection(ledger, active_limit=2)
        context = {
            "scheduler_version": 2,
            "obligation_ledger": selected,
            "context_manifest": {"obligation_attention": diagnostic},
        }
        compact_dispatch_context(context, limit=8192)
        self.assertTrue(
            {"root", "middle", "critical"}
            <= {item["obligation_id"] for item in context["obligation_ledger"]}
        )
        self.assertEqual(ledger[0]["status"], "addressed")
        self.assertEqual(ledger[2]["status"], "unresolved")

    def test_defer_until_supported_prerequisite_without_closing(self):
        ledger = [
            row("prerequisite"),
            row("dependent", status="blocked", depends_on=["prerequisite"]),
            row(
                "critical",
                depends_on=["prerequisite"],
                importance={"level": "objective_blocking"},
            ),
        ]
        original = deepcopy(ledger)
        projection = project_attention(ledger, active_limit=3)
        entries = {item.obligation_id: item for item in projection.entries}
        self.assertEqual(entries["dependent"].state, "deferred")
        self.assertEqual(entries["dependent"].reopening_ids, ("prerequisite",))
        self.assertEqual(entries["critical"].state, "active")
        self.assertEqual(entries["prerequisite"].state, "active")
        self.assertEqual(ledger, original)
        ledger[0]["status"] = "addressed"
        self.assertNotIn("dependent", project_attention(ledger).active_ids)
        ledger[0]["justification_status"] = "accepted_exact_wire"
        self.assertIn("dependent", project_attention(ledger).active_ids)
        self.assertEqual(ledger[1]["status"], "blocked")
        ledger[0]["status"] = "unresolved"
        self.assertNotIn("dependent", project_attention(ledger).active_ids)

    def test_history_snapshot_retains_199_rows_before_attention_projection(self):
        ledger = [row(f"o{n}") for n in range(1, 200)]
        ledger[0]["importance"] = {"level": "objective_blocking"}
        with (
            patch.object(research_sessions, "_all", return_value=[]),
            patch.object(research_sessions, "_obligation_ledger", return_value=(ledger, 0, [])),
        ):
            legacy, legacy_omitted, *_ = research_sessions._prior_session_obligations_index(
                "/unused", "current", ["strategy"]
            )
            frozen, omitted, *_ = research_sessions._prior_session_obligations_index(
                "/unused", "current", ["strategy"], attention_snapshot=True
            )
        self.assertEqual(len(legacy), 24)
        self.assertEqual(legacy_omitted, 175)
        self.assertEqual(len(frozen), 199)
        self.assertEqual(omitted, 0)
        self.assertEqual(
            [item["obligation_id"] for item in frozen],
            [item["obligation_id"] for item in ledger],
        )
        selected, omitted_ids, _ = dispatch_projection(frozen, active_limit=48)
        self.assertEqual(len(selected), 48)
        self.assertEqual(len(omitted_ids), 151)
        self.assertIn("o1", {item["obligation_id"] for item in selected})

    def test_feasible_actionable_work_precedes_recent_low_value_followup(self):
        ledger = [
            row("actionable", status="actionable"),
            row("routine"),
            row("nonblocking", importance={"level": "nonblocking_followup"}),
        ]
        before = deepcopy(ledger)
        projection = project_attention(
            ledger,
            active_limit=1,
            prioritized_ids=frozenset({"nonblocking"}),
            policy_version=ATTENTION_V2,
        )
        self.assertEqual(projection.active_ids, ("actionable",))
        self.assertEqual(
            project_attention(
                ledger, active_limit=1, prioritized_ids=frozenset({"nonblocking"})
            ).active_ids,
            ("nonblocking",),
        )
        self.assertEqual(ledger, before)

    def test_invalid_identity_or_cap_rejected(self):
        with self.assertRaises(ValueError):
            project_attention([row("same"), row("same")])
        with self.assertRaises(ValueError):
            project_attention([row("a")], protected_ids=frozenset({"foreign"}))
        with self.assertRaises(ValueError):
            project_attention([row("a")], active_limit=0)


class CurationRecoveryTests(unittest.TestCase):
    def test_pre_dispatch_restart_releases_only_proven_unused_reservation_once(self):
        hard = new_ledger(
            call_limit=8,
            input_token_limit=100_000,
            output_tokens_per_call=1024,
            cost_limit_usd=1,
            input_price_per_million=1,
            output_price_per_million=2,
        )
        record = {
            "hard_budget_ledger": hard,
            "calls_used": 0,
            "tokens_reserved": 0,
            "estimated_cost_reserved_usd": 0.0,
        }
        attempt = {
            "request_id": "aux",
            "status": "running",
            "attempt_status": "preparing",
            "metered_cost": True,
            "hosted": False,
        }
        reserve_local(record, attempt, b"fixture", Liability(8199, 1024, 9223, 0.02))
        self.assertEqual(record["calls_used"], 1)
        self.assertGreater(record["tokens_reserved"], 0)
        research_curation_service.recover_interrupted_curation(record, now=research_sessions._now)
        self.assertEqual(record["calls_used"], 0)
        self.assertEqual(record["tokens_reserved"], 0)
        self.assertEqual(record["estimated_cost_reserved_usd"], 0.0)
        self.assertEqual(hard["calls"], [])
        self.assertEqual(attempt["attempt_status"], "not_dispatched")
        self.assertEqual(attempt["reason"], "restart_before_dispatch")
        recovered = deepcopy(record)
        research_curation_service.recover_interrupted_curation(record, now=research_sessions._now)
        self.assertEqual(record, recovered)

    def test_restart_abandons_only_auxiliary_liability_and_preserves_integrity_errors(self):
        for other_blocker in ("role_unknown", "integrity_error", None):
            with self.subTest(other_blocker=other_blocker):
                ledger = new_ledger(
                    call_limit=8,
                    input_token_limit=100_000,
                    output_tokens_per_call=1024,
                    cost_limit_usd=1,
                    input_price_per_million=1,
                    output_price_per_million=2,
                )
                auxiliary = reserve_before_dispatch(ledger, call_id="aux", request_body=b"test")
                auxiliary["purpose"] = "obligation_curation"
                if other_blocker == "role_unknown":
                    reserve_before_dispatch(
                        ledger, call_id="role", request_body=b"role", allow_concurrent=True
                    )
                    mark_unknown(ledger, call_id="role")
                elif other_blocker == "integrity_error":
                    ledger["blocked_reason"] = "Prior usage-bound violation"
                before = totals(ledger)
                record = {
                    "hard_budget_ledger": ledger,
                    "obligation_curation_attempts": [
                        {
                            "request_id": "aux",
                            "status": "running",
                            "attempt_status": "dispatched_unknown",
                        }
                    ],
                }
                research_curation_service.recover_interrupted_curation(
                    record, now=research_sessions._now
                )
                after = totals(ledger)
                attempt = record["obligation_curation_attempts"][0]
                self.assertEqual(attempt["status"], "fallback")
                self.assertEqual(attempt["attempt_status"], "unknown")
                self.assertEqual(
                    before["cost_usd_used_or_reserved"], after["cost_usd_used_or_reserved"]
                )
                self.assertEqual(
                    before["calls_including_unknown"], after["calls_including_unknown"]
                )
                if other_blocker is None:
                    self.assertIsNone(ledger["blocked_reason"])
                    self.assertEqual(auxiliary["status"], "unknown_curation_abandoned")
                else:
                    self.assertEqual(ledger["blocked_reason"], before["blocked_reason"])
                checkpoint = deepcopy(record)
                research_curation_service.recover_interrupted_curation(
                    record, now=research_sessions._now
                )
                self.assertEqual(record, checkpoint)


class AttentionProductionTests(unittest.IsolatedAsyncioTestCase):
    async def test_auxiliary_model_call_is_metered_and_applied_in_real_session(self):
        await self._run_auxiliary_case("valid")

    async def test_auxiliary_rejection_invalid_response_and_unknown_delivery(self):
        for scenario in ("invalid", "quota", "timeout", "cancelled_transport"):
            with self.subTest(scenario=scenario):
                await self._run_auxiliary_case(scenario)

    async def test_auxiliary_disabled_unavailable_and_cancelled_preflight_continue(self):
        for scenario in ("disabled", "unavailable", "cancelled_preflight"):
            with self.subTest(scenario=scenario):
                await self._run_auxiliary_case(scenario)

    async def test_real_auxiliary_budget_exhaustion_preserves_feasible_research(self):
        # Derive a tight frozen input ceiling from a matched, no-auxiliary run.
        # It must still accommodate every ordinary conservative role reservation.
        ceiling = await self._run_auxiliary_case("disabled", budget_pressure=True)
        assert isinstance(ceiling, int)
        # Independent runs have different compact-ID allocations, source selection,
        # and outer request envelopes. Allow ordinary role headroom while the
        # larger 48-row auxiliary reservation must still fail admission.
        await self._run_auxiliary_case(
            "budget", input_ceiling=ceiling + 12_000, budget_pressure=True
        )

    async def test_frozen_v1_accepted_auxiliary_survives_resume_with_v2_environment(self):
        await self._run_auxiliary_case("valid", legacy_resume=True)

    async def test_frozen_auxiliary_model_price_and_changed_binding_fences(self):
        for scenario in ("expensive_model", "changed_binding"):
            with self.subTest(scenario=scenario):
                await self._run_auxiliary_case(scenario)

    async def test_restart_after_attention_projection_before_role_reservation(self):
        await self._run_auxiliary_case("valid", v2_restart=True, projection_restart=True)

    async def test_v2_settled_and_unknown_auxiliary_restart_without_replay(self):
        for scenario in ("valid", "timeout"):
            with self.subTest(scenario=scenario):
                await self._run_auxiliary_case(scenario, v2_restart=True)

    async def test_concurrent_auxiliary_failures_retain_shared_budget_liability(self):
        async with AsyncExitStack() as fixture_log_stack:
            directory = fixture_log_stack.enter_context(TemporaryDirectory())
            fixture_log_stack.push_async_callback(asyncio.to_thread, session_log.flush)
            path = Path(directory) / "concurrent-curation.sigma"
            view, first, credential, config = await setup(path)
            second = create_strategy(
                path, "Independent boundary", "Check a distinct boundary condition."
            ).project.strategies[-1]
            ledger = [
                row(
                    f"{index}-{n:02}",
                    strategy_id=strategy.id,
                    text=f"Research requirement {index}-{n:02}",
                    source_refs=[
                        {
                            "project_id": view.project.id,
                            "strategy_id": strategy.id,
                            "artifact_id": f"source-{index}-{n}",
                        }
                    ],
                )
                for index, strategy in enumerate((first, second))
                for n in range(20)
            ]
            limits = {
                **research_sessions.NEW_DEFAULT_LIMITS,
                "maximum_estimated_cost_usd": 10.0,
                "maximum_input_tokens_per_session": 1_000_000,
            }
            research_sessions.save_limits(str(path), limits)
            ready = asyncio.Event()
            both_auxiliary = asyncio.Event()
            sibling_role = asyncio.Event()
            auxiliary_ids = []
            role_slots = []
            snapshots = []
            concurrent_auxiliary = []
            overlapping_role = []
            active = peak = 0

            async def handler(request):
                nonlocal active, peak
                await ready.wait()
                payload = json.loads(request.content)
                name = payload["text"]["format"]["name"]
                context = (
                    decode_context(payload["input"])
                    if name in {"research_investigator", "research_skeptic"}
                    else json.loads(payload["input"])
                )
                active += 1
                peak = max(peak, active)
                try:
                    record = research_sessions._read(str(path), started["id"])
                    hard = record["hard_budget_ledger"]
                    snapshots.append(hard)
                    if name == "administrative_obligation_curation":
                        strategy_id = context["strategy_id"]
                        auxiliary_ids.append(strategy_id)
                        if len(auxiliary_ids) == 2:
                            concurrent_auxiliary.append(hard)
                            both_auxiliary.set()
                        await asyncio.wait_for(both_auxiliary.wait(), 10)
                        if strategy_id == first.id:
                            raise httpx.ReadTimeout("uncertain auxiliary delivery", request=request)
                        await asyncio.wait_for(sibling_role.wait(), 10)
                        return httpx.Response(429, json={"error": {"code": "rate_limit_exceeded"}})
                    strategy_id = context["strategy"]["id"]
                    cycle = context["cycle"]
                    role = name.removeprefix("research_")
                    role_slots.append((strategy_id, cycle, role))
                    if strategy_id == first.id and cycle == 2 and role == "investigator":
                        overlapping_role.append(hard)
                        sibling_role.set()
                    output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                    return httpx.Response(200, json=provider_response(output))
                finally:
                    active -= 1

            with (
                patch.dict(
                    os.environ,
                    {
                        "SIGMA_OBLIGATION_ATTENTION": ATTENTION_V2,
                        "SIGMA_OBLIGATION_MODEL_CURATION": "true",
                        "SIGMA_OBLIGATION_CURATION_MODEL": "gpt-6-luna",
                        "SIGMA_OBLIGATION_CURATION_EFFORT": "low",
                        "SIGMA_OBLIGATION_ATTENTION_LIMIT": "5",
                        "SIGMA_CURATION_MAXIMUM_ROWS": "24",
                        "SIGMA_CURATION_MAXIMUM_PAYLOAD_BYTES": "24000",
                        "SIGMA_CURATION_MINIMUM_CYCLE_GAP": "3",
                        "SIGMA_CURATION_MAXIMUM_CALLS": "2",
                        "SIGMA_CURATION_OUTPUT_TOKEN_BOUND": "1024",
                        "SIGMA_RESEARCH_ITERATION_POLICY": "legacy-v1",
                        "SIGMA_RESEARCH_GLOBAL_INFLIGHT": "2",
                        "SIGMA_RESEARCH_SESSION_INFLIGHT": "2",
                    },
                ),
                patch.object(
                    research_sessions, "auth_context", new=AsyncMock(return_value=credential)
                ),
                patch.object(
                    research_sessions, "configuration", new=AsyncMock(return_value=config)
                ),
                patch.object(
                    research_sessions,
                    "_prior_session_obligations_index",
                    return_value=(ledger, 0, [], {}, {}, {}),
                ),
                patch.object(
                    research_curation_service,
                    "models",
                    new=AsyncMock(
                        return_value={"models": [{"id": "gpt-6-luna", "availability": "available"}]}
                    ),
                ),
                patch(
                    "sigma.research_sessions.httpx.AsyncClient",
                    side_effect=lambda **kwargs: REAL_CLIENT(
                        transport=httpx.MockTransport(handler), **kwargs
                    ),
                ),
                patch.object(
                    chat,
                    "respond",
                    new=AsyncMock(return_value={"usage": {"input_tokens": 7, "output_tokens": 2}}),
                ),
                patch.object(chat, "_response_text", return_value=SUPERVISOR_RESPONSE),
                patch.object(research_sessions, "execution_capabilities", return_value=[]),
            ):
                started = await research_sessions.start_session(
                    str(path),
                    first.id,
                    str(uuid4()),
                    view.project.id,
                    credential["identity"],
                    strategy_ids=[first.id, second.id],
                    session_settings={"turn_limit": 3, "supervisor_mode": "none"},
                )
                ready.set()
                try:
                    await wait_for(path, started["id"])
                    saved = research_sessions._read(str(path), started["id"])
                finally:
                    await asyncio.to_thread(session_log.flush)

            self.assertEqual(saved["status"], "ended", saved.get("message"))
            self.assertCountEqual(auxiliary_ids, [first.id, second.id])
            self.assertEqual(peak, 2)
            self.assertEqual(active, 0)
            self.assertEqual(len(concurrent_auxiliary), 1)
            self.assertEqual(len(overlapping_role), 1)
            self.assertEqual(len(role_slots), len(set(role_slots)))
            for strategy in (first, second):
                self.assertIn((strategy.id, 2, "investigator"), role_slots)
                self.assertIn((strategy.id, 2, "skeptic"), role_slots)

            attempts = {item["strategy_id"]: item for item in saved["obligation_curation_attempts"]}
            self.assertEqual(len(saved["obligation_curation_attempts"]), 2)
            self.assertEqual(set(attempts), {first.id, second.id})
            unknown = attempts[first.id]
            rejected = attempts[second.id]
            self.assertEqual(unknown["attempt_status"], "unknown")
            self.assertEqual(rejected["attempt_status"], "rejected")
            for attempt in attempts.values():
                self.assertEqual(attempt["funding_provenance"], "api_key")
            self.assertEqual(saved["funding_source"], "api_key")
            self.assertEqual(saved["prior_session_obligations"], ledger)

            def by_id(hard):
                return {item["call_id"]: item for item in hard["calls"]}

            hard = saved["hard_budget_ledger"]
            before = by_id(concurrent_auxiliary[0])
            overlap = by_id(overlapping_role[0])
            final = by_id(hard)
            unknown_id = unknown["request_id"]
            rejected_id = rejected["request_id"]
            self.assertEqual(before[unknown_id]["status"], "reserved")
            self.assertEqual(before[rejected_id]["status"], "reserved")
            self.assertEqual(overlap[unknown_id]["status"], "unknown_curation_abandoned")
            self.assertEqual(overlap[rejected_id]["status"], "reserved")
            self.assertEqual(final[unknown_id]["status"], "unknown_curation_abandoned")
            self.assertEqual(final[rejected_id]["status"], "rejected")
            for key in ("input_token_bound", "output_token_reservation", "cost_bound_usd"):
                self.assertGreater(before[unknown_id][key], 0)
                self.assertEqual(overlap[unknown_id][key], before[unknown_id][key])
                self.assertEqual(final[unknown_id][key], before[unknown_id][key])
            self.assertNotIn("input_tokens", final[unknown_id])
            self.assertNotIn("output_tokens", final[unknown_id])
            self.assertEqual(final[rejected_id]["input_tokens"], 0)
            self.assertEqual(final[rejected_id]["output_tokens"], 0)
            self.assertEqual(final[rejected_id]["cost_bound_usd"], 0.0)
            role = next(
                step
                for step in saved["steps"]
                if step["strategy_id"] == first.id
                and step["cycle"] == 2
                and step["role"] == "investigator"
            )
            self.assertEqual(overlap[role["id"]]["status"], "reserved")
            role_ids = {step["id"] for step in saved["steps"] if step["status"] == "completed"}
            review_ids = {
                review["id"]
                for review in saved["supervisor_reviews"]
                if review.get("id") and review.get("attempt_status") != "not_dispatched"
            }
            counted = role_ids | review_ids | {unknown_id, rejected_id}
            self.assertEqual(len(role_ids), len(role_slots))
            self.assertEqual(saved["calls_used"], len(counted))
            self.assertTrue(counted <= final.keys())
            for snapshot in [*snapshots, hard]:
                self.assertEqual(len(by_id(snapshot)), len(snapshot["calls"]))
                used = totals(snapshot)
                self.assertLessEqual(used["calls_including_unknown"], snapshot["call_limit"])
                self.assertLessEqual(
                    used["input_tokens_used_or_reserved"], snapshot["input_token_limit"]
                )
                self.assertLessEqual(used["cost_usd_used_or_reserved"], snapshot["cost_limit_usd"])
            self.assertIsNone(hard["blocked_reason"])

    async def _run_auxiliary_case(
        self,
        scenario,
        *,
        input_ceiling=600_000,
        budget_pressure=False,
        legacy_resume=False,
        v2_restart=False,
        projection_restart=False,
    ):
        async with AsyncExitStack() as fixture_log_stack:
            directory = fixture_log_stack.enter_context(TemporaryDirectory())
            fixture_log_stack.push_async_callback(asyncio.to_thread, session_log.flush)
            path = Path(directory) / "curation.sigma"
            view, strategy, credential, config = await setup(path)
            ledger = [
                row(
                    f"o{n:02}",
                    text=(
                        f"Research requirement o{n:02}: "
                        + "Verify the detailed scoped condition. " * 20
                        if budget_pressure
                        else f"Research requirement o{n:02}"
                    ),
                    strategy_id=strategy.id,
                    source_refs=[
                        {
                            "project_id": view.project.id,
                            "strategy_id": strategy.id,
                            "artifact_id": f"source-{n}",
                        }
                    ],
                )
                for n in range(48 if budget_pressure else 20)
            ]
            requests = []
            auxiliary_requests = []
            reached = asyncio.Event()
            resumed = False
            crash_images = []
            original_service = research_curation_service.service_optional_curation
            original_audit = research_sessions._role_input_audit
            projection_audits = []
            selected_model = "gpt-6-astra" if scenario == "expensive_model" else "gpt-6-luna"

            async def service(path, session_id, strategy_id, cycle, state_lock, *, port):
                if scenario == "changed_binding" and cycle == 2:
                    # The role keeps its existing binding. Change only the
                    # auxiliary's fresh pre-transport connection, after reserve.
                    changed = {
                        **credential,
                        "identity": "other-fixture-account",
                        "mode": "chatgpt",
                        "token": "other-fixture-token",
                    }
                    await original_service(
                        path,
                        session_id,
                        strategy_id,
                        cycle,
                        state_lock,
                        port=replace(port, auth=AsyncMock(side_effect=[credential, changed])),
                    )
                else:
                    await original_service(
                        path, session_id, strategy_id, cycle, state_lock, port=port
                    )
                if (
                    (legacy_resume or v2_restart)
                    and not projection_restart
                    and cycle == 2
                    and not resumed
                ):
                    if v2_restart:
                        crash_images.append(research_sessions._read(path, session_id))
                    reached.set()
                    await asyncio.Event().wait()

            def capture_projection(record, role, context, credential_token, **kwargs):
                audit = original_audit(record, role, context, credential_token, **kwargs)
                if projection_restart and role == "investigator" and context["cycle"] == 2:
                    projection_audits.append(
                        (
                            audit["obligation_curation_checkpoint"],
                            tuple(item["obligation_id"] for item in context["obligation_ledger"]),
                        )
                    )
                    if not resumed:
                        crash_images.append(research_sessions._read(str(path), record["id"]))
                        # Actual final context/audit built; no role reservation
                        # or provider request has been saved for this slot.
                        raise asyncio.CancelledError
                return audit

            async def handler(request):
                payload = json.loads(request.content)
                name = payload["text"]["format"]["name"]
                context = (
                    decode_context(payload["input"])
                    if name in {"research_investigator", "research_skeptic"}
                    else json.loads(payload["input"])
                )
                if name == "administrative_obligation_curation":
                    auxiliary_requests.append(context)
                    self.assertEqual(payload["model"], selected_model)
                    self.assertEqual(payload["reasoning"], {"effort": "low"})
                    self.assertLessEqual(len(context["obligations"]), 48 if budget_pressure else 24)
                    self.assertEqual(payload["max_output_tokens"], 1024)
                    if scenario == "quota":
                        return httpx.Response(429, json={"error": {"code": "rate_limit_exceeded"}})
                    if scenario == "timeout":
                        raise httpx.ReadTimeout("fixture delivery uncertain", request=request)
                    if scenario == "cancelled_transport":
                        raise asyncio.CancelledError
                    candidate = next(
                        item for item in context["obligations"] if item["obligation_id"] == "o00"
                    )
                    output = {
                        "base_revision": context["base_revision"],
                        "groups": [],
                        "attention": [
                            {
                                "operation": "addressed" if scenario == "invalid" else "prioritize",
                                "obligation_id": "o00",
                                "exact_text": candidate["text"],
                                "rationale": "Consider the older feasible research requirement.",
                            }
                        ],
                    }
                else:
                    role = name.removeprefix("research_")
                    requests.append((role, context))
                    output = (
                        investigation(context["cycle"])
                        if role == "investigator"
                        else skeptic(context["cycle"])
                    )
                return httpx.Response(200, json=provider_response(output))

            limits = {
                **research_sessions.NEW_DEFAULT_LIMITS,
                "maximum_estimated_cost_usd": 10.0,
                "maximum_input_tokens_per_session": input_ceiling,
            }
            research_sessions.save_limits(str(path), limits)
            with (
                patch.dict(
                    os.environ,
                    {
                        "SIGMA_OBLIGATION_ATTENTION": "attention-v1"
                        if legacy_resume
                        else ATTENTION_V2,
                        "SIGMA_CURATION_MAXIMUM_ROWS": "48" if budget_pressure else "24",
                        "SIGMA_CURATION_MAXIMUM_PAYLOAD_BYTES": "64000"
                        if budget_pressure
                        else "24000",
                        "SIGMA_OBLIGATION_ATTENTION_LIMIT": "5",
                        "SIGMA_OBLIGATION_MODEL_CURATION": (
                            "false" if scenario == "disabled" else "true"
                        ),
                        "SIGMA_OBLIGATION_CURATION_MODEL": selected_model,
                        "SIGMA_OBLIGATION_CURATION_EFFORT": "low",
                        "SIGMA_CURATION_MINIMUM_CYCLE_GAP": "3",
                        "SIGMA_CURATION_MAXIMUM_CALLS": "2",
                        "SIGMA_CURATION_OUTPUT_TOKEN_BOUND": "1024",
                        "SIGMA_RESEARCH_ITERATION_POLICY": "legacy-v1",
                    },
                ),
                patch.object(
                    research_sessions, "auth_context", new=AsyncMock(return_value=credential)
                ),
                patch.object(
                    research_sessions, "configuration", new=AsyncMock(return_value=config)
                ),
                patch.object(research_curation_service, "service_optional_curation", service),
                patch.object(
                    research_sessions, "_role_input_audit", side_effect=capture_projection
                ),
                patch.object(
                    research_curation_service,
                    "models",
                    new=AsyncMock(
                        return_value={
                            "models": [
                                {
                                    "id": selected_model,
                                    "availability": (
                                        "unavailable" if scenario == "unavailable" else "available"
                                    ),
                                }
                            ]
                        },
                        side_effect=(
                            asyncio.CancelledError if scenario == "cancelled_preflight" else None
                        ),
                    ),
                ) as discover,
                patch.object(
                    research_sessions,
                    "_prior_session_obligations_index",
                    return_value=(ledger, 0, [], {}, {}, {}),
                ),
                patch(
                    "sigma.research_sessions.httpx.AsyncClient",
                    side_effect=lambda **kwargs: REAL_CLIENT(
                        transport=httpx.MockTransport(handler), **kwargs
                    ),
                ),
                patch.object(
                    chat,
                    "respond",
                    new=AsyncMock(return_value={"usage": {"input_tokens": 7, "output_tokens": 2}}),
                ),
                patch.object(chat, "_response_text", return_value=SUPERVISOR_RESPONSE),
                patch.object(research_sessions, "execution_capabilities", return_value=[]),
            ):
                session = await research_sessions.start_session(
                    str(path),
                    strategy.id,
                    str(uuid4()),
                    view.project.id,
                    credential["identity"],
                    session_settings={"turn_limit": 3, "supervisor_mode": "none"},
                )
                if legacy_resume or v2_restart:
                    if projection_restart:
                        paused = await wait_for(path, session["id"])
                        self.assertEqual(len(projection_audits), 1)
                        self.assertEqual(len(crash_images[0]["steps"]), 2)
                    else:
                        await asyncio.wait_for(reached.wait(), 15)
                        paused = await research_sessions.control_session(
                            str(path), session["id"], "pause"
                        )
                    self.assertEqual(paused["status"], "paused")
                    checkpoint = research_sessions._read(str(path), session["id"])
                    if v2_restart:
                        self.assertEqual(len(crash_images), 1)
                        crash = crash_images[0]
                        self.assertEqual(crash["status"], "running")
                        research_sessions._save(str(path), crash)
                        checkpoint = research_sessions._recover(
                            research_sessions._read(str(path), session["id"])
                        )
                        self.assertEqual(checkpoint["status"], "paused")
                        self.assertEqual(
                            checkpoint["hard_budget_ledger"], crash["hard_budget_ledger"]
                        )
                        self.assertEqual(
                            checkpoint["obligation_curation_attempts"],
                            crash["obligation_curation_attempts"],
                        )
                    accepted = deepcopy(checkpoint["obligation_curation_attempts"])
                    self.assertEqual(len(accepted), 1)
                    if scenario == "valid":
                        self.assertEqual(accepted[0]["status"], "completed")
                        self.assertEqual(
                            accepted[0]["delta"]["version"],
                            "curation-request-v1" if legacy_resume else "curation-request-v2",
                        )
                        self.assertEqual(
                            accepted[0]["delta"]["base_revision"],
                            accepted[0]["plan"]["base_revision"],
                        )
                    else:
                        self.assertEqual(accepted[0]["attempt_status"], "unknown")
                        self.assertNotIn("delta", accepted[0])
                    self.assertEqual(len(requests), 2)
                    resumed = True
                    changed_version = ATTENTION_V2 if legacy_resume else "attention-v1"
                    with patch.dict(
                        os.environ,
                        {
                            "SIGMA_OBLIGATION_ATTENTION": changed_version,
                            "SIGMA_OBLIGATION_CURATION_MODEL": "gpt-6-astra",
                            "SIGMA_OBLIGATION_CURATION_EFFORT": "high",
                            "SIGMA_OBLIGATION_MODEL_CURATION": "false",
                            "SIGMA_CURATION_MINIMUM_CYCLE_GAP": "1",
                            "SIGMA_CURATION_MAXIMUM_CALLS": "8",
                            "SIGMA_CURATION_OUTPUT_TOKEN_BOUND": "4096",
                        },
                    ):
                        await research_sessions.control_session(str(path), session["id"], "resume")
                        await wait_for(path, session["id"])
                    final = research_sessions._read(str(path), session["id"])
                    self.assertEqual(
                        final["obligation_attention"]["version"],
                        "attention-v1" if legacy_resume else ATTENTION_V2,
                    )
                    self.assertEqual(final["obligation_curation_attempts"], accepted)
                    self.assertEqual(
                        final["obligation_attention"], checkpoint["obligation_attention"]
                    )
                    if projection_restart:
                        self.assertEqual(len(projection_audits), 2)
                        self.assertEqual(projection_audits[0], projection_audits[1])
                        self.assertIn("o00", projection_audits[1][1])
                    if v2_restart:
                        prefix = checkpoint["hard_budget_ledger"]["calls"]
                        self.assertEqual(
                            final["hard_budget_ledger"]["calls"][: len(prefix)], prefix
                        )
                        members = project_transfer.decode_bundle(
                            json.loads(project_transfer.export_project(path))
                        )
                        exported = json.loads(members[f"research-sessions/{session['id']}.json"])
                        self.assertEqual(exported["obligation_curation_attempts"], accepted)
                else:
                    await wait_for(path, session["id"])
                saved = research_sessions._read(str(path), session["id"])
            if scenario == "changed_binding":
                self.assertEqual(auxiliary_requests, [])
                self.assertEqual(saved["status"], "ended")
                self.assertEqual(len(requests), 6)
                attempts = saved["obligation_curation_attempts"]
                self.assertEqual(len(attempts), 1)
                self.assertEqual(attempts[0]["attempt_status"], "not_dispatched")
                self.assertEqual(attempts[0]["reason"], "cancelled_before_transport")
                self.assertEqual(attempts[0]["failure_type"], "connection_changed")
                self.assertEqual(attempts[0]["funding_provenance"], "api_key")
                self.assertEqual(saved["funding_source"], "api_key")
                self.assertFalse(
                    any(
                        item.get("purpose") == "obligation_curation"
                        for item in saved["hard_budget_ledger"]["calls"]
                    )
                )
                calls = saved["hard_budget_ledger"]["calls"]
                by_call = {item["call_id"]: item for item in calls}
                self.assertEqual(len(by_call), len(calls))
                role_ids = {step["id"] for step in saved["steps"] if step["status"] == "completed"}
                review_ids = {
                    review["id"]
                    for review in saved["supervisor_reviews"]
                    if review.get("id") and review.get("attempt_status") != "not_dispatched"
                }
                self.assertEqual(len(role_ids), 6)
                self.assertFalse(role_ids & review_ids)
                counted = role_ids | review_ids
                self.assertEqual(saved["calls_used"], len(counted))
                self.assertTrue(counted <= by_call.keys())
                self.assertNotIn(attempts[0]["request_id"], counted)
                self.assertNotIn(attempts[0]["request_id"], by_call)
                self.assertEqual(saved["prior_session_obligations"], ledger)
                return
            if scenario in {
                "disabled",
                "unavailable",
                "cancelled_preflight",
                "budget",
                "expensive_model",
            }:
                self.assertEqual(auxiliary_requests, [])
                self.assertEqual(saved.get("obligation_curation_attempts", []), [])
                self.assertEqual(saved["prior_session_obligations"], ledger)
                self.assertEqual(saved["status"], "ended")
                self.assertEqual(len(requests), 6)
                expected_reason = {
                    "disabled": "disabled",
                    "unavailable": "model_unavailable",
                    "cancelled_preflight": "cancelled_preflight",
                    "budget": "budget_or_context_unavailable",
                    "expensive_model": "auxiliary_price_exceeds_frozen_rates",
                }[scenario]
                self.assertIn(
                    expected_reason,
                    {item["reason"] for item in saved["obligation_curation_decisions"]},
                )
                self.assertFalse(
                    any(
                        item.get("purpose") == "obligation_curation"
                        for item in saved["hard_budget_ledger"]["calls"]
                    )
                )
                peak_input = settled_input = 0
                for call in saved["hard_budget_ledger"]["calls"]:
                    self.assertEqual(call["status"], "settled")
                    peak_input = max(peak_input, settled_input + call["input_token_bound"])
                    settled_input += call["input_tokens"]
                return peak_input
            self.assertEqual(len(auxiliary_requests), 1)
            # Frequency gate stops cycle 3 before model discovery, not just
            # before paid transport. Resume keeps the original frozen policy.
            self.assertEqual(discover.await_count, 1)
            self.assertIn(
                {"strategy_id": strategy.id, "cycle": 3, "reason": "frequency_limit"},
                saved["obligation_curation_decisions"],
            )
            attempt = saved["obligation_curation_attempts"][0]
            self.assertEqual(attempt["status"], "completed" if scenario == "valid" else "fallback")
            expected_attempt = {
                "valid": "settled",
                "invalid": "settled",
                "quota": "rejected",
                "timeout": "unknown",
                "cancelled_transport": "unknown",
            }[scenario]
            self.assertEqual(attempt["attempt_status"], expected_attempt)
            if scenario in {"valid", "invalid"}:
                self.assertEqual(attempt["token_usage"]["input_tokens"], 120)
                self.assertGreater(attempt["estimated_cost_usd"], 0)
            else:
                self.assertNotIn("token_usage", attempt)
            reservation = next(
                item
                for item in saved["hard_budget_ledger"]["calls"]
                if item["call_id"] == attempt["request_id"]
            )
            self.assertEqual(reservation["purpose"], "obligation_curation")
            if legacy_resume:
                self.assertNotIn("request_body_bytes", attempt)
            else:
                self.assertEqual(reservation["request_body_bytes"], attempt["request_body_bytes"])
                self.assertGreater(attempt["request_body_bytes"], 0)
            expected_reservation = (
                "unknown_curation_abandoned"
                if scenario in {"timeout", "cancelled_transport"}
                else expected_attempt
            )
            self.assertEqual(reservation["status"], expected_reservation)
            if scenario in {"timeout", "cancelled_transport"}:
                self.assertGreater(reservation["cost_bound_usd"], 0)
                self.assertGreater(reservation["output_token_reservation"], 0)
                self.assertIsNone(saved["hard_budget_ledger"]["blocked_reason"])
            if scenario == "cancelled_transport":
                self.assertIn(
                    "cancelled_transport",
                    {item["reason"] for item in saved["obligation_curation_decisions"]},
                )
            if scenario == "quota":
                self.assertEqual(reservation["cost_bound_usd"], 0)
            self.assertEqual(saved["prior_session_obligations"], ledger)
            self.assertEqual(saved["status"], "ended")
            self.assertEqual(len(requests), 6)
            # Session counters include dispatched Supervisor calls, but not the
            # reference compiler. The hard ledger includes all funded calls.
            calls = saved["hard_budget_ledger"]["calls"]
            by_call = {item["call_id"]: item for item in calls}
            self.assertEqual(len(by_call), len(calls))
            role_ids = {step["id"] for step in saved["steps"] if step["status"] == "completed"}
            review_ids = {
                review["id"]
                for review in saved["supervisor_reviews"]
                if review.get("id") and review.get("attempt_status") != "not_dispatched"
            }
            self.assertEqual(len(role_ids), 6)
            counted = role_ids | review_ids | {attempt["request_id"]}
            self.assertEqual(saved["calls_used"], len(counted))
            self.assertTrue(counted <= by_call.keys())
            self.assertEqual(
                [item["call_id"] for item in calls if item.get("purpose") == "obligation_curation"],
                [attempt["request_id"]],
            )
            self.assertEqual(
                saved["tokens_used"],
                sum(
                    item["input_tokens"] + item["output_tokens"]
                    for item in calls
                    if item["status"] == "settled"
                ),
            )
            from sigma import session_observability as obs

            inventory, gap = obs.attempts(saved, include_auxiliary=True)
            self.assertTrue(obs.inventory_complete(saved, inventory, gap, include_auxiliary=True))
            self.assertEqual(gap, 0)
            projected = next(row for row in inventory if row.get("id") == attempt["request_id"])
            self.assertEqual(projected["role"], "obligation_curation")
            self.assertEqual(projected["attempt_status"], expected_attempt)
            self.assertEqual(obs.receipt_state(projected), "uncertain")
            purpose = obs.purpose_observation(saved, inventory)
            self.assertTrue(purpose["ledger_reconciled"], purpose)
            auxiliary = purpose["by_purpose"]["obligation_curation"]
            self.assertEqual(auxiliary["ledger_status_counts"], {expected_reservation: 1})
            self.assertEqual(auxiliary["receipt_counts"], {"uncertain": 1})
            self.assertEqual(
                auxiliary["known_settled_input_tokens"],
                reservation["input_tokens"] if expected_attempt == "settled" else 0,
            )
            self.assertEqual(
                auxiliary["known_held_cost_bound_usd"],
                reservation["cost_bound_usd"] if expected_attempt == "unknown" else 0,
            )
            self.assertEqual(
                sum(
                    bucket["known_settled_input_tokens"] + bucket["known_settled_output_tokens"]
                    for bucket in purpose["by_purpose"].values()
                ),
                saved["tokens_used"],
            )
            # Reconcile actual public diagnostics, not only internal helpers,
            # against all settled and held authoritative hard-budget amounts.
            public = research_sessions.get_session(str(path), saved["id"])
            accounting = public["outcome"]["metrics"]["observability"]["purpose_accounting"]
            self.assertTrue(accounting["ledger_reconciled"], accounting)
            buckets = accounting["by_purpose"].values()
            authoritative = totals(saved["hard_budget_ledger"])
            for token_kind in ("input", "output"):
                self.assertEqual(
                    sum(
                        bucket[f"known_settled_{token_kind}_tokens"]
                        + bucket[f"known_held_{token_kind}_tokens"]
                        for bucket in buckets
                    ),
                    authoritative[f"{token_kind}_tokens_used_or_reserved"],
                )
            self.assertAlmostEqual(
                sum(
                    bucket["known_settled_cost_bound_usd"] + bucket["known_held_cost_bound_usd"]
                    for bucket in buckets
                ),
                authoritative["cost_usd_used_or_reserved"],
                places=8,
            )
            self.assertEqual(accounting["by_purpose"]["obligation_curation"], auxiliary)
            self.assertEqual(public["calls_used"], saved["calls_used"])
            self.assertEqual(public["tokens_used"], saved["tokens_used"])
            for invalid in (
                {"purpose": "research"},
                {"role": "supervisor"},
                {"request_id": None},
            ):
                contradictory = deepcopy(saved)
                contradictory["obligation_curation_attempts"][0].update(invalid)
                rows, gap = obs.attempts(contradictory, include_auxiliary=True)
                self.assertFalse(
                    obs.inventory_complete(contradictory, rows, gap, include_auxiliary=True)
                )
                self.assertFalse(obs.purpose_observation(contradictory, rows)["ledger_reconciled"])
            contradictory = deepcopy(saved)
            changed = next(
                item
                for item in contradictory["hard_budget_ledger"]["calls"]
                if item["call_id"] == attempt["request_id"]
            )
            if expected_attempt == "settled":
                changed["input_tokens"] += 1
            else:
                changed["status"] = "settled"
                changed["input_tokens"] = 1
                changed["output_tokens"] = 1
            rows, _ = obs.attempts(contradictory, include_auxiliary=True)
            self.assertFalse(obs.purpose_observation(contradictory, rows)["ledger_reconciled"])
            if expected_attempt == "unknown":
                self.assertEqual(saved["token_usage_status"], "partial")
                self.assertNotIn("input_tokens", reservation)
                self.assertNotIn("output_tokens", reservation)
            first = next(context for role, context in requests if role == "investigator")
            second = next(
                context
                for role, context in requests
                if role == "investigator" and context["cycle"] == 2
            )
            self.assertNotIn("o00", {item["obligation_id"] for item in first["obligation_ledger"]})
            second_ids = {item["obligation_id"] for item in second["obligation_ledger"]}
            self.assertEqual("o00" in second_ids, scenario == "valid")
            if legacy_resume:
                manifest = second["context_manifest"]["obligation_attention"]
                self.assertEqual(manifest["version"], "attention-v1")
                self.assertNotIn("reason_counts", manifest)
            self.assertEqual(
                second["context_manifest"]["obligation_attention"]["curation_source"],
                "validated_auxiliary" if scenario == "valid" else "deterministic_fallback",
            )

    async def test_attention_opt_in_changes_actual_wire_not_frozen_scientific_history(self):
        async with AsyncExitStack() as fixture_log_stack:
            directory = fixture_log_stack.enter_context(TemporaryDirectory())
            fixture_log_stack.push_async_callback(asyncio.to_thread, session_log.flush)
            counts = {}
            for version in ("legacy-v1", "attention-v1"):
                path = Path(directory) / f"{version}.sigma"
                view, strategy, credential, config = await setup(path)
                ledger = [
                    row(
                        f"o{n}",
                        strategy_id=strategy.id,
                        text=(
                            "Check whether x is finite"
                            if n == 5
                            else "Verify whether x is finite"
                            if n == 6
                            else f"Research requirement o{n}"
                        ),
                        source_refs=[
                            {
                                "project_id": view.project.id,
                                "strategy_id": strategy.id,
                                "artifact_id": f"source-{n}",
                            }
                        ],
                        kind="administrative" if n == 1 else "substantive",
                        importance={
                            "level": (
                                "nonblocking_followup"
                                if n == 1
                                else "objective_blocking"
                                if n == 2
                                else "undetermined"
                            )
                        },
                    )
                    for n in range(1, 7)
                ]
                requests = []

                async def handler(request, requests=requests):
                    payload = json.loads(request.content)
                    role = payload["text"]["format"]["name"].removeprefix("research_")
                    context = decode_context(payload["input"])
                    requests.append((role, context))
                    output = investigation(1) if role == "investigator" else skeptic(1)
                    return httpx.Response(200, json=provider_response(output))

                with (
                    patch.dict(
                        os.environ,
                        {
                            "SIGMA_OBLIGATION_ATTENTION": version,
                            "SIGMA_OBLIGATION_ATTENTION_LIMIT": "3",
                            "SIGMA_RESEARCH_ITERATION_POLICY": "legacy-v1",
                        },
                    ),
                    patch.object(
                        research_sessions, "auth_context", new=AsyncMock(return_value=credential)
                    ),
                    patch.object(
                        research_sessions, "configuration", new=AsyncMock(return_value=config)
                    ),
                    patch.object(
                        research_sessions,
                        "_prior_session_obligations_index",
                        return_value=(ledger, 0, [], {}, {}, {}),
                    ),
                    patch(
                        "sigma.research_sessions.httpx.AsyncClient",
                        side_effect=lambda **kwargs: REAL_CLIENT(
                            transport=httpx.MockTransport(handler), **kwargs
                        ),
                    ),
                    patch.object(
                        chat,
                        "respond",
                        new=AsyncMock(
                            return_value={"usage": {"input_tokens": 7, "output_tokens": 2}}
                        ),
                    ),
                    patch.object(chat, "_response_text", return_value=SUPERVISOR_RESPONSE),
                    patch.object(research_sessions, "execution_capabilities", return_value=[]),
                ):
                    session = await research_sessions.start_session(
                        str(path),
                        strategy.id,
                        str(uuid4()),
                        view.project.id,
                        credential["identity"],
                        session_settings={"turn_limit": 1, "supervisor_mode": "none"},
                    )
                    await wait_for(path, session["id"])
                    saved = research_sessions._read(str(path), session["id"])
                self.assertEqual(saved["status"], "ended")
                self.assertEqual(saved["prior_session_obligations"], ledger)
                self.assertEqual(len(requests), 2)
                context = requests[0][1]
                ids = [item["obligation_id"] for item in context["obligation_ledger"]]
                counts[version] = len(ids)
                self.assertIn("o2", ids)
                self.assertEqual(len(ids), len(set(ids)))
                if version == "attention-v1":
                    self.assertNotIn("o1", ids)
                    self.assertNotIn("o6", ids)
                    self.assertIn("o5", ids)
                    self.assertNotIn("outstanding_obligations", context)
                    checkpoint = saved["steps"][0]["provider_input_audit"][
                        "obligation_curation_checkpoint"
                    ]
                    self.assertEqual(checkpoint["groups"][0]["canonical_id"], "o5")
                    self.assertEqual(checkpoint["groups"][0]["alias_ids"], ["o6"])
                    self.assertEqual(
                        context["context_manifest"]["obligation_attention"]["alias_count"], 1
                    )
                    self.assertEqual(context["obligation_ledger_omitted_count"], 3)
                    self.assertEqual(saved["obligation_attention"]["active_limit"], 3)
                    self.assertEqual(
                        context["context_manifest"]["obligation_attention"]["deprioritized_count"],
                        1,
                    )
            self.assertEqual(counts, {"legacy-v1": 6, "attention-v1": 3})

    async def test_hidden_originals_survive_real_closure_and_paper_snapshot(self):
        # Separate small acceptance fixture: independent of the large manifest gate.
        # Each case has a real saved observation and uses the actual role transport,
        # not a mocked authoritative ledger or a call to a validation helper alone.
        notes = [
            "Prove that x is positive",
            "Prove that 0 < x",
            "Format the bibliography for optional cleanup",
        ]
        for scenario in ("valid", "hidden_alias", "archived"):
            async with AsyncExitStack() as fixture_log_stack:
                fixture_log_stack.enter_context(self.subTest(scenario=scenario))
                directory = fixture_log_stack.enter_context(TemporaryDirectory())
                fixture_log_stack.push_async_callback(asyncio.to_thread, session_log.flush)
                path = Path(directory) / "closure.sigma"
                view, strategy, credential, config = await setup(path)
                prior_id = str(uuid4())
                source_id = str(uuid4())
                now = datetime(2026, 1, 1, tzinfo=UTC).isoformat()
                history = {
                    "id": prior_id,
                    "project_id": view.project.id,
                    "project_path": str(path.resolve()),
                    "session_number": 1,
                    "status": "ended",
                    "strategy_id": strategy.id,
                    "strategy_title": strategy.title,
                    "created_at": now,
                    "updated_at": now,
                    "model": config["model"],
                    "reasoning_effort": config["reasoning_effort"],
                    "mode": "api_key",
                    "steps": [],
                    "outcome": {},
                    "artifacts": [
                        {
                            "id": source_id,
                            "session_id": prior_id,
                            "project_id": view.project.id,
                            "strategy_id": strategy.id,
                            "strategy_title": strategy.title,
                            "sequence": 1,
                            "created_at": now,
                            "claim_or_question": "Prove positivity for the fixed x=2.",
                            "method": "Record three separate open requirements.",
                            "evidence_status": "unverified",
                            "assumptions": ["x is real", "x = 2"],
                            "open_obligations": notes,
                            "objective_review": {
                                "obligation_impacts": [
                                    {
                                        "text": notes[2],
                                        "impact": "nonblocking_followup",
                                        "rationale": "Formatting is not a scientific premise.",
                                    }
                                ]
                            },
                        }
                    ],
                }
                prior_path = path / "research-sessions" / f"{prior_id}.json"
                prior_path.parent.mkdir(parents=True, exist_ok=True)
                prior_path.write_text(json.dumps(history))
                originals, omitted, *_ = research_sessions._prior_session_obligations_index(
                    str(path), str(uuid4()), [strategy.id], attention_snapshot=True
                )
                self.assertEqual((len(originals), omitted), (3, 0))
                by_text = {item["text"]: item["obligation_id"] for item in originals}
                aliases = restore_aliases(
                    originals, deterministic_curation(originals, policy_version=ATTENTION_V2)
                )
                self.assertEqual(len(aliases), 1)
                alias, canonical = next(iter(aliases.items()))
                archived = by_text[notes[2]]
                target = {
                    "valid": canonical,
                    "hidden_alias": alias,
                    "archived": archived,
                }[scenario]
                sent = []

                async def handler(request, target=target, sent=sent):
                    payload = json.loads(request.content)
                    role = payload["text"]["format"]["name"].removeprefix("research_")
                    context = decode_context(payload["input"])
                    sent.append((role, context))
                    if role == "investigator":
                        output = investigation(1)
                        output.update(
                            claim="The fixed real number x=2 is strictly positive.",
                            method="Substitute x=2 and compare 2 with zero.",
                            assumptions=["x is real", "x = 2"],
                            reasoning_steps=[
                                {
                                    "title": "Positive fixed real number",
                                    "argument": "By x=2 and 2>0 in the real order, x>0.",
                                    "epistemic_status": "deduction",
                                    "basis_artifact_ids": [],
                                }
                            ],
                            open_obligations=[],
                        )
                    else:
                        output = skeptic(1)
                        output["obligation_reviews"] = [
                            {
                                "obligation_id": target,
                                "status": "addressed",
                                "basis_artifact_ids": [],
                                "basis_step_ids": [context["investigator_step_id"]],
                                "rationale": "The supplied exact substitution argument proves positivity.",
                            }
                        ]
                    return httpx.Response(200, json=provider_response(output))

                with (
                    patch.dict(
                        os.environ,
                        {
                            "SIGMA_OBLIGATION_ATTENTION": ATTENTION_V2,
                            "SIGMA_OBLIGATION_ATTENTION_LIMIT": "3",
                            "SIGMA_OBLIGATION_MODEL_CURATION": "false",
                            "SIGMA_RESEARCH_ITERATION_POLICY": "legacy-v1",
                        },
                    ),
                    patch.object(
                        research_sessions, "auth_context", new=AsyncMock(return_value=credential)
                    ),
                    patch.object(
                        research_sessions, "configuration", new=AsyncMock(return_value=config)
                    ),
                    patch(
                        "sigma.research_sessions.httpx.AsyncClient",
                        side_effect=lambda **kwargs: REAL_CLIENT(
                            transport=httpx.MockTransport(handler), **kwargs
                        ),
                    ),
                    patch.object(
                        chat,
                        "respond",
                        new=AsyncMock(
                            return_value={"usage": {"input_tokens": 7, "output_tokens": 2}}
                        ),
                    ),
                    patch.object(chat, "_response_text", return_value=SUPERVISOR_RESPONSE),
                    patch.object(research_sessions, "execution_capabilities", return_value=[]),
                ):
                    session = await research_sessions.start_session(
                        str(path),
                        strategy.id,
                        str(uuid4()),
                        view.project.id,
                        credential["identity"],
                        session_settings={"turn_limit": 1, "supervisor_mode": "none"},
                    )
                    await wait_for(path, session["id"])
                saved = research_sessions._read(str(path), session["id"])
                skeptic_context = next(context for role, context in sent if role == "skeptic")
                supplied = {item["obligation_id"] for item in skeptic_context["obligation_ledger"]}
                self.assertIn(canonical, supplied)
                self.assertFalse({alias, archived} & supplied)
                actual = research_sessions.project_obligation_ledger(str(path))["obligations"]
                actual_by_id = {item["obligation_id"]: item for item in actual}
                self.assertEqual(actual_by_id[alias]["status"], "unresolved")
                self.assertEqual(actual_by_id[archived]["status"], "unresolved")
                if scenario == "valid":
                    self.assertEqual(saved["status"], "ended", saved.get("message"))
                    self.assertEqual(skeptic_context["strategy"]["id"], strategy.id)
                    self.assertNotIn("strategy_id", skeptic_context)
                    self.assertEqual(actual_by_id[canonical]["status"], "addressed")
                    self.assertEqual(
                        actual_by_id[canonical]["justification_status"], "accepted_exact_wire"
                    )
                else:
                    self.assertEqual(actual_by_id[canonical]["status"], "unresolved")
                    self.assertNotIn(
                        target,
                        {
                            review["obligation_id"]
                            for step in saved["steps"]
                            if step.get("status") == "completed" and step.get("role") == "skeptic"
                            for review in step.get("output", {}).get("obligation_reviews", [])
                        },
                    )
                    self.assertEqual(saved["status"], "ended", saved.get("message"))
                    self.assertTrue(
                        any(
                            step.get("role") == "skeptic"
                            and step.get("status") == "completed"
                            and step.get("output", {}).get("ignored_obligation_review_count") == 1
                            for step in saved["steps"]
                        )
                    )
                package, _ = papers._snapshot(str(path))
                draft = papers.PaperDraft.model_construct(open_obligations=[])
                reconciliation = papers._reconcile_obligations(draft, package)
                found = {item["text"]: item for item in reconciliation}
                for identifier in (alias, archived):
                    original = actual_by_id[identifier]
                    item = found[original["text"]]
                    self.assertEqual(item["status"], "Not listed by author; not presumed resolved")
                    self.assertIn(
                        f"artifact:{prior_id}:{source_id}:open_obligations", item["source_refs"]
                    )

    async def test_onp_shaped_history_semantic_curation_actual_wire_and_import(self):
        # Synthetic obligations, not a reconstruction of the ONP experiment.
        # Exercise admission from saved artifacts rather than mocking the ledger.
        pairs = [(f"Prove that x is greater than {n}", f"Prove that {n} < x") for n in range(1, 17)]
        critical = [f"Format the bibliography for required caveat {n}" for n in range(4)]
        cleanup = [f"Format the bibliography for optional cleanup {n}" for n in range(20)]
        distinct = [f"Prove that labeled bound R{n} holds" for n in range(131)]
        new_distinct = [f"Prove that x is at most {n}" for n in range(1, 13)]
        retained = distinct + critical + [left for left, _ in pairs]
        added = [right for _, right in pairs] + cleanup + new_distinct
        self.assertEqual((len(retained), len(added)), (151, 48))
        measurements = {}
        compacted_audits = 0
        async with AsyncExitStack() as fixture_log_stack:
            directory = fixture_log_stack.enter_context(TemporaryDirectory())
            fixture_log_stack.push_async_callback(asyncio.to_thread, session_log.flush)
            for arm, treatment, active_limit in (
                ("control48", False, 48),
                ("curated48", True, 48),
                ("control80", False, 80),
            ):
                path = Path(directory) / f"history-{arm}.sigma"
                view, strategy, credential, config = await setup(path)
                session_id = str(uuid4())
                origin = datetime(2026, 1, 1, tzinfo=UTC)
                history = {
                    "id": session_id,
                    "project_id": view.project.id,
                    "project_path": str(path.resolve()),
                    "session_number": 1,
                    "status": "ended",
                    "strategy_id": strategy.id,
                    "strategy_title": strategy.title,
                    "created_at": origin.isoformat(),
                    "updated_at": (origin + timedelta(days=1)).isoformat(),
                    "model": config["model"],
                    "reasoning_effort": config["reasoning_effort"],
                    "mode": "api_key",
                    "steps": [],
                    "artifacts": [],
                    "outcome": {},
                }
                history_path = path / "research-sessions" / f"{session_id}.json"
                history_path.parent.mkdir(parents=True, exist_ok=True)

                def append_observations(notes, history=history, origin=origin):
                    for offset in range(0, len(notes), 12):
                        batch = notes[offset : offset + 12]
                        sequence = len(history["artifacts"]) + 1
                        history["artifacts"].append(
                            {
                                "id": str(uuid4()),
                                "session_id": history["id"],
                                "project_id": history["project_id"],
                                "strategy_id": history["strategy_id"],
                                "strategy_title": history["strategy_title"],
                                "sequence": sequence,
                                "created_at": (origin + timedelta(minutes=sequence)).isoformat(),
                                "claim_or_question": "Synthetic open requirements, not a proof.",
                                "method": "Record the supplied fixture requirements.",
                                "evidence_status": "unverified",
                                "assumptions": ["x is real"],
                                "open_obligations": batch,
                                "objective_review": {
                                    "obligation_impacts": [
                                        {
                                            "text": note,
                                            "impact": (
                                                "objective_blocking"
                                                if note in critical
                                                else "nonblocking_followup"
                                            ),
                                            "rationale": "Explicit synthetic impact label.",
                                        }
                                        for note in batch
                                        if note in critical or note in cleanup
                                    ]
                                },
                            }
                        )

                append_observations(retained)
                history_path.write_text(json.dumps(history))
                first = research_sessions.project_obligation_ledger(str(path))
                self.assertEqual(len(first["obligations"]), 151)
                append_observations(added)
                history_path.write_text(json.dumps(history))
                original_bytes = history_path.read_bytes()
                frozen, omitted, *_ = research_sessions._prior_session_obligations_index(
                    str(path), str(uuid4()), [strategy.id], attention_snapshot=True
                )
                self.assertEqual((len(frozen), omitted), (199, 0))
                # Admission allocates stable IDs. Read the authoritative rows after allocation.
                before = research_sessions.project_obligation_ledger(str(path))
                original_rows = before["obligations"]
                self.assertEqual(len(original_rows), 199)
                self.assertEqual({item["status"] for item in original_rows}, {"unresolved"})
                by_text = {item["text"]: item for item in frozen}
                expected = {}
                for left, right in pairs:
                    a, b = sorted((by_text[left]["obligation_id"], by_text[right]["obligation_id"]))
                    expected[b] = a
                planned = deterministic_curation(frozen, policy_version=ATTENTION_V2)
                self.assertEqual(restore_aliases(frozen, planned), expected)
                if treatment:
                    payload = json.loads(project_transfer.export_project(path))
                    imported = Path(directory) / "imported.sigma"
                    project_transfer.import_project(payload, imported)
                    imported_rows = research_sessions.project_obligation_ledger(str(imported))[
                        "obligations"
                    ]
                    self.assertEqual(len(imported_rows), 199)
                    imported_by_id = {item["obligation_id"]: item for item in imported_rows}
                    imported_view = research_sessions.list_sessions(str(imported))
                    imported_history = next(
                        item for item in imported_view if item["session_number"] == 1
                    )
                    for original in original_rows:
                        copied = imported_by_id[original["obligation_id"]]
                        for field in (
                            "text",
                            "status",
                            "scope_assumptions",
                            "depends_on",
                            "basis_artifact_ids",
                            "basis_step_ids",
                            "source_artifact_ids",
                        ):
                            self.assertEqual(copied.get(field), original.get(field), field)
                        self.assertEqual(
                            copied["source_refs"],
                            [
                                {
                                    **source,
                                    "project_id": imported_history["project_id"],
                                    "session_id": imported_history["id"],
                                }
                                for source in original["source_refs"]
                            ],
                        )
                    self.assertEqual(
                        {item["text"]: item["status"] for item in imported_rows},
                        {item["text"]: item["status"] for item in original_rows},
                    )
                    imported_frozen, missing, *_ = (
                        research_sessions._prior_session_obligations_index(
                            str(imported), str(uuid4()), [strategy.id], attention_snapshot=True
                        )
                    )
                    self.assertEqual(missing, 0)
                    self.assertEqual(
                        restore_aliases(
                            imported_frozen,
                            deterministic_curation(imported_frozen, policy_version=ATTENTION_V2),
                        ),
                        expected,
                    )
                    with self.assertRaises(ValueError):
                        restore_aliases(imported_frozen, planned)
                requests = []

                async def handler(request, requests=requests):
                    payload = json.loads(request.content)
                    role = payload["text"]["format"]["name"].removeprefix("research_")
                    context = decode_context(payload["input"])
                    requests.append((role, context, bytes(request.content)))
                    output = investigation(1) if role == "investigator" else skeptic(1)
                    return httpx.Response(200, json=provider_response(output))

                def uncurated(rows, *, policy_version=ATTENTION_V2):
                    return validate_curation(
                        rows,
                        {"base_revision": ledger_revision(rows), "operations": []},
                        policy_version=policy_version,
                    )

                with (
                    patch.dict(
                        os.environ,
                        {
                            "SIGMA_OBLIGATION_ATTENTION": ATTENTION_V2,
                            "SIGMA_OBLIGATION_ATTENTION_LIMIT": str(active_limit),
                            "SIGMA_OBLIGATION_MODEL_CURATION": "false",
                            "SIGMA_RESEARCH_ITERATION_POLICY": "legacy-v1",
                        },
                    ),
                    patch.object(
                        research_sessions,
                        "deterministic_curation",
                        side_effect=deterministic_curation if treatment else uncurated,
                    ),
                    patch.object(
                        research_sessions, "auth_context", new=AsyncMock(return_value=credential)
                    ),
                    patch.object(
                        research_sessions, "configuration", new=AsyncMock(return_value=config)
                    ),
                    patch(
                        "sigma.research_sessions.httpx.AsyncClient",
                        side_effect=lambda **kwargs: REAL_CLIENT(
                            transport=httpx.MockTransport(handler), **kwargs
                        ),
                    ),
                    patch.object(
                        chat,
                        "respond",
                        new=AsyncMock(
                            return_value={"usage": {"input_tokens": 7, "output_tokens": 2}}
                        ),
                    ),
                    patch.object(chat, "_response_text", return_value=SUPERVISOR_RESPONSE),
                    patch.object(research_sessions, "execution_capabilities", return_value=[]),
                ):
                    session = await research_sessions.start_session(
                        str(path),
                        strategy.id,
                        str(uuid4()),
                        view.project.id,
                        credential["identity"],
                        session_settings={"turn_limit": 1, "supervisor_mode": "none"},
                    )
                    await wait_for(path, session["id"])
                    saved = research_sessions._read(str(path), session["id"])
                self.assertEqual(
                    saved["status"],
                    "ended",
                    (treatment, saved.get("message"), saved.get("strategy_runs"), len(requests)),
                )
                self.assertEqual(len(requests), 2)
                for step, (_, sent_context, _) in zip(saved["steps"], requests, strict=True):
                    step_audit = step["provider_input_audit"]
                    originals = step_audit["evidence_provenance"][
                        "historical_omission_metadata"
                    ].get("attention_manifest_original", {})
                    manifest = sent_context["context_manifest"]
                    for location, values in originals.items():
                        owner = manifest
                        parts = location.split(".")
                        field = parts[-1]
                        if location.startswith("final_evidence_selection."):
                            owner = manifest[parts[0]][parts[1]][parts[2]]
                            field = "ids"
                        elif len(parts) > 1:
                            owner = manifest[parts[0]]
                            if location == "targeted_prior_findings.ids":
                                field = "attention_omitted_ids"
                        digest_key = f"{field}_original_sha256"
                        if digest_key not in owner:
                            continue
                        self.assertEqual(
                            owner[digest_key],
                            hashlib.sha256(
                                json.dumps(values, ensure_ascii=False, sort_keys=True).encode(
                                    "utf-8"
                                )
                            ).hexdigest(),
                        )
                        self.assertEqual(owner[field], values[: len(owner[field])])
                        self.assertEqual(
                            len(values), len(owner[field]) + owner[f"{field}_not_listed_count"]
                        )
                        compacted_audits += 1
                    if originals:
                        exported = project_transfer.decode_bundle(
                            json.loads(project_transfer.export_project(path))
                        )
                        exported_session = json.loads(
                            exported[f"research-sessions/{session['id']}.json"]
                        )
                        exported_step = next(
                            item for item in exported_session["steps"] if item["id"] == step["id"]
                        )
                        self.assertEqual(
                            exported_step["provider_input_audit"]["evidence_provenance"][
                                "historical_omission_metadata"
                            ]["attention_manifest_original"],
                            originals,
                        )
                self.assertEqual(len(saved["prior_session_obligations"]), 199)
                self.assertEqual(history_path.read_bytes(), original_bytes)
                role, context, wire = requests[0]
                self.assertEqual(role, "investigator")
                rows = context["obligation_ledger"]
                ids = {item["obligation_id"] for item in rows}
                self.assertEqual(len(ids), len(rows))
                critical_ids = {by_text[note]["obligation_id"] for note in critical}
                self.assertTrue(critical_ids <= ids)
                self.assertFalse({by_text[note]["obligation_id"] for note in cleanup} & ids)
                canonical_coverage = len(
                    {expected.get(identifier, identifier) for identifier in ids}
                )
                obligation_bytes = len(
                    json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                )
                measurements[arm] = (len(ids), len(wire), canonical_coverage, obligation_bytes)
                self.assertLessEqual(len(wire), research_sessions._agent_wire_guard_bytes(saved))
                audit = saved["steps"][0]["provider_input_audit"]
                self.assertEqual(audit["request_body_bytes"], len(wire))
                attention_wire = audit["obligation_attention_wire"]
                self.assertEqual(attention_wire["wire_count"], len(rows))
                self.assertEqual(attention_wire["request_body_bytes"], len(wire))
                self.assertEqual(
                    attention_wire["wire_obligation_bytes"],
                    len(
                        json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                    ),
                )
                if treatment:
                    manifest = context["context_manifest"]["obligation_attention"]
                    self.assertEqual(manifest["alias_count"], 16)
                    self.assertEqual(manifest["deprioritized_count"], 20)
                    self.assertLessEqual(len(ids), 48)
                    self.assertFalse(set(expected) & ids)
                    self.assertTrue(set(expected.values()) <= ids)
                    self.assertNotIn("outstanding_obligations", context)
                    self.assertEqual(
                        manifest["reason_counts"]["explicit_nonblocking_administration"], 20
                    )
                    # Exact actual Skeptic context, not the authoritative hidden ledger.
                    skeptic_context = requests[1][1]
                    supplied = {
                        row["obligation_id"] for row in skeptic_context["obligation_ledger"]
                    }
                    basis = skeptic_context["investigator_step_id"]
                    omitted_ids = set(expected) | {
                        by_text[note]["obligation_id"] for note in cleanup
                    }
                    self.assertFalse(omitted_ids & supplied)
                    review = {
                        "status": "addressed",
                        "rationale": "A saved investigator step is supplied as the declared basis.",
                        "basis_artifact_ids": [],
                        "basis_step_ids": [basis],
                    }
                    for hidden in sorted(omitted_ids):
                        with self.assertRaisesRegex(ProjectError, "not supplied"):
                            research_sessions._validate_obligation_review_basis(
                                skeptic_context, {**review, "obligation_id": hidden}
                            )
                    research_sessions._validate_obligation_review_basis(
                        skeptic_context, {**review, "obligation_id": min(supplied)}
                    )
                    self.assertEqual(
                        restore_aliases(
                            saved["prior_session_obligations"],
                            audit["obligation_curation_checkpoint"],
                        ),
                        expected,
                    )
                after = research_sessions.project_obligation_ledger(str(path))["obligations"]
                after_by_id = {item["obligation_id"]: item for item in after}
                for original in original_rows:
                    self.assertEqual(
                        after_by_id[original["obligation_id"]]["status"], original["status"]
                    )
                    self.assertEqual(
                        after_by_id[original["obligation_id"]]["text"], original["text"]
                    )
            self.assertGreater(compacted_audits, 0)
            self.assertGreater(measurements["curated48"][2], measurements["control48"][2])
            self.assertLess(measurements["curated48"][0], measurements["control80"][0])
            # The bounded outer envelope can pack different optional source excerpts.
            # Compare the obligation representation itself, and retain the exact
            # whole-body measurement and hard guard independently for each arm.
            self.assertLess(measurements["curated48"][3], measurements["control80"][3])
            print(f"ONP-shaped offline wire counts/bytes: {measurements}")


if __name__ == "__main__":
    unittest.main()
