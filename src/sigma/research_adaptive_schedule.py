"""Adaptive scheduling decisions at an already accepted pair boundary.

No model calls, scientific verdicts, budget mutations or additional strategies.
Use existing branch status values for compatibility; schedule state separately
describes an intentionally parked or exhausted branch.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sigma.research_iteration import ReopeningCondition

VERSION = "adaptive-schedule-v1"


def enabled(record: Mapping[str, Any]) -> bool:
    return record.get("adaptive_schedule_version") == VERSION


def after_pair(
    checkpoint: Mapping[str, Any],
    *,
    question: str | None,
    cycle: int,
    cycle_limit: int,
    remaining_calls: int,
    guidance_ids: list[str],
) -> dict[str, Any]:
    """Consume a validated B checkpoint; never rerank or grant funding."""
    selected = checkpoint.get("selected")
    basis = checkpoint.get("basis_step_ids")
    if (
        not isinstance(basis, list)
        or len(basis) != 2
        or any(not isinstance(identifier, str) or not identifier for identifier in basis)
    ):
        raise ValueError("Invalid scheduling basis")
    result: dict[str, Any] = {
        "version": VERSION,
        "basis_step_ids": list(basis),
        "cycle": cycle,
        "redistribution": False,
    }
    if cycle >= cycle_limit or remaining_calls < 2:
        return {**result, "state": "budget_exhausted", "reason": "configured_pair_or_call_ceiling"}
    if question:
        if not isinstance(selected, dict) or selected.get("question") != question:
            raise ValueError("Selected scheduling question does not match accepted checkpoint")
        return {
            **result,
            "state": "continue",
            "reason": "accepted_opportunity",
            "candidate_id": selected["candidate_id"],
            "mode": selected["mode"],
            "question": question,
        }
    if selected is not None:
        raise ValueError("Invalid empty scheduling opportunity")
    reason = checkpoint.get("terminal_reason")
    if reason not in {"evidence_unavailable", "exhausted", "objective_reported"}:
        raise ValueError("Unknown adaptive terminal reason")
    raw = checkpoint.get("reopening")
    if not isinstance(raw, dict):
        raise ValueError("Missing adaptive reopening condition")
    reopening = ReopeningCondition(**raw)
    return {
        **result,
        "state": "parked" if reason == "evidence_unavailable" else "exhausted",
        "reason": reason,
        "reopening": {
            "dependency_id": reopening.dependency_id,
            "condition_fingerprint": reopening.condition_fingerprint,
            "description": reopening.description,
        },
        "observed_guidance_ids": sorted(set(guidance_ids)),
    }


def human_reopening(
    record: Mapping[str, Any],
    branch: Mapping[str, Any],
    guidance: list[dict[str, Any]],
    *,
    time_remaining: bool,
) -> dict[str, Any] | None:
    """Only fresh, already-authorized guidance can reopen this initial policy.

    Changed source and peer conditions require separate verified provenance
    adapters. A pending provider attempt cannot be abandoned by this helper.
    """
    decision = branch.get("adaptive_schedule")
    if (
        not enabled(record)
        or record.get("status") not in {"queued", "running"}
        or record.get("turn_limit_stop_requested")
        or record.get("provider_usage_limited")
        or branch.get("status") != "ended"
        or not isinstance(decision, dict)
        or decision.get("state") != "parked"
        or decision.get("cycle") != branch.get("cycle")
        or branch.get("pending_investigation") is not None
        or branch.get("pending_skeptic") is not None
        or branch["cycle"] >= record["cycle_limit"]
        or record["call_limit"] - record["calls_used"] < 2
        or not time_remaining
    ):
        return None
    hard = record.get("hard_budget_ledger")
    if isinstance(hard, dict) and hard.get("blocked_reason"):
        return None
    seen = set(decision.get("observed_guidance_ids", []))
    fresh = [
        item["intervention_id"]
        for item in guidance
        if isinstance(item.get("intervention_id"), str)
        and item["intervention_id"] not in seen
        and isinstance(item.get("text"), str)
        and item["text"].strip()
    ]
    if not fresh:
        return None
    return {
        **decision,
        "state": "reopened",
        "reopening_reason": "fresh_targeted_human_guidance",
        "reopening_intervention_ids": sorted(set(fresh)),
        "observed_guidance_ids": sorted(seen | set(fresh)),
    }


def parked(branch: Mapping[str, Any]) -> bool:
    state = branch.get("adaptive_schedule")
    return (
        branch.get("status") == "ended"
        and isinstance(state, dict)
        and state.get("state") == "parked"
    )
