"""Combined bounded-arm acceptance fixture, using the production worker and HTTP wire.

The admission adapter is supplied by the production bounded-arm test once its
public entrypoint is available. The fixture never creates a registry claim or
manufactures a positive admission by editing a saved record.
"""

from __future__ import annotations

import asyncio
import json
import os
import unittest
from collections.abc import Awaitable, Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import httpx
from bounded_arm_curation_fixture import (
    CURATION_ENVIRONMENT,
    assert_curation_configuration,
    assert_curation_known_overrun,
    pressure_transport,
)
from bounded_arm_external_fixture import ExternalGuardProbe
from bounded_arm_relocation_fixture import (
    assert_initial_question_drift_denied,
    assert_relocated_arm_denied,
)
from bounded_arm_reread_fixture import assert_registered_guard_reread_denials
from provider_replay import ReplayMismatch, deny_network, request_digest, synthetic_transport
from research_sessions_part1 import investigation, provider_response, setup, skeptic, wait_for
from test_research_iteration_contracts import SUPERVISOR_RESPONSE

from sigma import (
    chatgpt_auth,
    global_research_settings,
    project_types,
    rq_benchmarks,
    rq_public_pilot,
    rq_public_pilot_registry,
)
from sigma import research_sessions as sessions
from sigma import rq_bounded_admission as admission
from sigma.projects import ProjectError, create_strategy, initialize_project
from sigma.research_budget import totals
from sigma.rq_architecture_profiles import profiles
from sigma.rq_case_oracles import public_cases
from sigma.rq_matched_review import (
    bind_registered_fixture_review,
    make_registered_fixture_packet,
    ordered_packets,
)
from sigma.rq_matched_runs import bind_registered_run

Record = dict[str, Any]
Reader = Callable[[], Record]
Validator = Callable[[Record], Mapping[str, Any]]


@dataclass(frozen=True, slots=True)
class ObservedWire:
    call_id: str
    purpose: str
    digest: str
    body_bytes: int
    cap: int
    input_tokens: int
    output_tokens: int


@dataclass(slots=True)
class BoundedWireFixture:
    """Inspect persisted reservations at the actual mock HTTP transport."""

    read: Reader
    validate: Validator
    overrun_purpose: str | None = None
    external_probe: ExternalGuardProbe | None = None
    observations: list[ObservedWire] = field(default_factory=list)

    def _require(self, condition: bool, detail: str) -> None:
        if not condition:
            raise ReplayMismatch(detail)

    def _observe(self, request: httpx.Request) -> tuple[ObservedWire, Record]:
        digest = request_digest(request)
        payload = json.loads(request.content)
        record = self.read()
        marker = self.validate(record)
        ledger = record["hard_budget_ledger"]
        cap = payload.get("max_output_tokens")
        name = (payload.get("text") or {}).get("format", {}).get("name")
        purposes = {
            "research_investigator": "investigator",
            "research_skeptic": "skeptic",
            "administrative_obligation_curation": "obligation_curation",
            None: "supervisor",
        }
        self._require(name in purposes, "Unexpected bounded-arm provider route")
        purpose = purposes[name]
        self._require(
            ledger.get("strict_output_cap") is True
            and not ledger.get("strict_integrity_error")
            and not ledger.get("blocked_reason"),
            "Transport reached after a budget fence",
        )
        self._require(
            payload.get("model") == marker["model"]
            and payload.get("reasoning", {}).get("effort") == marker["reasoning_effort"]
            and type(cap) is int
            and 1 <= cap <= marker["limits"]["output_tokens_per_call"],
            "Actual wire disagrees with frozen model, effort or output ceiling",
        )
        used = {item.call_id for item in self.observations}
        rows = [
            row
            for row in ledger["calls"]
            if row["status"] == "reserved"
            and row["call_id"] not in used
            and row.get("request_body_bytes") == len(request.content)
            and row.get("output_token_reservation") == cap
        ]
        expected_purpose = "role" if purpose in ("investigator", "skeptic") else purpose
        rows = [
            row
            for row in rows
            if row.get("request_body_sha256") == digest and row.get("purpose") == expected_purpose
        ]
        self._require(len(rows) == 1, "No unique persisted exact-wire reservation")
        row = rows[0]
        limits = marker["limits"]
        minimum_cost = (
            row["input_token_bound"] * limits["input_price_per_million"]
            + cap * limits["output_price_per_million"]
        ) / 1_000_000
        self._require(
            row["input_token_bound"] >= len(request.content)
            and row["cost_bound_usd"] >= minimum_cost,
            "Underheld request reservation",
        )
        used_or_held = totals(ledger)
        self._require(
            used_or_held["calls_including_unknown"] <= limits["call_limit"]
            and used_or_held["input_tokens_used_or_reserved"] <= limits["input_token_limit"]
            and used_or_held["cost_usd_used_or_reserved"] <= limits["cost_limit_usd"],
            "Authoritative aggregate reservation exceeds declared arm limits",
        )
        if "total_output_token_limit" in limits:
            self._require(
                used_or_held["output_tokens_used_or_reserved"]
                <= limits["total_output_token_limit"],
                "Authoritative aggregate output reservation exceeds declared ceiling",
            )
        output_tokens = cap + 1 if purpose == self.overrun_purpose else min(5, cap)
        observation = ObservedWire(
            row["call_id"], purpose, digest, len(request.content), cap, 10, output_tokens
        )
        self.observations.append(observation)
        return observation, payload

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        observation, payload = self._observe(request)
        purpose = observation.purpose
        if purpose == "supervisor":
            record = self.read()
            if record.get("problem") and record.get("desired_outcomes"):
                content = payload["input"][0]["content"]
                self._require(
                    f"Frozen Research Subject:\n{record['problem']}" in content
                    and f"Frozen Desired Outcomes:\n{record['desired_outcomes']}" in content,
                    "Frozen Supervisor subject or outcomes absent from exact wire",
                )
            raw = {
                "status": "completed",
                "model": payload["model"],
                "output_text": SUPERVISOR_RESPONSE,
            }
        else:
            context = payload["input"]
            if isinstance(context, list):
                context = context[0]["content"]
            context = json.loads(context)
            if purpose == "obligation_curation":
                output = {
                    "base_revision": context["base_revision"],
                    "groups": [],
                    "attention": [],
                }
            else:
                cycle = context["cycle"]
                output = investigation(cycle) if purpose == "investigator" else skeptic(cycle)
                if "adaptive_iteration" in context:
                    output["next_opportunities"] = []
                    if purpose == "skeptic":
                        output["prior_opportunity_outcome"] = None
                if "context_retrieval_results" in context:
                    output["context_requests"] = []
                if self.external_probe is not None:
                    self.external_probe.assert_wire(context)
                    if purpose == "investigator":
                        self.external_probe.request_external_work(output)
            raw = provider_response(output)
        raw["model"] = payload["model"]
        raw["usage"] = {
            "input_tokens": observation.input_tokens,
            "output_tokens": observation.output_tokens,
        }
        return httpx.Response(200, json=raw)

    def assert_accounted(self, expected: set[str], *, overrun: bool = False) -> None:
        """Require actual purposes and actual charge, not merely an ended status."""
        record = self.read()
        ledger = record["hard_budget_ledger"]
        assert expected <= {item.purpose for item in self.observations}
        assert len({item.call_id for item in self.observations}) == len(self.observations)
        rows = {item["call_id"]: item for item in ledger["calls"]}
        for item in self.observations:
            row = rows[item.call_id]
            assert row["status"] == "settled"
            assert row["input_tokens"] == item.input_tokens
            assert row["output_tokens"] == item.output_tokens
            assert row["request_body_bytes"] == item.body_bytes
            assert row["output_token_reservation"] == item.cap
            minimum_cost = (
                item.input_tokens * ledger["input_price_per_million"]
                + item.output_tokens * ledger["output_price_per_million"]
            ) / 1_000_000
            assert row["cost_bound_usd"] >= minimum_cost
        assert set(rows) == {item.call_id for item in self.observations}
        if overrun:
            assert ledger.get("strict_integrity_error")
            assert ledger.get("blocked_reason")
            assert self.observations[-1].output_tokens > self.observations[-1].cap
        else:
            assert not ledger.get("strict_integrity_error")


async def assert_resume_does_not_replay(
    fixture: BoundedWireFixture,
    resume: Callable[[], Awaitable[Any]],
    wait: Callable[[], Awaitable[Any]],
    rejected: type[Exception],
) -> None:
    """Invoke actual Resume and preserve its durable known-overrun charge."""
    before = json.loads(json.dumps(fixture.read()["hard_budget_ledger"]))
    observations = tuple(fixture.observations)
    try:
        await resume()
    except rejected:
        pass
    else:
        await wait()
    after = fixture.read()["hard_budget_ledger"]
    assert after["calls"] == before["calls"]
    assert after["strict_integrity_error"] == before["strict_integrity_error"]
    assert tuple(fixture.observations) == observations


async def exercise_registered_arm(
    marker: Record,
    settings: Record,
    config: Record,
    *,
    expected_purposes: set[str],
    crash: bool = False,
    overrun_purpose: str | None = None,
    test_rereads: bool = False,
    probe_external: bool = True,
    curation_pressure: bool = False,
) -> tuple[Record, Record]:
    """Drive an actual independently registered mock-only arm through start/Resume.

    The caller must use the production preview/registration constructor and
    provide an isolated local projects root. This fixture never patches the
    activation gate, positive validator, claim, storage, or role dispatcher.
    A closed activation gate is a test failure, not a skipped positive test.
    """
    path = marker["project_path"]
    identifier = marker["session_id"]
    token = "bounded-fixture-only-not-a-real-key"
    assert admission.registered_arm(path, marker["project_id"]) == marker
    assert not sessions._all(path)
    root = admission.local_projects_root()
    assert Path(path).is_relative_to(root)
    entry_path = root / ".rq-bounded-arms" / f"{marker['slot_id']}.json"
    registered = json.loads(entry_path.read_bytes())
    assert registered["claimed"] is False
    assert registered["credential_digest"] == admission.credential_fingerprint(token)

    def read() -> Record:
        return sessions._read(path, identifier)

    def validate(record: Record) -> Mapping[str, Any]:
        return admission.validate_saved_arm(record, path)

    probe = ExternalGuardProbe(read, validate, crash_enabled=crash)
    fixture = BoundedWireFixture(
        read,
        validate,
        overrun_purpose=overrun_purpose,
        external_probe=probe if probe_external else None,
    )
    credential = {
        "mode": "api_key",
        "token": token,
        "identity": "api_key",
        "status": "connected",
    }
    transport = pressure_transport(path, read, fixture) if curation_pressure else fixture
    original_save = sessions._save
    original_worker = sessions._worker
    worker_release = asyncio.Event()
    worker_release.clear()

    async def deferred_worker(*args: Any, **kwargs: Any) -> Any:
        await worker_release.wait()
        return await original_worker(*args, **kwargs)

    with (
        TemporaryDirectory() as auth_home,
        patch.dict(
            os.environ,
            {
                "OPENAI_API_KEY": token,
                "SIGMA_RQ_BOUNDED_ARMS_ENABLED": "1",
                "SIGMA_AUTH_HOME": auth_home,
            },
        ),
        synthetic_transport(credential, config, transport) as verify_transport,
        probe.install(),
        patch.object(sessions, "_worker", side_effect=deferred_worker),
    ):
        # Exercise the real isolated preference store, not an admission bypass.
        await chatgpt_auth.select("api_key")
        started = await sessions.start_session(
            path,
            marker["strategy_ids"][0],
            marker["idempotency_key"],
            marker["project_id"],
            credential["identity"],
            strategy_ids=marker["strategy_ids"],
            session_settings=settings,
            matched_arm_slot=marker["slot_id"],
        )
        assert started["id"] == identifier
        assert json.loads(entry_path.read_bytes())["claimed"] is True
        queued = read()
        assert queued["status"] == "queued"
        assert queued["hard_budget_ledger"]["calls"] == []
        try:
            if test_rereads:
                await assert_registered_guard_reread_denials(path, identifier)
                # Cancel only the held scheduling task before any worker logic.
                # Actual recovery creates the durable zero-call paused checkpoint.
                task = sessions._tasks[identifier]
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                sessions._recover(read())
                assert read()["status"] == "paused"
                await assert_initial_question_drift_denied(path, identifier)
                await assert_relocated_arm_denied(path, identifier)
                await sessions.control_session(path, identifier, "resume")
        finally:
            worker_release.set()
        await wait_for(Path(path), identifier)
        if crash:
            assert probe.crash_image is not None
            # Replay the actual durable pre-cancellation image, not a newly
            # constructed checkpoint or a fabricated positive claim.
            original_save(path, probe.crash_image)
            sessions._recover(read())
            assert read()["status"] == "paused"
            await assert_relocated_arm_denied(path, identifier)
            with probe.authorized_source():
                await sessions.control_session(path, identifier, "resume")
                await wait_for(Path(path), identifier)
            probe.assert_recovered()
        fixture.assert_accounted(expected_purposes, overrun=overrun_purpose is not None)
        if overrun_purpose is not None:
            if overrun_purpose == "obligation_curation":
                assert_curation_known_overrun(path, read)
            await assert_resume_does_not_replay(
                fixture,
                lambda: sessions.control_session(path, identifier, "resume"),
                lambda: wait_for(Path(path), identifier),
                ProjectError,
            )
        else:
            assert read()["status"] == "ended", read().get("message")
        assert admission.validate_saved_arm(read(), path, check_deadline=False) == marker
        verify_transport()
    assert not probe.forbidden_routes
    return queued, read()


class BoundedProductionIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_registered_role_supervisor_external_denial_and_restart(self):
        await self._exercise(crash=True, overrun_purpose=None)

    async def test_registered_role_known_overrun_fences_resume(self):
        await self._exercise(crash=False, overrun_purpose="investigator")

    async def test_registered_supervisor_known_overrun_fences_resume(self):
        await self._exercise(crash=False, overrun_purpose="supervisor")

    async def test_registered_curation_known_overrun_fences_resume(self):
        await self._exercise(crash=False, overrun_purpose="obligation_curation")

    async def _exercise(self, *, crash: bool, overrun_purpose: str | None) -> None:
        """Use the actual non-dispatch preview and registry, not a saved-record splice."""
        profile = profiles()["combined_deterministic_v2"]
        curation = overrun_purpose == "obligation_curation"
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            path = root / "bounded.sigma"
            with (
                patch.dict(
                    os.environ,
                    {
                        **profile.experiment_environment(),
                        **(CURATION_ENVIRONMENT if curation else {}),
                        "SIGMA_PROJECTS_ROOT": str(root),
                        "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
                    },
                ),
                patch.object(project_types, "_store_path", return_value=root / "types.json"),
                patch.object(
                    global_research_settings, "_path", return_value=root / "settings.json"
                ),
                deny_network(),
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
                view, strategy, _, config = await setup(
                    path, desired_outcomes="Separate verified results from open questions."
                )
                if curation:
                    config = {
                        "available": True,
                        "model": "gpt-6-luna",
                        "reasoning_effort": "low",
                    }
                sessions.save_limits(
                    str(path),
                    {
                        **sessions.NEW_DEFAULT_LIMITS,
                        "session_duration_minutes": 10,
                        "maximum_estimated_cost_usd": 5.0,
                        "maximum_input_tokens_per_session": 200_000,
                        "output_tokens_per_call": 4000,
                    },
                )
                settings = {"turn_limit": 2 if curation else 1, "supervisor_mode": "none"}
                session_id, idempotency_key, slot_id = (str(uuid4()) for _ in range(3))
                preview = await sessions.preview_bounded_arm(
                    str(path),
                    strategy.id,
                    idempotency_key,
                    view.project.id,
                    session_id=session_id,
                    model=config["model"],
                    reasoning_effort=config["reasoning_effort"],
                    deadline_at=(datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
                    session_settings=settings,
                    total_output_token_limit=16_000,
                )
                if curation:
                    assert_curation_configuration(preview)
                else:
                    profile.verify_saved(preview)
                self.assertFalse(sessions._all(str(path)))
                self.assertEqual(preview["research_method_sources"]["sources"], [])
                manifest = {
                    "fixture_only": True,
                    "slot_id": slot_id,
                    "preview_digest": rq_benchmarks.freeze(preview),
                    "scenario": overrun_purpose or "external_denial_restart",
                }
                manifest_digest = rq_benchmarks.freeze(manifest)
                # Retain the exact independent preview and manifest outside the project.
                (root / "fixture-manifest.json").write_text(
                    json.dumps({"preview": preview, "manifest": manifest})
                )
                marker = admission.marker_from_preview(
                    preview, slot_id=slot_id, manifest_digest=manifest_digest
                )
                admission.register_arm(
                    marker,
                    credential_digest=admission.credential_fingerprint(
                        "bounded-fixture-only-not-a-real-key"
                    ),
                )
                expected = (
                    {"investigator"}
                    if overrun_purpose == "investigator"
                    else {"investigator", "skeptic", "supervisor"}
                )
                if curation:
                    expected.add("obligation_curation")
                await exercise_registered_arm(
                    marker,
                    settings,
                    config,
                    expected_purposes=expected,
                    crash=crash,
                    overrun_purpose=overrun_purpose,
                    test_rereads=crash,
                    curation_pressure=curation,
                )

    async def test_four_real_public_preview_slots_registry_and_execution(self):
        """Real distinct projects, immutable bridge, actual bounded workers, no live calls."""
        case = public_cases()[0]
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with (
                patch.dict(
                    os.environ,
                    {
                        "SIGMA_PROJECTS_ROOT": str(root),
                        "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
                    },
                ),
                patch.object(project_types, "_store_path", return_value=root / "types.json"),
                patch.object(
                    global_research_settings, "_path", return_value=root / "settings.json"
                ),
                deny_network(),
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
                settings = {"turn_limit": 1, "supervisor_mode": "none"}
                model = "gpt-6.1-sol"
                effort = "high"
                config = {"available": True, "model": model, "reasoning_effort": effort}
                deadline = (datetime.now(UTC) + timedelta(minutes=9)).isoformat()

                async def preview(arm: str, index: int) -> Record:
                    path = root / f"public-{index}.sigma"
                    view = initialize_project(
                        path,
                        "Public fixture",
                        rq_public_pilot.public_problem(case),
                        research_mode="mathematical",
                        ai_model=model,
                        reasoning_effort=effort,
                    )
                    strategy = create_strategy(
                        path, "Bounded route", "Derive and check the finite public facts."
                    ).project.strategies[0]
                    sessions.save_limits(
                        str(path),
                        {
                            **sessions.NEW_DEFAULT_LIMITS,
                            "session_duration_minutes": 10,
                            "maximum_estimated_cost_usd": 5.0,
                            "maximum_input_tokens_per_session": 200_000,
                            "output_tokens_per_call": 4000,
                        },
                    )
                    with patch.dict(os.environ, profiles()[arm].experiment_environment()):
                        captured = await sessions.preview_bounded_arm(
                            str(path),
                            strategy.id,
                            str(uuid4()),
                            view.project.id,
                            session_id=str(uuid4()),
                            model=model,
                            reasoning_effort=effort,
                            deadline_at=deadline,
                            session_settings=settings,
                            total_output_token_limit=16_000,
                        )
                    self.assertFalse(sessions._all(str(path)))
                    profiles()[arm].verify_saved(captured)
                    return captured

                baseline = await preview(rq_public_pilot.ARMS[0], 0)
                fixture_digest = rq_benchmarks.freeze(
                    {"fixture": "bounded-real-wire-v1", "public_case": case["sha256"]}
                )
                plan = rq_public_pilot.freeze_public_pilot(
                    baseline, case, fixture_sha256=fixture_digest
                )
                plan_consent = {
                    "mode": "mock_fixture_only",
                    "plan_sha256": plan["sha256"],
                    "fixture_sha256": fixture_digest,
                }
                queued_by_slot = {}
                baseline_used = False
                for index, slot in enumerate(plan["slots"], start=1):
                    if slot["arm"] == rq_public_pilot.ARMS[0] and not baseline_used:
                        captured = baseline
                        baseline_used = True
                    else:
                        captured = await preview(slot["arm"], index)
                    queued_by_slot[slot["slot_id"]] = captured
                args = {
                    "baseline_admission": baseline,
                    "case": case,
                    "fixture_sha256": fixture_digest,
                    "queued_by_slot": queued_by_slot,
                    "consent": plan_consent,
                    "transport_mode": "mock_fixture_only",
                }
                bridge = rq_public_pilot_registry.freeze_registry_bridge(
                    plan, plan["sha256"], **args
                )
                projection = rq_public_pilot_registry.validate_logical_projection(
                    bridge,
                    bridge["sha256"],
                    plan=plan,
                    expected_plan_sha256=plan["sha256"],
                    **args,
                )
                self.assertEqual(projection, bridge["logical_projection"])
                self.assertFalse(bridge["matched_v3_comparison_eligible"])
                self.assertEqual(
                    len({row["registry_marker"]["project_id"] for row in bridge["slots"]}), 4
                )
                (root / "public-plan.json").write_text(
                    json.dumps({"plan": plan, "bridge": bridge, "previews": queued_by_slot})
                )
                credential_digest = admission.credential_fingerprint(
                    "bounded-fixture-only-not-a-real-key"
                )
                registration_consent = {
                    "mode": "mock_fixture_only",
                    "bridge_sha256": bridge["sha256"],
                    "plan_sha256": plan["sha256"],
                    "fixture_sha256": fixture_digest,
                    "credential_digest": credential_digest,
                }
                markers = rq_public_pilot_registry.register_fixture_bridge(
                    bridge,
                    bridge["sha256"],
                    plan=plan,
                    expected_plan_sha256=plan["sha256"],
                    baseline_admission=baseline,
                    case=case,
                    fixture_sha256=fixture_digest,
                    queued_by_slot=queued_by_slot,
                    plan_consent=plan_consent,
                    consent=registration_consent,
                    credential_digest=credential_digest,
                    transport_mode="mock_fixture_only",
                )
                accounts = []
                bound_inputs = []
                envelopes = []
                for slot, marker in zip(bridge["slots"], markers, strict=True):
                    self.assertEqual(marker, slot["registry_marker"])
                    with patch.dict(os.environ, profiles()[slot["arm"]].experiment_environment()):
                        accepted, result = await exercise_registered_arm(
                            marker,
                            settings,
                            config,
                            expected_purposes={"investigator", "skeptic", "supervisor"},
                            probe_external=slot["arm"] != rq_public_pilot.ARMS[0],
                        )
                    bind_args = {
                        "expected_bridge_sha256": bridge["sha256"],
                        "plan": plan,
                        "expected_plan_sha256": plan["sha256"],
                        "baseline_admission": baseline,
                        "case": case,
                        "fixture_sha256": fixture_digest,
                        "queued_by_slot": queued_by_slot,
                        "consent": plan_consent,
                        "pilot_slot_id": slot["pilot_slot_id"],
                        "admission": accepted,
                        "result": result,
                    }
                    bound = bind_registered_run(bridge, **bind_args)
                    account = bound["registered_accounting"]
                    self.assertFalse(account["budget_exceeded"])
                    self.assertTrue(account["durable_reservation_inventory_complete"])
                    self.assertFalse(bound["matched_v3_comparison_eligible"])
                    self.assertFalse(bound["confirmatory_eligible"])
                    self.assertEqual(account["saved_output_sha256"], rq_benchmarks.freeze(result))
                    self.assertEqual(bound["registry_marker_sha256"], marker["admission_digest"])
                    self.assertEqual(bound["logical_projection_sha256"], projection["sha256"])
                    accounts.append(bound)
                    bound_inputs.append(bind_args)
                    # Rebuild the actual saved V4 fixture; no independent
                    # reviewer has evaluated this synthetic output.
                    binding_inputs = {
                        "bridge": bridge,
                        **{
                            key: value
                            for key, value in bind_args.items()
                            if key not in {"admission", "result"}
                        },
                    }
                    review_inputs = {
                        "reviewer_seed": 17,
                        "admission": accepted,
                        "result": result,
                        "binding_inputs": binding_inputs,
                    }
                    envelope = make_registered_fixture_packet(**review_inputs)
                    commitment = envelope["private_binding"]["run"]
                    self.assertEqual(commitment["sha256"], bound["sha256"])
                    self.assertEqual(
                        commitment["saved_output_sha256"], account["saved_output_sha256"]
                    )
                    self.assertNotIn("registered_accounting", commitment)
                    self.assertNotIn("run_id", commitment)
                    self.assertNotIn("pilot_slot_id", commitment)
                    packet = envelope["packet"]
                    packet_digest = rq_benchmarks.freeze(packet)
                    self.assertEqual(envelope["private_binding"]["packet_sha256"], packet_digest)
                    self.assertEqual(packet["objective"], accepted["problem"])
                    self.assertNotIn("private_binding", packet)
                    self.assertFalse(
                        {"arm", "model", "seed", "registered_accounting"} & set(packet)
                    )
                    review = bind_registered_fixture_review(
                        envelope,
                        [],
                        reviewer_packet_sha256=packet_digest,
                        reviewer_id="synthetic-review-fixture",
                        **review_inputs,
                    )
                    self.assertFalse(review["evaluation"]["assessment_complete"])
                    self.assertIsNone(review["evaluation"]["contributions_per_100k_tokens"])
                    # Synthetic reviewer rows exercise exact evidence binding,
                    # not a claim of independent scientific adjudication.
                    self.assertTrue(packet["findings"])
                    assessments = [
                        {
                            "reviewer_kind": "human",
                            "reviewer_id": "synthetic-review-fixture",
                            "finding_id": finding["id"],
                            "kind": "new",
                            "rigor": "unknown",
                            "importance": "unknown",
                            "alignment": "unknown",
                            "rationale": "Synthetic binding test; no scientific judgment.",
                            "evidence_ids": [],
                            "reviewed_packet_sha256": packet_digest,
                        }
                        for finding in packet["findings"]
                    ]
                    reviewed = bind_registered_fixture_review(
                        envelope,
                        assessments,
                        reviewer_packet_sha256=packet_digest,
                        reviewer_id="synthetic-review-fixture",
                        **review_inputs,
                    )
                    self.assertTrue(reviewed["evaluation"]["assessment_complete"])
                    self.assertEqual(
                        reviewed["evaluation"]["material_supported_objective_contributions"],
                        0,
                    )
                    wrong_evidence = deepcopy(assessments)
                    wrong_evidence[0]["evidence_ids"] = ["foreign-fixture-evidence"]
                    with self.assertRaises(ValueError):
                        bind_registered_fixture_review(
                            envelope,
                            wrong_evidence,
                            reviewer_packet_sha256=packet_digest,
                            reviewer_id="synthetic-review-fixture",
                            **review_inputs,
                        )
                    changed_packet = deepcopy(envelope)
                    changed_packet["packet"]["objective"] += " Changed."
                    with self.assertRaises(ValueError):
                        bind_registered_fixture_review(
                            changed_packet,
                            [],
                            reviewer_packet_sha256=rq_benchmarks.freeze(changed_packet["packet"]),
                            reviewer_id="synthetic-review-fixture",
                            **review_inputs,
                        )
                    envelopes.append(envelope)
                visible = ordered_packets(envelopes)
                self.assertEqual(len(visible), 4)
                self.assertEqual(len({row["blind_id"] for row in visible}), 4)
                self.assertEqual(visible, sorted(visible, key=lambda row: row["blind_id"]))
                with self.assertRaises(ValueError):
                    ordered_packets([envelopes[0], envelopes[0]])
                self.assertEqual(len(accounts), 4)
                self.assertEqual(len({row["pilot_slot_id"] for row in accounts}), 4)
                first, second = bound_inputs[:2]
                for changed in (
                    {**first, "expected_bridge_sha256": "0" * 64},
                    {**first, "admission": second["admission"]},
                    {**first, "result": second["result"]},
                ):
                    with self.assertRaises((ValueError, ProjectError)):
                        bind_registered_run(bridge, **changed)
                altered = deepcopy(first["admission"])
                altered["strategy_runs"][0]["current_question"] += " unauthorized drift"
                with self.assertRaises((ValueError, ProjectError)):
                    bind_registered_run(bridge, **{**first, "admission": altered})
                tampered = deepcopy(bridge)
                tampered["logical_projection"]["controls_sha256"] = "0" * 64
                with self.assertRaises((ValueError, ProjectError)):
                    bind_registered_run(tampered, **first)
                (root / "public-fixture-accounts.json").write_text(json.dumps(accounts))
                with self.assertRaises(ProjectError):
                    await sessions.start_session(
                        markers[0]["project_path"],
                        markers[0]["strategy_ids"][0],
                        str(uuid4()),
                        markers[0]["project_id"],
                        "api_key",
                        session_settings=settings,
                        matched_arm_slot=markers[0]["slot_id"],
                    )


if __name__ == "__main__":
    unittest.main()
