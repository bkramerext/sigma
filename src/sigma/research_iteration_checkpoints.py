"""Read-only bridge between existing durable session records and typed iteration policy."""

from collections.abc import Mapping
from typing import Any

from sigma.research_iteration import (
    CONTRACT_VERSION,
    LEGACY_VERSION,
    AcceptedRole,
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
        raise ValueError("Accepted pair output is missing")
    return PairObservation(
        scope,
        AcceptedRole(scope, "investigator", investigator["id"]),
        AcceptedRole(scope, "skeptic", skeptic["id"]),
    )


def dispatch_checkpoint(
    scope: Scope, role: str, question: str, basis_artifact_ids: list[str]
) -> dict[str, Any]:
    if role not in ("investigator", "skeptic") or not isinstance(question, str):
        raise ValueError("Invalid iteration dispatch")
    # Action identity is scoped to its session by the enclosing record.
    # Provider retry attempts have independent step IDs.
    return {
        "contract_version": CONTRACT_VERSION,
        "policy_version": LEGACY_VERSION,
        "action_id": f"{scope.strategy_id}:{scope.cycle}:{role}",
        "action_cycle": scope.cycle,
        "question": question,
        "basis_artifact_ids": list(basis_artifact_ids),
    }
