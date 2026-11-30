"""Read-only bridge between existing durable session records and typed iteration policy."""

from collections.abc import Mapping
from typing import Any

from sigma.research_iteration import (
    CONTRACT_VERSION,
    LEGACY_VERSION,
    AcceptedRole,
    CandidateAction,
    ContinuationDecision,
    LegacyInput,
    LegacyPolicy,
    PairObservation,
    Scope,
)


def accepted_pair(
    record: Mapping[str, Any], branch: Mapping[str, Any], session_id: str, cycle: int
) -> PairObservation:
    scope = Scope(session_id, branch["strategy_id"], cycle)
    if record["id"] != scope.session_id or branch["cycle"] != scope.cycle:
        raise ValueError("Stale iteration pair scope")
    steps = [
        step
        for step in record.get("steps", [])
        if step.get("strategy_id") == scope.strategy_id
        and step.get("cycle") == scope.cycle
        and step.get("role") in ("investigator", "skeptic")
        and step.get("status") == "completed"
    ]
    if [step["role"] for step in steps] != ["investigator", "skeptic"]:
        raise ValueError("Iteration requires an ordered, uniquely accepted pair")
    investigator, skeptic = steps
    if investigator.get("output") != branch.get("pending_investigation") or skeptic.get(
        "output"
    ) != branch.get("pending_skeptic"):
        raise ValueError("Pending pair differs from accepted role evidence")
    if not isinstance(investigator.get("output"), dict) or not isinstance(
        skeptic.get("output"), dict
    ):
        raise TypeError("Accepted pair output is missing")
    return PairObservation(
        scope,
        AcceptedRole(scope, "investigator", investigator["id"]),
        AcceptedRole(scope, "skeptic", skeptic["id"]),
    )


def dispatch_checkpoint(
    scope: Scope,
    role: str,
    question: str,
    basis_artifact_ids: list[str],
    *,
    policy_version: str = LEGACY_VERSION,
) -> dict[str, Any]:
    if (
        not isinstance(scope, Scope)
        or role not in ("investigator", "skeptic")
        or not isinstance(question, str)
        or not question.strip()
        or policy_version not in (LEGACY_VERSION, "adaptive-v1")
        or type(basis_artifact_ids) is not list
        or any(not isinstance(item, str) or not item.strip() for item in basis_artifact_ids)
    ):
        raise ValueError("Invalid iteration dispatch")
    # Action identity is scoped to its session by the enclosing record.
    # Provider retry attempts have independent step IDs.
    return {
        "contract_version": CONTRACT_VERSION,
        "policy_version": policy_version,
        "action_id": f"{scope.strategy_id}:{scope.cycle}:{role}",
        "action_cycle": scope.cycle,
        "question": question,
        "basis_artifact_ids": list(basis_artifact_ids),
    }


def proposal_checkpoint(
    pair: PairObservation,
    output: Mapping[str, Any],
    cycle_limit: int,
    calls_used: int,
    call_limit: int,
) -> dict[str, Any]:
    observation = LegacyInput(
        pair,
        output["assessment"],
        output["stop_reason"],
        output["next_question"],
        tuple(output["remaining_obligations"]),
        cycle_limit,
        calls_used,
        call_limit,
    )
    proposal = LegacyPolicy().propose(observation)
    return {
        "contract_version": CONTRACT_VERSION,
        "policy_version": proposal.policy_version,
        "cycle": pair.scope.cycle,
        "strategy_id": pair.scope.strategy_id,
        "investigator_step_id": pair.investigator.step_id,
        "skeptic_step_id": pair.skeptic.step_id,
        "decision": proposal.decision,
        "next_question": proposal.question,
    }


def restore_proposal(pair: PairObservation, saved: Mapping[str, Any]) -> ContinuationDecision:
    if (
        saved.get("contract_version") != CONTRACT_VERSION
        or saved.get("policy_version") != LEGACY_VERSION
        or saved.get("cycle") != pair.scope.cycle
        or saved.get("strategy_id") != pair.scope.strategy_id
        or saved.get("investigator_step_id") != pair.investigator.step_id
        or saved.get("skeptic_step_id") != pair.skeptic.step_id
    ):
        raise ValueError("Stale or foreign saved iteration proposal")
    decision, question = saved["decision"], saved["next_question"]
    candidate = (
        CandidateAction(
            pair.scope,
            pair.skeptic.step_id,
            "deepen" if decision == "continue" else "reframe",
            question,
        )
        if decision in ("continue", "revise")
        else None
    )
    return ContinuationDecision(pair.scope, decision, question, candidate=candidate)
