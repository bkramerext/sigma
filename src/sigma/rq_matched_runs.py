"""Strict offline matched-run admission, usage and private output binding.

The administrator captures the trusted queued record before dispatch and
retains the frozen protocol digest independently. No provider, custody
attestation, live execution authorization or scientific evaluator lives here.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from copy import deepcopy
from datetime import datetime
from hashlib import sha256
from typing import Any, TypeGuard, cast

from sigma import rq_benchmarks as rq
from sigma import session_observability as obs
from sigma.research_budget import (
    INPUT_TOKEN_OVERHEAD_PER_CALL,
    BudgetExceeded,
    new_ledger,
    reserve_before_dispatch,
    totals,
)
from sigma.rq_architecture_profiles import profiles

VERSION = "rq-matched-run-v1"
VERSION_V2 = "rq-matched-run-v2"
VERSION_V3 = "rq-matched-run-v3"
VERSION_V4 = "rq-matched-run-v4"
# Pin this protocol revision to the production verification-result-v1 contract.
VERIFICATION_VERSION_V3 = "verification-result-v1"
TERMINAL = frozenset(("ended", "failed", "stopped", "completed", "paused"))
_BUDGET_FIELDS = (
    "version",
    "call_limit",
    "input_token_limit",
    "output_tokens_per_call",
    "cost_limit_usd",
    "input_price_per_million",
    "output_price_per_million",
)
# Project and role configuration are observed in start_session's saved record,
# not just declared by a benchmark manifest.
_FIELDS = (
    "project_id",
    "guard_hash",
    "guard_state_hash",
    "problem",
    "desired_outcomes",
    "research_ethos",
    "investigation_type",
    "project_type_snapshot",
    "strategy_ids",
    "strategy_snapshot",
    "model",
    "reasoning_effort",
    "mode",
    "identity_hash",
    "funding_source",
    "cloud_sponsored",
    "scheduler_version",
    "agent_role_policy_version",
    "research_instruction_profile",
    "research_method_version",
    "research_context_version",
    "session_settings",
    "cycle_limit",
    "call_limit",
    "output_token_limit",
    "configured_duration_limit_minutes",
    "duration_limit_minutes",
    "max_concurrent_sessions",
    "maximum_input_tokens_per_session",
    "maximum_estimated_cost_usd",
    "research_method_sources",
    "uploaded_project_evidence",
    "prior_session_findings",
    "prior_session_obligations",
    "prior_session_failures",
    "approved_continuations",
)
_REQUIRED = (
    "project_id",
    "guard_hash",
    "guard_state_hash",
    "problem",
    "strategy_ids",
    "strategy_snapshot",
    "model",
    "reasoning_effort",
    "identity_hash",
    "session_settings",
    "research_method_sources",
    "prior_session_findings",
    "prior_session_obligations",
    "prior_session_failures",
)


def _digest(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def _integer(value: Any) -> TypeGuard[int]:
    return type(value) is int and value >= 0


def _amount(value: Any) -> bool:
    return type(value) in (int, float) and 0 <= value < math.inf


def _controls(record: dict[str, Any]) -> dict[str, Any]:
    if any(record.get(key) is None for key in _REQUIRED):
        raise ValueError("Missing production admission controls")
    ledger = record.get("hard_budget_ledger")
    if not isinstance(ledger, dict) or any(key not in ledger for key in _BUDGET_FIELDS):
        raise ValueError("Matched experiments require a saved hard budget")
    budget = {key: ledger[key] for key in _BUDGET_FIELDS}
    if (
        any(
            not _integer(budget[key]) or budget[key] == 0
            for key in ("call_limit", "input_token_limit", "output_tokens_per_call")
        )
        or not _amount(budget["cost_limit_usd"])
        or budget["cost_limit_usd"] == 0
        or any(
            not _amount(budget[key])
            for key in ("input_price_per_million", "output_price_per_million")
        )
        or not _integer(record.get("duration_limit_minutes"))
        or not record["duration_limit_minutes"]
    ):
        raise ValueError("Invalid or missing mandatory resource ceiling")
    strategies = record["strategy_ids"]
    runs = record.get("strategy_runs")
    if (
        not isinstance(strategies, list)
        or not strategies
        or any(not isinstance(i, str) or not i for i in strategies)
        or len(set(strategies)) != len(strategies)
        or not isinstance(runs, list)
        or [row.get("strategy_id") for row in runs] != strategies
    ):
        raise ValueError("Saved strategy roster does not match")
    settings = record["session_settings"]
    if (
        record.get("scheduler_version") != 2
        or not isinstance(settings, dict)
        or settings.get("brainstorm_mode") is not False
    ):
        raise ValueError("Matched product runs require the paired architecture")
    if (
        budget["input_token_limit"] != record.get("maximum_input_tokens_per_session")
        or budget["cost_limit_usd"] != record.get("maximum_estimated_cost_usd")
        or budget["output_tokens_per_call"] != record.get("output_token_limit")
    ):
        raise ValueError("Saved hard budget disagrees with admission settings")
    return deepcopy(
        {
            **{key: record.get(key) for key in _FIELDS},
            "strategies": [
                {key: row.get(key) for key in ("strategy_id", "strategy_title", "strategy_text")}
                for row in runs
            ],
            "hard_budget": budget,
            "review_rubric": rq.RUBRIC_VERSION,
        }
    )


def expected_verification_versions(arms: list[str]) -> dict[str, str | None]:
    """V3 uses the adaptive revision-1 and attention-v2 production admission rule."""
    roster = profiles()
    return {
        arm: VERIFICATION_VERSION_V3 if roster[arm].iteration and roster[arm].attention_v2 else None
        for arm in arms
    }


def _verify_verification_version(record: dict[str, Any], expected: str | None) -> None:
    if expected is None:
        if "verification_dependency_version" in record:
            raise ValueError("Unexpected frozen verification dependency version")
    elif record.get("verification_dependency_version") != expected:
        raise ValueError("Missing or changed frozen verification dependency version")


def freeze_protocol(
    admission: dict[str, Any],
    *,
    case_sha256: str,
    starting_state_sha256: str,
    access_sha256: str,
    arms: list[str],
    seeds: list[int],
    reviewer_seed: int,
    version: str = VERSION_V3,
) -> dict[str, Any]:
    """Freeze a trusted, pre-dispatch production admission and trial inventory.

    External state/access digests must be captured by the local administrator;
    these are not custody or access attestations. Only offline validation is
    eligible; a self-generated digest cannot authorize real trials.
    """
    if (
        version not in (VERSION, VERSION_V2, VERSION_V3)
        or not all(_digest(value) for value in (case_sha256, starting_state_sha256, access_sha256))
        or not isinstance(arms, list)
        or len(arms) < 2
        or any(not isinstance(arm, str) or arm not in profiles() for arm in arms)
        or len(set(arms)) != len(arms)
        or not isinstance(seeds, list)
        or not seeds
        or any(type(seed) is not int for seed in seeds)
        or len(set(seeds)) != len(seeds)
        or type(reviewer_seed) is not int
    ):
        raise ValueError("Invalid matched protocol")
    _require_queued(admission)
    controls = _controls(admission)
    body = {
        "version": version,
        "mode": "offline_fixture_only",
        "case_sha256": case_sha256,
        "starting_state_sha256": starting_state_sha256,
        "access_sha256": access_sha256,
        "controls_sha256": rq.freeze(controls),
        "initial_questions_sha256": rq.freeze(
            {"questions": [row["current_question"] for row in admission["strategy_runs"]]}
        ),
        "external_state_access_verified": False,
        "arms": {name: profiles()[name].experiment_environment() for name in arms},
        "seeds": sorted(seeds),
        "reviewer_seed": reviewer_seed,
        "confirmatory_eligible": False,
    }
    if version in (VERSION_V2, VERSION_V3):
        body["iteration_repeat_matching"] = {
            name: 1 if profiles()[name].iteration else None for name in arms
        }
    if version == VERSION_V3:
        config = admission.get("iteration_policy_config")
        attention = admission.get("obligation_attention")
        expected = (
            VERIFICATION_VERSION_V3
            if (
                admission.get("iteration_policy_version") == "adaptive-v1"
                and isinstance(config, dict)
                and config.get("repeat_matching") == 1
                and isinstance(attention, dict)
                and attention.get("version") == "attention-v2"
            )
            else None
        )
        _verify_verification_version(admission, expected)
        body["verification_dependency_version"] = expected_verification_versions(arms)
    return {**body, "sha256": rq.freeze(body)}


def _require_queued(record: dict[str, Any]) -> None:
    ledger = record.get("hard_budget_ledger")
    if (
        record.get("status") != "queued"
        or record.get("calls_used") != 0
        or record.get("steps") != []
        or record.get("artifacts") != []
        or not isinstance(ledger, dict)
        or ledger.get("calls") != []
        or record.get("obligation_curation_attempts", [])
        or record.get("supervisor_reviews", [])
        or (record.get("reference_compilation") or {}).get("attempts", [])
        or record.get("simulated")
        or record.get("cycle", 0) != 0
        or record.get("current_step") is not None
        or any(
            not isinstance(row, dict)
            or row.get("status") != "queued"
            or row.get("cycle") != 0
            or row.get("calls_used") != 0
            or row.get("artifacts") != []
            or row.get("pending_investigation") is not None
            or row.get("pending_skeptic") is not None
            or row.get("pending_iteration_proposal") is not None
            or not isinstance(row.get("current_question"), str)
            or not row["current_question"].strip()
            for row in record.get("strategy_runs", [])
        )
    ):
        raise ValueError("Capture the actual queued record before any provider attempt")


def _matched_attempts(record: dict[str, Any]) -> tuple[list[dict[str, Any]], int, bool]:
    """Use the shared full inventory when available, never count curation twice.

    The explicit v1 compatibility path is needed for isolated RED/GREEN builds
    and historical deployments. New shared observability owns normalization.
    """
    if getattr(obs, "ATTEMPT_INVENTORY_VERSION", 1) >= 2:
        rows, gap = cast(Any, obs.attempts)(record, include_auxiliary=True)
        complete = cast(Any, obs.inventory_complete)(record, rows, gap, include_auxiliary=True)
        return rows, gap, complete
    auxiliary = record.get("obligation_curation_attempts", [])
    if not isinstance(auxiliary, list) or any(not isinstance(item, dict) for item in auxiliary):
        raise TypeError("Invalid auxiliary attempt inventory")
    auxiliary_count = sum(item.get("attempt_status") != "not_dispatched" for item in auxiliary)
    counted = record.get("calls_used")
    if not _integer(counted) or counted < auxiliary_count:
        raise ValueError("Invalid saved attempt count")
    role_record = {**record, "calls_used": counted - auxiliary_count}
    rows, gap = obs.attempts(role_record)
    complete = obs.inventory_complete(role_record, rows, gap)
    rows.extend(
        {**item, "id": item.get("request_id"), "role": "obligation_curation"} for item in auxiliary
    )
    return rows, gap, complete


def account_usage(record: dict[str, Any]) -> dict[str, Any]:
    """Account every budget reservation, including failed and auxiliary calls.

    Settled ledger usage is measured, rejected calls are explicit zero-liability
    attempts (not reported token receipts), and all uncertain rows retain bounds.
    Equivalent cost is conservative ledger accounting, not an invoice.
    """
    ledger = record.get("hard_budget_ledger")
    if not isinstance(ledger, dict) or not isinstance(ledger.get("calls"), list):
        raise TypeError("Missing authoritative budget inventory")
    ids: set[str] = set()
    counts: Counter[str] = Counter()
    known_input = known_output = held_input = held_output = 0
    settled_cost = held_cost = 0.0
    wire_bytes = 0
    wire_complete = True
    for row in ledger["calls"]:
        if not isinstance(row, dict):
            raise TypeError("Invalid budget row")
        identifier, status = row.get("call_id"), row.get("status")
        if not isinstance(identifier, str) or not identifier or identifier in ids:
            raise ValueError("Duplicate or missing call identity")
        ids.add(identifier)
        if status not in (
            "settled",
            "rejected",
            "reserved",
            "unknown",
            "unknown_supervisor_abandoned",
            "unknown_compiler_abandoned",
            "unknown_curation_abandoned",
        ) or not _amount(row.get("cost_bound_usd")):
            raise ValueError("Invalid saved budget status or amount")
        counts[status] += 1
        cost = row["cost_bound_usd"]
        if status in ("settled", "rejected"):
            inp, out = row.get("input_tokens"), row.get("output_tokens")
            if not _integer(inp) or not _integer(out):
                raise ValueError("Missing settled token accounting")
            if status == "rejected" and (inp or out or cost):
                raise ValueError("Rejected call has nonzero settlement")
            known_input += inp
            known_output += out
            settled_cost += cost
        else:
            inp, out = row.get("input_token_bound"), row.get("output_token_reservation")
            if not _integer(inp) or not _integer(out):
                raise ValueError("Missing unknown-call liability")
            held_input += inp
            held_output += out
            held_cost += cost
        size = row.get("request_body_bytes")
        if _integer(size):
            wire_bytes += size
        else:
            wire_complete = False
    bounds = totals(ledger)
    inventory, gap, complete_inventory = _matched_attempts(record)
    attempts: dict[str, tuple[str, dict[str, Any]]] = {}
    for item in inventory:
        if item.get("attempt_status") == "not_dispatched":
            continue
        identifier = item.get("id") or item.get("attempt_id")
        role = item.get("role")
        if (
            not isinstance(identifier, str)
            or not identifier
            or identifier in attempts
            or not isinstance(role, str)
            or item.get("observability_conflict")
        ):
            complete_inventory = False
            continue
        attempts[identifier] = (role, item)
    missing = len(set(attempts) - ids) + gap
    orphaned = len(ids - set(attempts))
    complete_inventory = complete_inventory and not missing and not orphaned
    usage_consistent = True
    receipt_complete = True
    by_role: dict[str, Any] = {}
    for row in ledger["calls"]:
        role, item = attempts.get(row["call_id"], ("unattributed", {}))
        group = by_role.setdefault(
            role, {"attempts": 0, "settled_tokens": 0, "held_cost_usd": 0.0, "cost_usd": 0.0}
        )
        group["attempts"] += 1
        purpose = row.get("purpose")
        if (
            role
            not in (
                "investigator",
                "skeptic",
                "supervisor",
                "obligation_curation",
                "reference_compiler",
            )
            or role in ("investigator", "skeptic")
            and purpose
            not in (("role",) if "matched_arm_admission" in record else (None, "research"))
            or role == "supervisor"
            and purpose != "supervisor"
            or role == "obligation_curation"
            and purpose != "obligation_curation"
            or role == "reference_compiler"
            and purpose not in ("reference_compiler", "compiler")
            or row["status"] == "unknown_supervisor_abandoned"
            and role != "supervisor"
            or row["status"] == "unknown_compiler_abandoned"
            and role != "reference_compiler"
            or row["status"] == "unknown_curation_abandoned"
            and role != "obligation_curation"
        ):
            usage_consistent = False
        if row["status"] == "settled":
            raw = (
                item.get("token_usage")
                if role == "obligation_curation" and item.get("attempt_status") == "settled"
                else obs.reported_usage(item)
            )
            if role == "obligation_curation":
                # A v2 persisted request and settlement can account usage, but
                # the raw provider receipt is not retained by production.
                plan = item.get("plan")
                if not isinstance(plan, dict) or (
                    plan.get("request_id") != row["call_id"]
                    or item.get("request_body_bytes") != row.get("request_body_bytes")
                    or item.get("model") != plan.get("model")
                ):
                    usage_consistent = False
                receipt_complete = False
            elif obs.receipt_state(item) != "confirmed":
                receipt_complete = False
            if (
                not isinstance(raw, dict)
                or raw.get("input_tokens") != row["input_tokens"]
                or raw.get("output_tokens") != row["output_tokens"]
            ):
                usage_consistent = False
            group["settled_tokens"] += row["input_tokens"] + row["output_tokens"]
            group["cost_usd"] += row["cost_bound_usd"]
        elif row["status"] != "rejected":
            group["held_cost_usd"] += row["cost_bound_usd"]
    complete = (
        complete_inventory
        and usage_consistent
        and receipt_complete
        and len(ids) == counts["settled"] + counts["rejected"]
    )
    reported_complete = complete and bool(ids) and counts["rejected"] == 0
    return {
        "attempts": len(ids),
        "status_counts": dict(counts),
        "missing_budget_attempts_lower_bound": missing,
        "unmatched_reservations": orphaned,
        "attempt_inventory_complete": complete_inventory,
        "settled_usage_consistent": usage_consistent,
        "settled_receipts_complete": receipt_complete,
        "by_role": by_role,
        "known_input_tokens": known_input,
        "known_output_tokens": known_output,
        "reported_total_tokens": known_input + known_output if reported_complete else None,
        "known_accounted_equivalent_cost_usd": round(settled_cost, 9),
        "accounted_equivalent_cost_usd": round(settled_cost, 9) if complete else None,
        "held_input_tokens": held_input,
        "held_output_tokens": held_output,
        "held_cost_usd": round(held_cost, 9),
        "known_request_body_bytes": wire_bytes,
        "request_body_bytes": wire_bytes if wire_complete and complete_inventory else None,
        "bounds": bounds,
        "actual_charge_usd": None,
        "qualification": "Ledger settlement, not invoice; offline fixture usage is not live usage.",
    }


OVERHEAD_VERSION = "rq-recorded-overhead-v1"
OVERHEAD_VERSION_V2 = "rq-recorded-overhead-v2"
_OVERHEAD_PURPOSES = ("retrieval", "tool", "synthesis", "independent_review")


def _purpose_totals(calls: list[dict[str, Any]]) -> dict[str, Any]:
    """Report disjoint known settlements and held liabilities without estimating usage."""
    settled = [row for row in calls if row["status"] == "settled"]
    held = [row for row in calls if row["status"] not in ("settled", "rejected")]
    return {
        "status_counts": dict(Counter(row["status"] for row in calls)),
        "known_input_tokens": sum(row["input_tokens"] for row in settled),
        "known_output_tokens": sum(row["output_tokens"] for row in settled),
        "known_equivalent_cost_usd": round(sum(row["cost_bound_usd"] for row in settled), 9),
        "held_input_tokens": sum(row["input_token_bound"] for row in held),
        "held_output_tokens": sum(row["output_token_reservation"] for row in held),
        "held_cost_usd": round(sum(row["cost_bound_usd"] for row in held), 9),
        "calls_including_unknown": len(calls),
    }


def saved_response_identities(record: dict[str, Any]) -> tuple[set[str], bool]:
    """Collect persisted response identities, not request IDs or request hashes."""
    rows, gap, complete = _matched_attempts(record)
    identities: set[str] = set()
    observed_calls: set[str] = set()
    for row in rows:
        if row.get("attempt_status") == "not_dispatched":
            continue
        audit = row.get("provider_input_audit")
        values = {
            value
            for value in (
                row.get("provider_response_id"),
                audit.get("provider_response_id") if isinstance(audit, dict) else None,
            )
            if isinstance(value, str) and value
        }
        hashed = {rq.freeze({"provider_receipt_id": value}) for value in values}
        if len(hashed) != 1 or hashed.intersection(identities):
            complete = False
        identities.update(hashed)
        identifier = row.get("id") or row.get("attempt_id")
        if len(hashed) == 1 and isinstance(identifier, str):
            observed_calls.add(identifier)
    ledger_ids = {row["call_id"] for row in record["hard_budget_ledger"]["calls"]}
    return identities, complete and not gap and ledger_ids == observed_calls


def _unique_request_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError("Ambiguous duplicate external request field")
        fields[key] = value
    return fields


def _reject_request_constant(value: str) -> None:
    raise ValueError("Nonfinite external request JSON constant")


def _recorded_external_request(
    row: dict[str, Any], budget: dict[str, Any]
) -> tuple[int | None, bool]:
    """Audit a retained Responses request, not historical dispatch or aggregate admission."""
    body, digest = row.get("request_body"), row.get("request_body_sha256")
    if body is None and digest is None:
        return None, False
    if not isinstance(body, str) or not _digest(digest):
        raise ValueError("Malformed external request evidence")
    raw = body.encode("utf-8")
    if sha256(raw).hexdigest() != digest:
        raise ValueError("Changed external request evidence")
    try:
        request = json.loads(
            body, object_pairs_hook=_unique_request_fields, parse_constant=_reject_request_constant
        )
    except ValueError as exc:
        raise ValueError("Malformed or ambiguous external request body") from exc
    if not isinstance(request, dict):
        raise TypeError("Malformed external request body")
    value = request.get("max_output_tokens")
    cap = value if _integer(value) and value > 0 else None
    if row["purpose"] == "independent_review":
        # Reviewer resources are outside the frozen treatment cap.
        return cap, False
    # A missing output cap cannot erase independently observable input liability.
    input_bound = len(raw) + INPUT_TOKEN_OVERHEAD_PER_CALL
    input_cost = input_bound * budget["input_price_per_million"] / 1_000_000
    exceeded = (
        input_bound > budget["input_token_limit"] or input_cost > budget["cost_limit_usd"] + 1e-9
    )
    if row["status"] in ("settled", "rejected"):
        exceeded = exceeded or row["input_tokens"] > input_bound
    else:
        exceeded = (
            exceeded
            or row["input_token_bound"] < input_bound
            or row["cost_bound_usd"] + 1e-9 < input_cost
        )
    if cap is None:
        return None, exceeded
    exceeded = exceeded or cap > budget["output_tokens_per_call"]
    # Reuse the actual reservation formula on an empty ledger. Even an empty
    # arm could not admit this request if this check fails. It cannot establish
    # the state of the shared arm immediately before historical dispatch.
    empty = new_ledger(
        call_limit=budget["call_limit"],
        input_token_limit=budget["input_token_limit"],
        output_tokens_per_call=budget["output_tokens_per_call"],
        cost_limit_usd=budget["cost_limit_usd"],
        input_price_per_million=budget["input_price_per_million"],
        output_price_per_million=budget["output_price_per_million"],
    )
    try:
        reservation = reserve_before_dispatch(
            empty,
            call_id=row["call_id"],
            request_body=raw,
            output_token_reservation=cap,
        )
    except BudgetExceeded:
        return cap, True
    if row["status"] in ("settled", "rejected"):
        exceeded = (
            exceeded
            or row["input_tokens"] > reservation["input_token_bound"]
            or row["output_tokens"] > cap
        )
    else:
        exceeded = (
            exceeded
            or row["input_token_bound"] < reservation["input_token_bound"]
            or row["output_token_reservation"] < cap
            or row["cost_bound_usd"] + 1e-9 < reservation["cost_bound_usd"]
        )
    return cap, exceeded


def account_experiment_usage(
    result: dict[str, Any],
    run: dict[str, Any],
    *,
    packet_sha256: str,
    review_sha256: str,
    recorded: dict[str, Any] | None = None,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Passive accounting of separately retained provider receipts, not authorization.

    Existing session ledger is authoritative for its attempts. The local custodian
    may supply a digest-bound inventory of external work; omission is unknown.
    External ledgers cannot establish pre-dispatch enforcement of a combined cap.
    """
    session_calls = result["hard_budget_ledger"]["calls"]
    purpose_calls: dict[str, list[dict[str, Any]]] = {}
    seen = {row["call_id"] for row in session_calls}
    for row in session_calls:
        purpose = row.get("purpose") or "legacy_unspecified"
        if not isinstance(purpose, str):
            raise TypeError("Invalid saved call purpose")
        purpose_calls.setdefault(purpose, []).append(row)
    categories: dict[str, Any] = {}
    if recorded is not None:
        if (
            not _digest(expected_sha256)
            or rq.freeze(recorded) != expected_sha256
            or set(recorded)
            != {
                "version",
                "run_sha256",
                "packet_sha256",
                "review_sha256",
                "categories",
            }
            or recorded["version"] not in (OVERHEAD_VERSION, OVERHEAD_VERSION_V2)
            or recorded["run_sha256"] != run["sha256"]
            or recorded["packet_sha256"] != packet_sha256
            or recorded["review_sha256"] != review_sha256
            or not isinstance(recorded["categories"], dict)
            or set(recorded["categories"]) != set(_OVERHEAD_PURPOSES)
        ):
            raise ValueError("Changed or unmatched external usage inventory")
        categories = recorded["categories"]
    elif expected_sha256 is not None:
        raise ValueError("Missing registered overhead inventory")
    request_evidence_enabled = recorded is not None and recorded["version"] == OVERHEAD_VERSION_V2
    external_request_cap_exceeded = False
    overhead: dict[str, Any] = {}
    treatment_calls: list[dict[str, Any]] = []
    external_ids: list[str] = []
    receipt_digests: set[str] = set()
    receipt_ids: set[str] = set()
    saved_ids, saved_ids_complete = saved_response_identities(result)
    budget = result["hard_budget_ledger"]
    for purpose in _OVERHEAD_PURPOSES:
        category = categories.get(purpose, {"inventory_status": "unknown", "calls": []})
        if (
            not isinstance(category, dict)
            or set(category) != {"inventory_status", "calls"}
            or category["inventory_status"] not in ("complete", "unknown")
            or not isinstance(category["calls"], list)
        ):
            raise ValueError("Malformed overhead inventory category")
        calls = category["calls"]
        complete = category["inventory_status"] == "complete"
        observed_request_caps: list[int] = []
        request_cap_missing = 0
        request_cap_violations = 0
        for row in calls:
            if not isinstance(row, dict):
                raise TypeError("Malformed external call")
            identifier, status = row.get("call_id"), row.get("status")
            if (
                not isinstance(identifier, str)
                or not identifier
                or identifier in seen
                or row.get("purpose") != purpose
                or status not in ("settled", "rejected", "reserved", "unknown")
                or not _amount(row.get("cost_bound_usd"))
            ):
                raise ValueError("Duplicate or malformed external call")
            seen.add(identifier)
            external_ids.append(identifier)
            if status in ("settled", "rejected"):
                inp, out = row.get("input_tokens"), row.get("output_tokens")
                if not _integer(inp) or not _integer(out):
                    raise ValueError("Missing external settlement")
                if status == "rejected":
                    if inp or out or row["cost_bound_usd"]:
                        raise ValueError("Rejected external call has nonzero settlement")
                    complete = False
                else:
                    receipt, digest = row.get("receipt"), row.get("receipt_sha256")
                    if receipt is None and digest is None:
                        complete = False
                    elif (
                        not isinstance(receipt, dict)
                        or not isinstance(digest, str)
                        or not _digest(digest)
                        or rq.freeze(receipt) != digest
                        or digest in receipt_digests
                        or not isinstance(receipt.get("usage"), dict)
                        or not _integer(receipt["usage"].get("input_tokens"))
                        or not _integer(receipt["usage"].get("output_tokens"))
                        or receipt["usage"].get("input_tokens") != inp
                        or receipt["usage"].get("output_tokens") != out
                    ):
                        raise ValueError("Changed, duplicate or inconsistent external receipt")
                    else:
                        receipt_digests.add(digest)
                        provider_id = receipt.get("id")
                        if not isinstance(provider_id, str) or not provider_id:
                            complete = False
                        else:
                            identity = rq.freeze({"provider_receipt_id": provider_id})
                            if identity in receipt_ids or identity in saved_ids:
                                raise ValueError("Duplicate provider receipt identity")
                            receipt_ids.add(identity)
            else:
                complete = False
                inp = row.get("input_token_bound")
                out = row.get("output_token_reservation")
                if not _integer(inp) or not _integer(out):
                    raise ValueError("Missing external call liability")
            if purpose != "independent_review":
                # Frozen arm rates define a conservative equivalent-cost floor.
                # Higher recorded liability is retained, not silently reduced.
                minimum = (
                    inp * budget["input_price_per_million"]
                    + out * budget["output_price_per_million"]
                ) / 1_000_000
                if row["cost_bound_usd"] + 1e-9 < minimum:
                    raise ValueError("External treatment cost below frozen equivalent-cost floor")
            if request_evidence_enabled:
                cap, violation = _recorded_external_request(row, budget)
                if cap is None:
                    request_cap_missing += 1
                else:
                    observed_request_caps.append(cap)
                if violation:
                    request_cap_violations += 1
                    external_request_cap_exceeded = True
        overhead[purpose] = {
            **_purpose_totals(calls),
            "equivalent_cost_basis": (
                "recorded_reviewer_cost_unverified"
                if purpose == "independent_review"
                else "at_least_frozen_arm_rates"
            ),
            "inventory_status": category["inventory_status"],
            "recorded_receipts_complete": complete,
            "recorded_request_caps": (
                {
                    "observed": sorted(observed_request_caps),
                    "missing": request_cap_missing,
                    "violations": request_cap_violations,
                    "inventory_complete": (
                        category["inventory_status"] == "complete" and not request_cap_missing
                    ),
                }
                if request_evidence_enabled
                else None
            ),
        }
        if purpose != "independent_review":
            treatment_calls.extend(calls)
    treatment = _purpose_totals([*session_calls, *treatment_calls])
    exceeded = (
        treatment["calls_including_unknown"] > budget["call_limit"]
        or treatment["known_input_tokens"] + treatment["held_input_tokens"]
        > budget["input_token_limit"]
        or (
            "total_output_token_limit" in budget
            and treatment["known_output_tokens"] + treatment["held_output_tokens"]
            > budget["total_output_token_limit"]
        )
        or treatment["known_equivalent_cost_usd"] + treatment["held_cost_usd"]
        > budget["cost_limit_usd"] + 1e-9
        or any(
            (
                row["output_tokens"]
                if row["status"] in ("settled", "rejected")
                else row["output_token_reservation"]
            )
            > budget["output_tokens_per_call"]
            for row in treatment_calls
        )
    )
    session_complete = run["usage"]["reported_total_tokens"] is not None
    treatment_complete = (
        session_complete
        and saved_ids_complete
        and all(
            overhead[purpose]["recorded_receipts_complete"]
            for purpose in _OVERHEAD_PURPOSES
            if purpose != "independent_review"
        )
    )
    reviewer = overhead["independent_review"]
    return {
        "session_by_saved_purpose": {
            purpose: _purpose_totals(rows) for purpose, rows in sorted(purpose_calls.items())
        },
        "external_by_purpose": overhead,
        "treatment_known_and_held": treatment,
        "treatment_budget_exceeded": (
            exceeded or external_request_cap_exceeded or run["budget_exceeded"]
        ),
        "recorded_treatment_tokens": (
            treatment["known_input_tokens"] + treatment["known_output_tokens"]
            if treatment_complete
            else None
        ),
        "recorded_treatment_equivalent_cost_usd": (
            treatment["known_equivalent_cost_usd"] if treatment_complete else None
        ),
        "recorded_independent_reviewer_tokens": (
            reviewer["known_input_tokens"] + reviewer["known_output_tokens"]
            if reviewer["recorded_receipts_complete"]
            else None
        ),
        "recorded_experiment_inventory_complete": (
            treatment_complete and reviewer["recorded_receipts_complete"]
        ),
        "external_call_ids": sorted(external_ids),
        "external_receipt_sha256s": sorted(receipt_digests),
        "external_receipt_identity_sha256s": sorted(receipt_ids),
        "registered_overhead_sha256": expected_sha256,
        "saved_response_identity_inventory_complete": saved_ids_complete,
        "receipt_disjointness_verified": False,
        "total_experiment_usage_complete": False,
        "combined_pre_dispatch_cap_verified": False,
        "external_request_cap_evidence_version": (
            OVERHEAD_VERSION_V2 if request_evidence_enabled else None
        ),
        "qualification": (
            "Recorded settlements and held liabilities only; external receipt custody, "
            "local tool cost and combined pre-dispatch enforcement are not established. "
            "Reviewer usage is separate from treatment. No actual invoice or live RQ evidence."
        ),
    }


def _attention_wire_counts(context: dict[str, Any]) -> dict[str, int] | None:
    """Count only the finite projection categories in the exact dispatched manifest."""
    manifest = context.get("context_manifest")
    attention = manifest.get("obligation_attention") if isinstance(manifest, dict) else None
    if not isinstance(attention, dict) or attention.get("version") not in (
        "attention-v1",
        "attention-v2",
    ):
        return None
    fields = (
        "available_ledger_count",
        "open_count",
        "active_count_before_wire_budget",
        "deferred_count",
        "deprioritized_count",
        "prerequisite_deferred_count",
        "protected_overflow",
    )
    counts: dict[str, int] = {}
    for field in fields:
        value = attention.get(field)
        if type(value) is not int or value < 0:
            return None
        counts[field] = value
    aliases = attention.get("alias_count", 0)
    if type(aliases) is not int or aliases < 0:
        return None
    counts["alias_count"] = aliases
    if (
        counts["open_count"]
        != (
            counts["active_count_before_wire_budget"]
            + counts["deferred_count"]
            + counts["deprioritized_count"]
            + aliases
        )
        or counts["open_count"] > counts["available_ledger_count"]
        or counts["prerequisite_deferred_count"] > counts["deferred_count"]
        or counts["protected_overflow"] > counts["active_count_before_wire_budget"]
    ):
        return None
    ledger = context.get("obligation_ledger")
    if not isinstance(ledger, list) or not all(isinstance(row, dict) for row in ledger):
        return None
    counts["wire_obligation_count"] = len(ledger)
    return counts


_RETRIEVAL_WIRE_STATUSES = frozenset(
    {
        "selected_for_dispatch",
        "available",
        "omitted_dispatch_budget",
        "omitted_result_budget",
        "omitted_request_budget",
        "not_found_or_inaccessible",
        "history_unavailable",
        "missing",
        "omitted",
        "unavailable",
        "denied",
        "inaccessible",
        "source_changed_since_previous_attempt",
        "external_service_unavailable",
        "peer_lineage_not_checked",
        "ambiguous_saved_identity",
        "saved_original_not_available",
        "omitted_or_invalid_passage",
        "conflicting_source_identity",
        "peer_scope_denied",
        "peer_missing_or_inaccessible",
        "peer_retracted_or_incomplete",
        "peer_source_changed",
        "peer_followup_unavailable",
    }
)


_RETRIEVAL_DEPENDENCY_OUTCOMES = frozenset(
    {
        "delivered",
        "budget_or_size",
        "inaccessible",
        "uncertain_delivery",
        "transient_failure",
        "absent_or_inaccessible",
        "absent",
        "unavailable",
    }
)


def _retrieval_wire_counts(
    context: dict[str, Any],
) -> tuple[Counter[str], bool, Counter[str], bool, int]:
    """Keep classified dependency outcomes independent of raw retrieval statuses."""
    outcomes: Counter[str] = Counter()
    statuses: Counter[str] = Counter()
    rows = context.get("context_retrieval_results")
    if not isinstance(rows, list):
        return outcomes, False, statuses, False, 0
    outcomes_complete = statuses_complete = True
    unclassified = 0
    for row in rows:
        outcome = row.get("dependency_outcome") if isinstance(row, dict) else None
        status = row.get("status") if isinstance(row, dict) else None
        if isinstance(outcome, str) and outcome in _RETRIEVAL_DEPENDENCY_OUTCOMES:
            outcomes[outcome] += 1
        else:
            outcomes_complete = False
            if isinstance(row, dict) and "dependency_outcome" not in row:
                unclassified += 1
        if isinstance(status, str) and status in _RETRIEVAL_WIRE_STATUSES:
            statuses[status] += 1
        else:
            statuses_complete = False
    return outcomes, outcomes_complete, statuses, statuses_complete, unclassified


def _wire_diagnostics(record: dict[str, Any], output_limit: int) -> dict[str, Any]:
    """Observe exact saved wire, never infer a provider ceiling from a reservation."""
    from sigma.research_sessions import _expand_role_input_audit

    rows, gap, complete_inventory = _matched_attempts(record)
    cap_values: dict[str, int] = {}
    missing_caps: list[str] = []
    retrieval: Counter[str] = Counter()
    retrieval_statuses: Counter[str] = Counter()
    retrieval_status_contexts = 0
    retrieval_unclassified = 0
    missing_ledger_hashes: list[str] = []
    contradictory_ledger_hashes: list[str] = []
    attention_counts: Counter[str] = Counter()
    attention_observed = 0
    role_context_bytes = 0
    role_context_count = 0
    role_context_parsed = 0
    retrieval_context_observed = 0
    role_attempt_count = 0
    budget_rows = {row["call_id"]: row for row in record["hard_budget_ledger"]["calls"]}
    for row in rows:
        if row.get("attempt_status") == "not_dispatched":
            continue
        role = row.get("role")
        if role in ("investigator", "skeptic"):
            role_attempt_count += 1
        identifier = row.get("id") or row.get("attempt_id")
        if not isinstance(identifier, str):
            continue
        audit = row.get("provider_input_audit")
        if role == "obligation_curation":
            # Saved plan/settlement is not an exact observed provider wire receipt.
            missing_caps.append(identifier)
            continue
        if not isinstance(audit, dict):
            missing_caps.append(identifier)
            continue
        decoded = deepcopy(audit)
        _expand_role_input_audit(decoded)
        body = decoded.get("request_body")
        if (
            decoded.get("status") == "audit_unavailable_or_corrupt"
            or not isinstance(body, dict)
            or obs.receipt_state(row) != "confirmed"
            or identifier not in budget_rows
            or decoded.get("request_body_bytes")
            != budget_rows[identifier].get("request_body_bytes")
        ):
            missing_caps.append(identifier)
            continue
        expected_hash = budget_rows[identifier].get("request_body_sha256")
        if not isinstance(expected_hash, str) or not expected_hash:
            missing_ledger_hashes.append(identifier)
            # Historical matched records did not reserve a request digest.
            # Preserve their qualified observations, never their bounded-wire credit.
            if record.get("matched_arm_admission") is not None:
                missing_caps.append(identifier)
                continue
        elif expected_hash != decoded.get("request_body_sha256"):
            contradictory_ledger_hashes.append(identifier)
            missing_caps.append(identifier)
            continue
        cap = body.get("max_output_tokens")
        if _integer(cap) and cap:
            cap_values[identifier] = cap
        else:
            missing_caps.append(identifier)
        if role not in ("investigator", "skeptic"):
            continue
        raw_context = body.get("input")
        if not isinstance(raw_context, str):
            continue
        role_context_bytes += len(raw_context.encode("utf-8"))
        role_context_count += 1
        try:
            context = json.loads(raw_context)
        except ValueError:
            continue
        if not isinstance(context, dict):
            continue
        role_context_parsed += 1
        projection = _attention_wire_counts(context)
        if projection is not None:
            attention_counts.update(projection)
            attention_observed += 1
        observed, complete, statuses, status_complete, unclassified = _retrieval_wire_counts(
            context
        )
        retrieval.update(observed)
        retrieval_statuses.update(statuses)
        retrieval_unclassified += unclassified
        if complete:
            retrieval_context_observed += 1
        if status_complete:
            retrieval_status_contexts += 1
    excess = sorted(key for key, value in cap_values.items() if value > output_limit)
    return {
        "observed_dispatch_output_caps": cap_values,
        "unverified_dispatch_output_cap_ids": sorted(set(missing_caps)),
        "dispatch_caps_above_reservation": excess,
        "all_dispatch_caps_observed": (
            bool(cap_values) and not missing_caps and not gap and complete_inventory
        ),
        "role_context_bytes_known": role_context_bytes,
        "role_context_bytes": (
            role_context_bytes
            if role_context_count == role_attempt_count
            and not gap
            and complete_inventory
            and role_context_count
            else None
        ),
        "role_context_attempts_observed": role_context_count,
        "role_context_attempts_parsed": role_context_parsed,
        "attention_projection_counts": (
            dict(attention_counts)
            if attention_observed
            and attention_observed == role_attempt_count
            and not gap
            and complete_inventory
            else None
        ),
        "attention_projection_counts_known": dict(attention_counts) if attention_observed else None,
        "attention_projection_attempts_observed": attention_observed,
        "attention_projection_qualification": (
            "Confirmed saved-wire projection occurrences, not unique obligations or scientific "
            "closure; active count is before wire budget, wire count is the actual ledger array. "
            "Absent or partially observed projection is unknown, not zero."
        ),
        "request_ledger_hash_missing_ids": sorted(set(missing_ledger_hashes)),
        "request_ledger_hash_contradiction_ids": sorted(set(contradictory_ledger_hashes)),
        "retrieval_status_occurrences": dict(retrieval_statuses),
        "retrieval_status_context_attempts_observed": retrieval_status_contexts,
        "retrieval_status_occurrences_complete": (
            bool(retrieval_status_contexts)
            and retrieval_status_contexts == role_attempt_count
            and not gap
            and complete_inventory
        ),
        "retrieval_unclassified_occurrences": retrieval_unclassified,
        "retrieval_outcome_occurrences": dict(retrieval),
        "retrieval_context_attempts_observed": retrieval_context_observed,
        "retrieval_outcome_occurrences_complete": (
            bool(retrieval_context_observed)
            and retrieval_context_observed == role_attempt_count
            and not gap
            and complete_inventory
        ),
        "retrieval_qualification": (
            "Classified dependency outcomes and raw statuses are distinct wire occurrences. "
            "Counts may be partial; absent, unparsed or unclassified inventory is not a known zero. "
            "Historical requests without independent ledger hashes remain qualified observations."
        ),
    }


def _process_diagnostics(record: dict[str, Any]) -> dict[str, Any]:
    """Descriptive process observations, not independent scientific judgments."""
    decisions: Counter[str] = Counter()
    schedules: Counter[str] = Counter()
    opportunities: Counter[str] = Counter()
    attempt_outcomes: Counter[str] = Counter()
    identities: Counter[tuple[str, str]] = Counter()
    methods: set[str] = set()
    for artifact in record.get("artifacts", []):
        decision = artifact.get("coordinator_decision")
        if isinstance(decision, str):
            decisions[decision] += 1
        method = artifact.get("method")
        if isinstance(method, str) and method.strip():
            methods.add(method.strip())
        schedule = artifact.get("adaptive_schedule") or {}
        state = schedule.get("state")
        if isinstance(state, str):
            schedules[state] += 1
        checkpoint = artifact.get("iteration_checkpoint") or {}
        adaptive = (checkpoint.get("proposal") or {}).get("adaptive") or {}
        selected = adaptive.get("selected") or {}
        mode = selected.get("mode")
        if isinstance(mode, str):
            opportunities[mode] += 1
        attempt = adaptive.get("attempt") or {}
        outcome, identity = attempt.get("outcome"), attempt.get("identity")
        if isinstance(outcome, str):
            attempt_outcomes[outcome] += 1
            if outcome in ("blocked", "stalled") and isinstance(identity, str):
                identities[(str(artifact.get("strategy_id")), identity)] += 1
    obligations: Counter[str] = Counter()
    for item in record.get("prior_session_obligations", []):
        if isinstance(item, dict):
            status = item.get("status")
            if isinstance(status, str):
                obligations[status] += 1
    return {
        "coordinator_decisions": dict(decisions),
        "saved_scheduler_states": dict(schedules),
        "selected_opportunity_modes": dict(opportunities),
        "skeptic_reported_outcomes": dict(attempt_outcomes),
        "repeated_reported_blocked_or_stalled": sum(max(0, n - 1) for n in identities.values()),
        "distinct_exact_method_texts": len(methods),
        "starting_obligation_scientific_status": dict(obligations),
        "qualification": (
            "Saved process diagnostics; text diversity and reported stalls are not "
            "independent scientific validity, novelty or semantic diversity."
        ),
    }


def bind_saved_run(
    protocol: dict[str, Any],
    *,
    expected_protocol_sha256: str,
    arm: str,
    seed: int,
    admission: dict[str, Any],
    result: dict[str, Any],
) -> dict[str, Any]:
    """Bind exact saved output to previously frozen controls; passive only."""
    if "matched_arm_admission" in admission or "matched_arm_admission" in result:
        raise ValueError("Bounded arms require registered physical-slot accounting")
    rebuilt = freeze_protocol(
        admission,
        case_sha256=protocol["case_sha256"],
        starting_state_sha256=protocol["starting_state_sha256"],
        access_sha256=protocol["access_sha256"],
        arms=list(protocol["arms"]),
        seeds=protocol["seeds"],
        reviewer_seed=protocol["reviewer_seed"],
        version=protocol["version"],
    )
    if rebuilt != protocol or protocol["sha256"] != expected_protocol_sha256:
        raise ValueError("Changed or unregistered experiment protocol")
    if arm not in protocol["arms"] or type(seed) is not int or seed not in protocol["seeds"]:
        raise ValueError("Unregistered trial arm or seed")
    profile = profiles()[arm]
    profile.verify_saved(admission)
    profile.verify_saved(result)
    if profile.iteration:
        frozen = admission.get("iteration_policy_config")
        if (
            not isinstance(frozen, dict)
            or frozen.get("candidate_limit") != 6
            or frozen.get("repeat_limit") != 1
            or (
                protocol["version"] in (VERSION_V2, VERSION_V3)
                and frozen.get("repeat_matching") != protocol["iteration_repeat_matching"][arm]
            )
            or frozen != result.get("iteration_policy_config")
        ):
            raise ValueError("Saved adaptive thresholds differ from the frozen arm")
    if protocol["version"] == VERSION_V3:
        expected = protocol["verification_dependency_version"][arm]
        _verify_verification_version(admission, expected)
        _verify_verification_version(result, expected)
    if (
        not isinstance(admission.get("id"), str)
        or not admission["id"]
        or admission["id"] != result.get("id")
        or result.get("status") not in TERMINAL
        or _controls(admission) != _controls(result)
        or result.get("model_change_history")
    ):
        raise ValueError("Run identity, terminal state or frozen controls differ")
    usage = account_usage(result)
    budget = _controls(result)["hard_budget"]
    wire = _wire_diagnostics(result, budget["output_tokens_per_call"])
    bounds = usage["bounds"]
    output_overruns = [
        row["call_id"]
        for row in result["hard_budget_ledger"]["calls"]
        if row["status"] == "settled" and row["output_tokens"] > budget["output_tokens_per_call"]
    ]
    elapsed = None
    try:
        start = datetime.fromisoformat(admission["started_at"])
        end = datetime.fromisoformat(result["updated_at"])
        if start.tzinfo is not None and end.tzinfo is not None and end >= start:
            elapsed = (end - start).total_seconds()
    except (KeyError, ValueError, TypeError):
        pass
    exceeded = (
        bool(output_overruns)
        or (elapsed is not None and elapsed > admission["duration_limit_minutes"] * 60)
        or bounds["calls_including_unknown"] > budget["call_limit"]
        or bounds["input_tokens_used_or_reserved"] > budget["input_token_limit"]
        or bounds["cost_usd_used_or_reserved"] > budget["cost_limit_usd"]
    )
    body = {
        "version": protocol["version"],
        "protocol_sha256": expected_protocol_sha256,
        "arm": arm,
        "seed": seed,
        "run_id": result["id"],
        "status": result["status"],
        "admission_sha256": rq.freeze(admission),
        "saved_output_sha256": rq.freeze(result),
        "usage": usage,
        "budget_exceeded": exceeded,
        "output_overrun_call_ids": output_overruns,
        "wall_seconds": elapsed,
        "wall_cap_verified": elapsed is not None,
        "dispatch_output_cap_verified": (
            wire["all_dispatch_caps_observed"] and not wire["dispatch_caps_above_reservation"]
        ),
        "wire_diagnostics": wire,
        "process_diagnostics": _process_diagnostics(result),
        "confirmatory_eligible": False,
    }
    if protocol["version"] == VERSION_V3:
        body["verification_dependency_version"] = protocol["verification_dependency_version"][arm]
    return {**body, "sha256": rq.freeze(body)}


def account_registered_arm(
    admission: dict[str, Any],
    result: dict[str, Any],
    *,
    expected_marker_digest: str,
) -> dict[str, Any]:
    """Passive accounting for a real claimed slot, without cross-arm equivalence.

    Existing v1–v3 comparison remains intentionally ineligible for isolated
    physical projects. Actual provider receipts and independent reviewer costs
    remain distinct from the registry and the pre-dispatch budget.
    """
    from sigma import rq_bounded_admission as bounded

    _require_queued(admission)
    marker = bounded.validate_saved_arm(admission, admission["project_path"], check_deadline=False)
    final_marker = bounded.validate_saved_arm(result, result["project_path"], check_deadline=False)
    if (
        marker != final_marker
        or marker["admission_digest"] != expected_marker_digest
        or result.get("status") not in TERMINAL
        or _controls(admission) != _controls(result)
    ):
        raise ValueError("Changed registered bounded arm or admission controls")
    ledger = result["hard_budget_ledger"]
    limits = marker["limits"]
    usage = account_usage(result)
    bounds = usage["bounds"]
    overruns = [
        row["call_id"]
        for row in ledger["calls"]
        if row["status"] == "settled" and row["output_tokens"] > row["output_token_reservation"]
    ]
    start = datetime.fromisoformat(admission["started_at"])
    end = datetime.fromisoformat(result["updated_at"])
    deadline = datetime.fromisoformat(marker["deadline_at"])
    if start.tzinfo is None or end.tzinfo is None or end < start or deadline <= start:
        raise ValueError("Invalid bounded arm wall-clock inventory")
    elapsed = (end - start).total_seconds()
    cap_exceeded = (
        bool(overruns)
        or bool(ledger.get("strict_integrity_error"))
        or end > deadline
        or elapsed > admission["duration_limit_minutes"] * 60
        or bounds["calls_including_unknown"] > limits["call_limit"]
        or bounds["input_tokens_used_or_reserved"] > limits["input_token_limit"]
        or bounds["cost_usd_used_or_reserved"] > limits["cost_limit_usd"]
        or (
            "total_output_token_limit" in limits
            and bounds["output_tokens_used_or_reserved"] > limits["total_output_token_limit"]
        )
    )
    wire = _wire_diagnostics(result, limits["output_tokens_per_call"])
    durable_rows = {
        row["call_id"]: {
            "purpose": row.get("purpose"),
            "request_body_sha256": row.get("request_body_sha256"),
            "request_body_bytes": row.get("request_body_bytes"),
            "output_token_reservation": row.get("output_token_reservation"),
            "status": row["status"],
        }
        for row in ledger["calls"]
    }
    exact_reservation_inventory = all(
        row["purpose"] in {"role", "supervisor", "obligation_curation"}
        and _digest(row["request_body_sha256"])
        and _integer(row["request_body_bytes"])
        and _integer(row["output_token_reservation"])
        and 0 < row["output_token_reservation"] <= limits["output_tokens_per_call"]
        for row in durable_rows.values()
    )
    body = {
        "version": "rq-registered-arm-accounting-v1",
        "slot_id": marker["slot_id"],
        "marker_sha256": expected_marker_digest,
        "manifest_sha256": marker["manifest_digest"],
        "admission_sha256": rq.freeze(admission),
        "saved_output_sha256": rq.freeze(result),
        "status": result["status"],
        "usage": usage,
        "strict_integrity_error": ledger.get("strict_integrity_error"),
        "budget_exceeded": cap_exceeded,
        "output_overrun_call_ids": overruns,
        "wall_seconds": elapsed,
        "available_wall_seconds": (deadline - start).total_seconds(),
        "wire_diagnostics": wire,
        "durable_reservation_inventory_complete": exact_reservation_inventory,
        "durable_reservations": durable_rows,
        "matched_comparison_eligible": False,
        "confirmatory_eligible": False,
    }
    return {**body, "sha256": rq.freeze(body)}


def bind_registered_run(
    bridge: dict[str, Any],
    *,
    expected_bridge_sha256: str,
    plan: dict[str, Any],
    expected_plan_sha256: str,
    baseline_admission: dict[str, Any],
    case: dict[str, Any],
    fixture_sha256: str,
    queued_by_slot: dict[str, dict[str, Any]],
    consent: dict[str, Any],
    pilot_slot_id: str,
    admission: dict[str, Any],
    result: dict[str, Any],
) -> dict[str, Any]:
    """Bind a claimed physical arm to an independently retained mock fixture plan.

    V4 does not normalize or mutate the saved records and never upgrades legacy
    V3 eligibility or grants authority to launch an empirical experiment.
    """
    from sigma import rq_bounded_admission as bounded
    from sigma.rq_matched_comparator import scientific_starting_input
    from sigma.rq_public_pilot_registry import validate_logical_projection

    projection = validate_logical_projection(
        bridge,
        expected_bridge_sha256,
        plan=plan,
        expected_plan_sha256=expected_plan_sha256,
        baseline_admission=baseline_admission,
        case=case,
        fixture_sha256=fixture_sha256,
        queued_by_slot=queued_by_slot,
        consent=consent,
        transport_mode="mock_fixture_only",
    )
    slots = [row for row in bridge["slots"] if row["pilot_slot_id"] == pilot_slot_id]
    if len(slots) != 1:
        raise ValueError("Unregistered or duplicate physical fixture slot")
    slot = slots[0]
    template = queued_by_slot[pilot_slot_id]
    marker = bounded.validate_marker(slot["registry_marker"])
    _require_queued(admission)
    if (
        slot["queued_template_sha256"] != rq.freeze(template)
        or admission.get(bounded.KEY) != marker
        or result.get(bounded.KEY) != marker
        or _controls(template) != _controls(admission)
        or scientific_starting_input(template) != scientific_starting_input(admission)
    ):
        raise ValueError("Physical admission differs from the independently frozen fixture")
    preview_start = datetime.fromisoformat(template["started_at"])
    actual_start = datetime.fromisoformat(admission["started_at"])
    deadline = datetime.fromisoformat(marker["deadline_at"])
    if (
        preview_start.tzinfo is None
        or actual_start.tzinfo is None
        or not preview_start <= actual_start < deadline
    ):
        raise ValueError("Physical admission extended or changed the frozen wall-time window")
    profile = profiles()[slot["arm"]]
    profile.verify_saved(admission)
    profile.verify_saved(result)
    expected_version = expected_verification_versions([slot["arm"]])[slot["arm"]]
    _verify_verification_version(admission, expected_version)
    _verify_verification_version(result, expected_version)
    accounting = account_registered_arm(
        admission, result, expected_marker_digest=marker["admission_digest"]
    )
    body = {
        "version": VERSION_V4,
        "mode": "mock_fixture_only",
        "bridge_sha256": expected_bridge_sha256,
        "plan_sha256": expected_plan_sha256,
        "fixture_sha256": fixture_sha256,
        "logical_projection_sha256": projection["sha256"],
        "pilot_slot_id": pilot_slot_id,
        "arm": slot["arm"],
        "seed": slot["seed"],
        "run_id": result["id"],
        "physical_protocol_sha256": slot["physical_protocol_sha256"],
        "queued_template_sha256": slot["queued_template_sha256"],
        "registry_marker_sha256": marker["admission_digest"],
        "registry_manifest_sha256": marker["manifest_digest"],
        "verification_dependency_version": expected_version,
        "registered_accounting": accounting,
        "process_diagnostics": _process_diagnostics(result),
        "registered_fixture_binding_verified": True,
        "production_launch_authorized": False,
        "matched_v3_comparison_eligible": False,
        "confirmatory_eligible": False,
    }
    return {**body, "sha256": rq.freeze(body)}
