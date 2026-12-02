"""Adaptive scheduling decisions at an already accepted pair boundary.

No model calls, scientific verdicts, budget mutations or additional strategies.
Use existing branch status values for compatibility; schedule state separately
describes an intentionally parked or exhausted branch.
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from sigma.research_adaptive_iteration_records import selected_question
from sigma.research_budget import budget_diagnostics
from sigma.research_iteration import ReopeningCondition
from sigma.research_iteration_checkpoints import accepted_pair, restore_proposal

VERSION = "adaptive-schedule-v1"
MAX_REJECTED_PREVIEW_FINGERPRINTS = 128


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
        raise TypeError("Missing adaptive reopening condition")
    reopening = ReopeningCondition(**raw)
    questions = [
        row["question"]
        for row in checkpoint.get("candidates", [])
        if isinstance(row, dict)
        and isinstance(row.get("question"), str)
        and isinstance(row.get("dependency"), dict)
        and row["dependency"] == raw
        and any(
            review.get("candidate_id") == row.get("candidate_id")
            and review.get("disposition") == "blocked"
            for review in checkpoint.get("reviews", [])
        )
    ]
    return {
        **result,
        "blocked_question": questions[0] if questions else None,
        "state": "parked" if reason == "evidence_unavailable" else "exhausted",
        "reason": reason,
        "reopening": {
            "dependency_id": reopening.dependency_id,
            "condition_fingerprint": reopening.condition_fingerprint,
            "description": reopening.description,
        },
        "observed_guidance_ids": sorted(set(guidance_ids)),
    }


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
    accepted = {}
    for step in record.get("steps", []):
        if not isinstance(step, dict) or step.get("strategy_id") != sid:
            continue
        role, step_cycle = step.get("role"), step.get("cycle")
        if role not in roles:
            continue
        if type(step_cycle) is not int or not 1 <= step_cycle <= cycle:
            # A later attempted role must use ordinary protocol recovery.
            return None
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
    return {**decision, "extension_basis_artifact_id": matches[0]["id"]}


@dataclass(frozen=True, slots=True)
class ReopeningAdmission:
    """Immutable, identity-free lifecycle/ceiling facts; never grants funding."""

    enabled: bool
    session_running: bool
    stop_requested: bool
    provider_limited: bool
    branch_parked: bool
    pending_role: bool
    remaining_pairs: int
    remaining_calls: int
    time_remaining: bool
    hard_budget_permits_pair: bool

    def __post_init__(self) -> None:
        if any(
            type(value) is not bool
            for value in (
                self.enabled,
                self.session_running,
                self.stop_requested,
                self.provider_limited,
                self.branch_parked,
                self.pending_role,
                self.time_remaining,
                self.hard_budget_permits_pair,
            )
        ) or any(type(value) is not int for value in (self.remaining_pairs, self.remaining_calls)):
            raise ValueError("Invalid reopening admission facts")

    def eligible(self) -> bool:
        return (
            self.enabled
            and self.session_running
            and not self.stop_requested
            and not self.provider_limited
            and self.branch_parked
            and not self.pending_role
            and self.remaining_pairs > 0
            and self.remaining_calls >= 2
            and self.time_remaining
            and self.hard_budget_permits_pair
        )


def reopening_admission(
    record: Mapping[str, Any], branch: Mapping[str, Any], *, time_remaining: bool
) -> ReopeningAdmission:
    """Adapt authoritative session state to a detached pure scheduling input."""
    decision = branch.get("adaptive_schedule")
    hard = record.get("hard_budget_ledger")
    permits_pair = True
    if isinstance(hard, dict):
        try:
            budget = budget_diagnostics(hard)
            permits_pair = (
                not hard.get("blocked_reason")
                and budget["remaining_call_slots"] >= 2
                and budget["remaining_input_tokens"] > 0
                and budget["remaining_cost_bound_usd"] > 0
            )
        except (KeyError, TypeError, ValueError):
            permits_pair = False
    cycle = branch.get("cycle")
    limit, used, call_limit = (
        record.get("cycle_limit"),
        record.get("calls_used"),
        record.get("call_limit"),
    )
    return ReopeningAdmission(
        enabled=enabled(record),
        session_running=record.get("status") in {"queued", "running"},
        stop_requested=bool(record.get("turn_limit_stop_requested")),
        provider_limited=bool(record.get("provider_usage_limited")),
        branch_parked=(
            branch.get("status") == "ended"
            and isinstance(decision, dict)
            and decision.get("state") == "parked"
            and decision.get("cycle") == cycle
        ),
        pending_role=(
            branch.get("pending_investigation") is not None
            or branch.get("pending_skeptic") is not None
        ),
        remaining_pairs=limit - cycle if type(limit) is int and type(cycle) is int else 0,
        remaining_calls=call_limit - used if type(call_limit) is int and type(used) is int else 0,
        time_remaining=time_remaining,
        hard_budget_permits_pair=permits_pair,
    )


def reopening_eligible(
    record: Mapping[str, Any], branch: Mapping[str, Any], *, time_remaining: bool
) -> bool:
    """Common lifecycle and ceiling guard; no new funding or role permission."""
    return reopening_admission(record, branch, time_remaining=time_remaining).eligible()


def _fresh_reopening_state(decision: Mapping[str, Any]) -> dict[str, Any]:
    """Retain the parked dependency and rejected previews, not the last attempt's basis."""
    return {
        key: deepcopy(value)
        for key, value in decision.items()
        if key
        not in {
            "question",
            "reopening_reason",
            "reopening_intervention_ids",
            "reopening_condition_fingerprints",
            "reopening_qualification",
            "repark_reason",
        }
    }


@dataclass(frozen=True, slots=True)
class HumanReopeningFacts:
    admission: ReopeningAdmission
    observed_ids: frozenset[str]
    authorized_ids: frozenset[str]

    def __post_init__(self) -> None:
        if not isinstance(self.admission, ReopeningAdmission) or any(
            not isinstance(ids, frozenset) or any(not isinstance(item, str) for item in ids)
            for ids in (self.observed_ids, self.authorized_ids)
        ):
            raise ValueError("Invalid human reopening facts")


@dataclass(frozen=True, slots=True)
class EvidenceReopeningFacts:
    admission: ReopeningAdmission
    scope_matches: bool
    question: str | None
    condition_fingerprint: str
    delivered_fingerprints: frozenset[str]
    rejected_fingerprints: frozenset[str]
    rejected_history_full: bool
    all_matches_delivered: bool

    def __post_init__(self) -> None:
        if (
            not isinstance(self.admission, ReopeningAdmission)
            or any(
                type(value) is not bool
                for value in (
                    self.scope_matches,
                    self.rejected_history_full,
                    self.all_matches_delivered,
                )
            )
            or (self.question is not None and not isinstance(self.question, str))
            or not isinstance(self.condition_fingerprint, str)
            or any(
                not isinstance(items, frozenset) or any(not isinstance(item, str) for item in items)
                for items in (self.delivered_fingerprints, self.rejected_fingerprints)
            )
            or len(self.rejected_fingerprints) > MAX_REJECTED_PREVIEW_FINGERPRINTS
        ):
            raise ValueError("Invalid evidence reopening facts")


@dataclass(frozen=True, slots=True)
class ReopeningProposal:
    reason: str
    question: str | None = None
    intervention_ids: tuple[str, ...] = ()
    observed_ids: tuple[str, ...] = ()
    condition_fingerprints: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if any(
            not isinstance(items, tuple)
            or any(not isinstance(item, str) for item in items)
            or tuple(sorted(set(items))) != items
            for items in (self.intervention_ids, self.observed_ids, self.condition_fingerprints)
        ):
            raise ValueError("Invalid reopening proposal identities")
        if self.reason == "fresh_targeted_human_guidance":
            if (
                not self.intervention_ids
                or not set(self.intervention_ids) <= set(self.observed_ids)
                or self.question is not None
                or self.condition_fingerprints
            ):
                raise ValueError("Invalid guidance reopening proposal")
        elif self.reason == "matching_dependency_available_in_final_context_preview":
            if (
                not isinstance(self.question, str)
                or not self.question
                or not self.condition_fingerprints
                or self.intervention_ids
                or self.observed_ids
            ):
                raise ValueError("Invalid evidence reopening proposal")
        else:
            raise ValueError("Unknown reopening proposal reason")


def human_reopening_facts(
    admission: ReopeningAdmission, decision: Mapping[str, Any], guidance: list[dict[str, Any]]
) -> HumanReopeningFacts:
    return HumanReopeningFacts(
        admission,
        frozenset(decision.get("observed_guidance_ids", [])),
        frozenset(
            item["intervention_id"]
            for item in guidance
            if isinstance(item.get("intervention_id"), str)
            and isinstance(item.get("text"), str)
            and item["text"].strip()
        ),
    )


def propose_human_reopening(facts: HumanReopeningFacts) -> ReopeningProposal | None:
    fresh = facts.authorized_ids - facts.observed_ids
    if not facts.admission.eligible() or not fresh:
        return None
    return ReopeningProposal(
        "fresh_targeted_human_guidance",
        intervention_ids=tuple(sorted(fresh)),
        observed_ids=tuple(sorted(facts.observed_ids | fresh)),
    )


def apply_reopening(decision: Mapping[str, Any], proposal: ReopeningProposal) -> dict[str, Any]:
    """Persistence adapter: the caller owns and replaces the saved schedule."""
    result = {
        **_fresh_reopening_state(decision),
        "state": "reopened",
        "reopening_reason": proposal.reason,
    }
    if proposal.reason == "fresh_targeted_human_guidance":
        result["reopening_intervention_ids"] = list(proposal.intervention_ids)
        result["observed_guidance_ids"] = list(proposal.observed_ids)
    else:
        result["question"] = proposal.question
        result["reopening_condition_fingerprints"] = list(proposal.condition_fingerprints)
        result["reopening_qualification"] = (
            "Preview only; actual provider delivery remains unverified."
        )
    return result


def human_reopening(
    record: Mapping[str, Any],
    branch: Mapping[str, Any],
    guidance: list[dict[str, Any]],
    *,
    time_remaining: bool,
) -> dict[str, Any] | None:
    """Compatibility adapter; production policy receives only frozen facts."""
    admission = reopening_admission(record, branch, time_remaining=time_remaining)
    if not admission.eligible():
        return None
    decision = branch["adaptive_schedule"]
    proposal = propose_human_reopening(human_reopening_facts(admission, decision, guidance))
    return apply_reopening(decision, proposal) if proposal is not None else None


def parked(branch: Mapping[str, Any]) -> bool:
    state = branch.get("adaptive_schedule")
    return (
        branch.get("status") == "ended"
        and isinstance(state, dict)
        and state.get("state") == "parked"
    )


def parked_portfolio_disposition(
    record: Mapping[str, Any], *, time_remaining: bool
) -> dict[str, str] | None:
    """Classify an entirely terminal portfolio with an intentionally parked branch.

    Scientific waiting is resumable only while a full pair is still possible.
    Never replace a live branch, a user stop, or a provider-limit recovery.
    This is an observational guard, not a funding or dispatch authorization.
    """
    runs = record.get("strategy_runs", [])
    if (
        not enabled(record)
        or record.get("status") not in {"queued", "running"}
        or record.get("provider_usage_limited")
        or not any(parked(branch) for branch in runs)
        or not all(branch.get("status") == "ended" for branch in runs)
    ):
        return None

    def disposition(status: str, code: str, action: str, message: str) -> dict[str, str]:
        return {
            "status": status,
            "termination_reason_code": code,
            "current_action": action,
            "message": message + " Saved research and reopening conditions are preserved.",
        }

    if not time_remaining:
        return disposition(
            "ended",
            "time_limit_reached",
            "Ended · time ceiling",
            "The time ceiling prevents another research pair.",
        )
    if record.get("turn_limit_stop_requested") or all(
        branch["cycle"] >= record["cycle_limit"] for branch in runs if parked(branch)
    ):
        return disposition(
            "ended",
            "round_limit_reached",
            "Ended · round limit",
            "The configured per-strategy turn ceiling prevents another research pair.",
        )
    if record["call_limit"] - record["calls_used"] < 2:
        return disposition(
            "ended",
            "turn_limit_reached",
            "Ended · turn limit",
            "The remaining shared turn allowance cannot fund a full research pair.",
        )
    hard = record.get("hard_budget_ledger")
    if isinstance(hard, dict):
        try:
            budget = budget_diagnostics(hard)
        except (KeyError, TypeError, ValueError):
            budget = None
        if hard.get("blocked_reason") or budget is None:
            return disposition(
                "paused",
                "budget_limit_reached",
                "Paused · budget reconciliation",
                "The saved budget ledger blocks further dispatch until it can be reconciled.",
            )
        if budget["remaining_call_slots"] < 2:
            return disposition(
                "ended",
                "budget_limit_reached",
                "Ended · budget limit",
                "The hard budget ledger has insufficient call slots for another research pair.",
            )
        if budget["remaining_input_tokens"] <= 0 or budget["remaining_cost_bound_usd"] <= 0:
            return disposition(
                "ended",
                "budget_limit_reached",
                "Ended · budget limit",
                "The hard token or cost ceiling prevents another research pair.",
            )
    return disposition(
        "paused",
        "adaptive_dependencies_parked",
        "Deferred · evidence unavailable",
        "No runnable research direction remains. Saved findings are incomplete; "
        "resume with changed evidence or targeted guidance.",
    )


def evidence_reopening_facts(
    admission: ReopeningAdmission,
    branch: Mapping[str, Any],
    final_context: Mapping[str, Any],
) -> EvidenceReopeningFacts | None:
    """Project the trusted preview into detached facts; no evidence access grant."""
    decision = branch["adaptive_schedule"]
    condition = decision.get("reopening")
    strategy = final_context.get("strategy")
    question = decision.get("blocked_question")
    if not isinstance(condition, dict) or not isinstance(
        condition.get("condition_fingerprint"), str
    ):
        return None
    matches = [
        row
        for row in final_context.get("context_retrieval_results", [])
        if isinstance(row, dict) and row.get("dependency_key") == condition["dependency_id"]
    ]
    delivered = bool(matches) and all(
        row.get("dependency_outcome") == "delivered"
        and isinstance(row.get("condition_fingerprint"), str)
        and isinstance(row.get("source_digest"), str)
        and row["source_digest"]
        and (row.get("passage_ids") or row.get("artifact_id"))
        for row in matches
    )
    return EvidenceReopeningFacts(
        admission=admission,
        scope_matches=(
            isinstance(strategy, dict)
            and strategy.get("id") == branch.get("strategy_id")
            and final_context.get("cycle") == branch["cycle"] + 1
            and isinstance(question, str)
            and bool(question)
            and final_context.get("question") == question
        ),
        question=question if isinstance(question, str) else None,
        condition_fingerprint=condition["condition_fingerprint"],
        delivered_fingerprints=frozenset(
            row["condition_fingerprint"]
            for row in matches
            if isinstance(row.get("condition_fingerprint"), str)
        ),
        rejected_fingerprints=frozenset(decision.get("rejected_preview_fingerprints", [])),
        rejected_history_full=bool(decision.get("rejected_preview_history_full")),
        all_matches_delivered=delivered,
    )


def propose_evidence_reopening(facts: EvidenceReopeningFacts) -> ReopeningProposal | None:
    if (
        not facts.admission.eligible()
        or not facts.scope_matches
        or not facts.question
        or not facts.all_matches_delivered
        or not facts.delivered_fingerprints
        or facts.condition_fingerprint in facts.delivered_fingerprints
        or facts.rejected_history_full
        or facts.delivered_fingerprints <= facts.rejected_fingerprints
    ):
        return None
    return ReopeningProposal(
        "matching_dependency_available_in_final_context_preview",
        question=facts.question,
        condition_fingerprints=tuple(sorted(facts.delivered_fingerprints)),
    )


def evidence_reopening(
    record: Mapping[str, Any],
    branch: Mapping[str, Any],
    final_context: Mapping[str, Any],
    *,
    time_remaining: bool,
) -> dict[str, Any] | None:
    """Compatibility adapter; actual final dispatch must still recheck evidence."""
    admission = reopening_admission(record, branch, time_remaining=time_remaining)
    if not admission.eligible():
        return None
    facts = evidence_reopening_facts(admission, branch, final_context)
    proposal = propose_evidence_reopening(facts) if facts is not None else None
    return apply_reopening(branch["adaptive_schedule"], proposal) if proposal is not None else None


def intentionally_deferred(branch: Mapping[str, Any]) -> bool:
    """Do not treat intentional skipped slots as missing protocol roles."""
    state = branch.get("adaptive_schedule")
    return (
        branch.get("status") == "ended"
        and isinstance(state, dict)
        and state.get("state") in {"parked", "exhausted"}
        and state.get("cycle") == branch.get("cycle")
        and branch.get("pending_investigation") is None
        and branch.get("pending_skeptic") is None
    )


def reopening_pending(branch: Mapping[str, Any], role: str, cycle: int | None) -> bool:
    """The first reopened role must pass final-wire validation before optional work."""
    decision = branch.get("adaptive_schedule")
    return (
        role == "investigator"
        and type(cycle) is int
        and isinstance(decision, dict)
        and decision.get("state") == "reopened"
        and cycle == decision.get("cycle", -1) + 1
    )


@dataclass(frozen=True, slots=True)
class ReopeningWireFacts:
    scope_matches: bool
    question_matches: bool
    reason: str | None
    supplied_guidance: frozenset[str]
    expected_guidance: frozenset[str]
    delivered_fingerprints: frozenset[str]
    expected_fingerprints: tuple[str, ...]
    all_matches_delivered: bool
    rejected_fingerprints: frozenset[str]
    rejected_history_full: bool

    def __post_init__(self) -> None:
        if (
            any(
                type(value) is not bool
                for value in (
                    self.scope_matches,
                    self.question_matches,
                    self.all_matches_delivered,
                    self.rejected_history_full,
                )
            )
            or (self.reason is not None and not isinstance(self.reason, str))
            or any(
                not isinstance(items, frozenset) or any(not isinstance(item, str) for item in items)
                for items in (
                    self.supplied_guidance,
                    self.expected_guidance,
                    self.delivered_fingerprints,
                    self.rejected_fingerprints,
                )
            )
            or not isinstance(self.expected_fingerprints, tuple)
            or any(not isinstance(item, str) for item in self.expected_fingerprints)
            or len(self.rejected_fingerprints) > MAX_REJECTED_PREVIEW_FINGERPRINTS
        ):
            raise ValueError("Invalid final-wire reopening facts")


@dataclass(frozen=True, slots=True)
class ReparkProposal:
    reason: str
    rejected_fingerprints: tuple[str, ...] = ()
    rejected_history_full: bool = False

    def __post_init__(self) -> None:
        if (
            self.reason
            not in {
                "guidance_not_in_final_wire",
                "evidence_not_in_final_wire",
                "unknown_reopening_basis",
            }
            or not isinstance(self.rejected_fingerprints, tuple)
            or any(not isinstance(item, str) for item in self.rejected_fingerprints)
            or tuple(sorted(set(self.rejected_fingerprints))) != self.rejected_fingerprints
            or len(self.rejected_fingerprints) > MAX_REJECTED_PREVIEW_FINGERPRINTS
            or type(self.rejected_history_full) is not bool
            or (
                self.reason != "evidence_not_in_final_wire"
                and (self.rejected_fingerprints or self.rejected_history_full)
            )
        ):
            raise ValueError("Invalid repark proposal")


def reopening_wire_facts(
    branch: Mapping[str, Any], context: Mapping[str, Any]
) -> ReopeningWireFacts | None:
    decision = branch.get("adaptive_schedule")
    if not isinstance(decision, dict) or not reopening_pending(
        branch, "investigator", context.get("cycle")
    ):
        return None
    strategy = context.get("strategy")
    reason = decision.get("reopening_reason")
    matches = []
    if reason == "matching_dependency_available_in_final_context_preview":
        condition = decision["reopening"]
        matches = [
            row
            for row in context.get("context_retrieval_results", [])
            if isinstance(row, dict) and row.get("dependency_key") == condition["dependency_id"]
        ]
    return ReopeningWireFacts(
        scope_matches=isinstance(strategy, dict)
        and strategy.get("id") == branch.get("strategy_id"),
        question_matches=context.get("question") == decision.get("question"),
        reason=reason if isinstance(reason, str) else None,
        supplied_guidance=frozenset(
            item["intervention_id"]
            for item in context.get("human_guidance", [])
            if isinstance(item, dict) and isinstance(item.get("intervention_id"), str)
        ),
        expected_guidance=frozenset(decision.get("reopening_intervention_ids", [])),
        delivered_fingerprints=frozenset(
            row["condition_fingerprint"]
            for row in matches
            if isinstance(row.get("condition_fingerprint"), str)
        ),
        expected_fingerprints=tuple(decision.get("reopening_condition_fingerprints", [])),
        all_matches_delivered=bool(matches)
        and all(
            row.get("dependency_outcome") == "delivered"
            and isinstance(row.get("condition_fingerprint"), str)
            and isinstance(row.get("source_digest"), str)
            and row["source_digest"]
            and (row.get("passage_ids") or row.get("artifact_id"))
            for row in matches
        ),
        rejected_fingerprints=frozenset(decision.get("rejected_preview_fingerprints", [])),
        rejected_history_full=bool(decision.get("rejected_preview_history_full")),
    )


def propose_repark(facts: ReopeningWireFacts) -> ReparkProposal | None:
    if facts.reason == "fresh_targeted_human_guidance":
        if (
            facts.scope_matches
            and facts.expected_guidance
            and facts.expected_guidance <= facts.supplied_guidance
        ):
            return None
        return ReparkProposal("guidance_not_in_final_wire")
    if facts.reason == "matching_dependency_available_in_final_context_preview":
        if (
            facts.scope_matches
            and facts.question_matches
            and facts.all_matches_delivered
            and facts.delivered_fingerprints
            and tuple(sorted(facts.delivered_fingerprints)) == facts.expected_fingerprints
        ):
            return None
        rejected = sorted(facts.rejected_fingerprints | set(facts.expected_fingerprints))
        return ReparkProposal(
            "evidence_not_in_final_wire",
            tuple(rejected[:MAX_REJECTED_PREVIEW_FINGERPRINTS]),
            facts.rejected_history_full or len(rejected) > MAX_REJECTED_PREVIEW_FINGERPRINTS,
        )
    return ReparkProposal("unknown_reopening_basis")


def apply_repark(decision: Mapping[str, Any], proposal: ReparkProposal) -> dict[str, Any]:
    result = {**deepcopy(decision), "state": "parked", "repark_reason": proposal.reason}
    if proposal.reason == "evidence_not_in_final_wire":
        result["rejected_preview_fingerprints"] = list(proposal.rejected_fingerprints)
        result["rejected_preview_history_full"] = proposal.rejected_history_full
    return result


def recheck_reopened_dispatch(
    branch: Mapping[str, Any], context: Mapping[str, Any]
) -> dict[str, Any] | None:
    """Compatibility adapter; repark if actual final wire lost its reopening basis."""
    facts = reopening_wire_facts(branch, context)
    proposal = propose_repark(facts) if facts is not None else None
    return apply_repark(branch["adaptive_schedule"], proposal) if proposal is not None else None


def diagnostics(record: Mapping[str, Any]) -> dict[str, Any]:
    """Read-only execution accounting, independent of scientific assessment."""
    pair_cap = int(record.get("cycle_limit", 0))
    call_cap = int(record.get("call_limit", 0))
    used = int(record.get("calls_used", 0))
    branches = []
    for branch in record.get("strategy_runs", []):
        decision = branch.get("adaptive_schedule") or {}
        state = branch.get("status")
        if state == "ended" and decision.get("state") in {
            "parked",
            "exhausted",
            "budget_exhausted",
        }:
            state = decision["state"]
        pairs = len(branch.get("artifacts", []))
        branches.append(
            {
                "strategy_id": branch["strategy_id"],
                "lifecycle": state,
                "completed_pairs": pairs,
                "pair_ceiling": pair_cap,
                "unused_pair_slots": max(0, pair_cap - pairs),
                "reason": branch.get("reason"),
                "decision": decision.get("state"),
                "reopening": deepcopy(decision.get("reopening")),
                "reopening_reason": decision.get("reopening_reason"),
                "repark_reason": decision.get("repark_reason"),
                "current_action": branch.get("current_action"),
                "termination_reason": branch.get("termination_reason_code"),
                "pending_role": (
                    "pair_commit"
                    if branch.get("pending_skeptic") is not None
                    else "skeptic"
                    if branch.get("pending_investigation") is not None
                    else None
                ),
            }
        )
    ledger = record.get("hard_budget_ledger")
    hard = budget_diagnostics(ledger) if isinstance(ledger, dict) else None
    return {
        "version": VERSION,
        "portfolio_lifecycle": record.get("status"),
        "termination_reason": record.get("termination_reason_code"),
        "completed_pairs": sum(row["completed_pairs"] for row in branches),
        "pair_ceiling": pair_cap * len(branches),
        "attempts_used": used,
        "attempt_ceiling": call_cap,
        "remaining_attempt_slots": max(0, call_cap - used),
        "auxiliary_attempts": len(record.get("obligation_curation_attempts", [])),
        "hard_budget": hard,
        "redistribution": False,
        "strategies": branches,
        "qualification": "Ceilings are not completion targets; deferred is not resolved.",
    }
