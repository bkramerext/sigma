"""Read-only bridge for reassessing an accepted proposal after a finite ceiling edit."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sigma.research_adaptive_iteration_records import selected_question
from sigma.research_adaptive_schedule import VERSION, after_pair, enabled
from sigma.research_iteration_checkpoints import accepted_pair, restore_proposal


def never_dispatched(step: Mapping[str, Any]) -> bool:
    audit = step.get("provider_input_audit")
    return (
        step.get("status") == "failed"
        and step.get("failure_kind") in {"budget_denied", "funding_wait_pre_dispatch"}
        and step.get("attempt_status") == "not_dispatched"
        and isinstance(audit, dict)
        and audit.get("status") == "prepared_before_dispatch"
    )


def reassess_budget_stop(
    record: Mapping[str, Any], branch: Mapping[str, Any]
) -> dict[str, Any] | None:
    """Recover a saved opportunity, not a new scientific judgment or funding grant.

    The old ceiling took precedence over the accepted proposal at commit time.
    Re-evaluate that exact proposal only when another configured pair now fits
    the roster. Callers still own explicit Resume and all actual admission.
    """
    saved = branch.get("adaptive_schedule")
    cycle = branch.get("cycle")
    limit = record.get("cycle_limit")
    sid = branch.get("strategy_id")
    if (
        not enabled(record)
        or branch.get("status") != "ended"
        or branch.get("last_decision") != "stop_budget_exhausted"
        or branch.get("pending_investigation") is not None
        or branch.get("pending_skeptic") is not None
        or not isinstance(saved, dict)
        or saved.get("version") != VERSION
        or saved.get("state") != "budget_exhausted"
        or saved.get("reason") != "configured_pair_or_call_ceiling"
        or saved.get("redistribution") is not False
        or saved.get("cycle") != cycle
        or type(cycle) is not int
        or type(limit) is not int
        or not 0 < cycle < limit
        or not isinstance(sid, str)
    ):
        return None
    artifacts = branch.get("artifacts")
    if not isinstance(artifacts, list) or not artifacts:
        return None
    matches = [
        row
        for row in record.get("artifacts", [])
        if isinstance(row, dict)
        and row.get("id") == artifacts[-1]
        and row.get("strategy_id") == sid
        and row.get("strategy_cycle") == cycle
    ]
    if len(matches) != 1 or matches[0].get("adaptive_schedule") != saved:
        return None
    checkpoint = matches[0].get("iteration_checkpoint")
    if not isinstance(checkpoint, dict):
        return None
    roles = ("investigator", "skeptic")
    accepted: dict[tuple[str, int], dict[str, Any]] = {}
    later_attempts = []
    for step in record.get("steps", []):
        if not isinstance(step, dict) or step.get("strategy_id") != sid:
            continue
        role, step_cycle = step.get("role"), step.get("cycle")
        if role not in roles:
            continue
        if type(step_cycle) is not int or not 1 <= step_cycle <= cycle + 1:
            return None
        if step_cycle > cycle:
            if role != "investigator" or step.get("status") not in {
                "failed",
                "interrupted",
                "incomplete",
            }:
                return None
            later_attempts.append(step)
            continue
        if step.get("status") != "completed":
            continue
        slot = (role, step_cycle)
        if (
            slot in accepted
            or step.get("attempt_status") == "not_dispatched"
            or not isinstance(step.get("id"), str)
            or not step["id"]
        ):
            return None
        accepted[slot] = step
    if set(accepted) != {(role, n) for role in roles for n in range(1, cycle + 1)}:
        return None
    investigator, skeptic = (accepted[(role, cycle)] for role in roles)
    basis = [investigator["id"], skeptic["id"]]
    if (
        len(set(basis)) != 2
        or saved.get("basis_step_ids") != basis
        or checkpoint.get("investigator_step_id") != basis[0]
        or checkpoint.get("skeptic_step_id") != basis[1]
    ):
        return None
    try:
        pair = accepted_pair(
            record,
            {
                **branch,
                "pending_investigation": investigator["output"],
                "pending_skeptic": skeptic["output"],
            },
            record["id"],
            cycle,
        )
        proposal = checkpoint["proposal"]
        restore_proposal(pair, proposal)
        adaptive = proposal["adaptive"]
        question = selected_question(pair, adaptive)
        # This is a counterfactual classification of the saved proposal, not
        # reservation of two additional calls. Native admission remains final.
        decision = after_pair(
            adaptive,
            question=question,
            cycle=cycle,
            cycle_limit=cycle + 1,
            remaining_calls=2,
            guidance_ids=[
                item["id"]
                for item in record.get("interventions", [])
                if isinstance(item, dict)
                and isinstance(item.get("id"), str)
                and any(
                    isinstance(delivery, dict)
                    and delivery.get("strategy_id") == sid
                    and delivery.get("role") == "investigator"
                    and delivery.get("status") != "queued"
                    for delivery in item.get("deliveries", [])
                )
            ],
        )
    except (KeyError, TypeError, ValueError):
        return None
    # No future attempted role can be relabeled as a scientific skip.
    if later_attempts and decision["state"] != "continue":
        return None
    return {
        **decision,
        "extension_basis_artifact_id": matches[0]["id"],
        "requires_protocol_recovery": any(
            not never_dispatched(step) for step in later_attempts
        ),
    }
