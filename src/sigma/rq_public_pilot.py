"""Public-development pilot preflight, never a production admission authority.

The existing matched protocol owns scientific controls. RED's bounded registry
must independently authorize and fence real dispatch. This helper only returns
a configuration for an isolated, provider-free fixture harness.
"""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

from sigma import rq_benchmarks as rq
from sigma.rq_architecture_profiles import profiles
from sigma.rq_case_oracles import public_cases
from sigma.rq_matched_comparator import scientific_starting_input
from sigma.rq_matched_runs import freeze_protocol

VERSION = "rq-public-pilot-fixture-v1"
ARMS = ("paired_control", "combined_deterministic_v2")
SEEDS = (1, 2)
REVIEWER_SEED = 99620261129


def _public_case(case: dict[str, Any]) -> None:
    if not any(case == candidate for candidate in public_cases()):
        raise ValueError("Only exact public development cases are supported")


def public_problem(case: dict[str, Any]) -> str:
    """Use exactly the public scientific starting facts, not evaluator answers."""
    _public_case(case)
    return (
        case["objective"]
        + "\nAssumptions: "
        + case["assumptions"]
        + "\nEnumerated facts: "
        + json.dumps(case["data"], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    )


def _digest(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def _registration(
    admission: dict[str, Any], case: dict[str, Any], fixture_sha256: str
) -> dict[str, Any]:
    _public_case(case)
    if not _digest(fixture_sha256):
        raise ValueError("Expected an independently retained public fixture digest")
    starting = scientific_starting_input(admission)
    sources = starting["research_method_sources"]
    if (
        starting["objective"] != public_problem(case)
        or not isinstance(sources, dict)
        or sources.get("sources") != []
        or any(
            starting[key]
            for key in (
                "uploaded_project_evidence",
                "prior_findings",
                "prior_obligations",
                "prior_failures",
            )
        )
        or admission.get("approved_continuations")
        or admission.get("mode") != "api_key"
        or admission.get("cloud_sponsored")
    ):
        raise ValueError("Public fixture requires exact facts and no external research history")
    ledger = admission["hard_budget_ledger"]
    caps = {
        "call_limit": ledger["call_limit"],
        "input_token_limit": ledger["input_token_limit"],
        "output_tokens_per_call": ledger["output_tokens_per_call"],
        "cost_limit_usd": ledger["cost_limit_usd"],
        "duration_limit_minutes": admission["duration_limit_minutes"],
    }
    maxima = {
        "call_limit": 12,
        "input_token_limit": 200_000,
        "output_tokens_per_call": 4000,
        "cost_limit_usd": 5,
        "duration_limit_minutes": 60,
    }
    if any(caps[key] > limit for key, limit in maxima.items()):
        raise ValueError("Public fixture ceiling exceeds preregistered maximum")
    access = {
        "mode": "mock_fixture_only",
        "external_acquisition": False,
        "external_tools": False,
        "external_synthesis": False,
        "source_sha256": case["source_sha256"],
        "fixture_sha256": fixture_sha256,
    }
    protocol = freeze_protocol(
        admission,
        case_sha256=case["sha256"],
        starting_state_sha256=rq.freeze(starting),
        access_sha256=rq.freeze(access),
        arms=list(ARMS),
        seeds=list(SEEDS),
        reviewer_seed=REVIEWER_SEED,
    )
    return {"protocol": protocol, "access": access, "caps": caps}


def freeze_public_pilot(
    admission: dict[str, Any], case: dict[str, Any], *, fixture_sha256: str
) -> dict[str, Any]:
    """Freeze two counterbalanced blocks of distinct baseline/treatment slots."""
    profiles()[ARMS[0]].verify_saved(admission)
    registration = _registration(admission, case, fixture_sha256)
    protocol = registration["protocol"]
    first = int(protocol["sha256"], 16) % 2
    slots = []
    for seed in SEEDS:
        offset = (first + seed - 1) % 2
        for arm in (ARMS[offset], ARMS[1 - offset]):
            identity = {"protocol_sha256": protocol["sha256"], "seed": seed, "arm": arm}
            slots.append({**identity, "slot_id": rq.freeze(identity)})
    body = {
        "version": VERSION,
        "case_sha256": case["sha256"],
        "fixture_sha256": fixture_sha256,
        **registration,
        "slots": slots,
        "planning_only": True,
        "confirmatory_eligible": False,
        "production_launch_authorized": False,
    }
    return {**body, "sha256": rq.freeze(body)}


def validate_fixture_slot(
    plan: dict[str, Any],
    expected_plan_sha256: str,
    *,
    baseline_admission: dict[str, Any],
    queued_admission: dict[str, Any],
    case: dict[str, Any],
    fixture_sha256: str,
    consent: dict[str, Any] | None,
    completed_slot_ids: list[str],
    slot_id: str,
    transport_mode: str,
) -> dict[str, Any]:
    """Validate a public harness slot; never claim or dispatch a registry slot.

    The completion prefix is supplied by the trusted fixture harness, not a
    durable launch journal. The caller must enforce a mock transport; strings
    and digests cannot prove transport isolation or real operator consent.
    """
    rebuilt = freeze_public_pilot(baseline_admission, case, fixture_sha256=fixture_sha256)
    if plan != rebuilt or plan["sha256"] != expected_plan_sha256:
        raise ValueError("Changed or unregistered fixture plan")
    if transport_mode != "mock_fixture_only" or consent != {
        "mode": "mock_fixture_only",
        "plan_sha256": expected_plan_sha256,
        "fixture_sha256": fixture_sha256,
    }:
        raise ValueError("Explicit bound mock-only consent is required")
    identifiers = [slot["slot_id"] for slot in plan["slots"]]
    if (
        not isinstance(completed_slot_ids, list)
        or completed_slot_ids != identifiers[: len(completed_slot_ids)]
        or len(completed_slot_ids) >= len(identifiers)
        or slot_id != identifiers[len(completed_slot_ids)]
    ):
        raise ValueError("Missing, duplicate or out-of-order fixture slot")
    slot = plan["slots"][len(completed_slot_ids)]
    arm = slot["arm"]
    profiles()[arm].verify_saved(queued_admission)
    registration = _registration(queued_admission, case, fixture_sha256)
    if any(registration[key] != plan[key] for key in ("protocol", "access", "caps")):
        raise ValueError("Queued fixture arm differs from frozen registration")
    protocol = registration["protocol"]
    if arm != ARMS[0] and queued_admission.get("iteration_policy_config") != {
        "candidate_limit": 6,
        "repeat_limit": 1,
        "repeat_matching": 1,
    }:
        raise ValueError("Changed adaptive fixture thresholds")
    return deepcopy(
        {
            **slot,
            "environment": protocol["arms"][arm],
            "iteration_repeat_matching": protocol["iteration_repeat_matching"][arm],
            "verification_dependency_version": protocol["verification_dependency_version"][arm],
            "caps": registration["caps"],
            "plan_sha256": expected_plan_sha256,
            "fixture_preflight_valid": True,
            "production_launch_authorized": False,
            "registry_claimed": False,
            "confirmatory_eligible": False,
        }
    )
