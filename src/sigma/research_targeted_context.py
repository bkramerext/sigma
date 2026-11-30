"""Opt-in question-directed context selection boundaries.

Peer eligibility is a strict subset of existing same-session authorization.
Selection never promotes peer observations to verified scientific premises.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from sigma.research_context_access import history_relevance, relevance_terms

TARGETED_CONTEXT_VERSION = "targeted-v1"


def targeted_context_enabled(record: Mapping[str, Any]) -> bool:
    return (
        record.get("research_context_version") == 3
        and record.get("targeted_context_version") == TARGETED_CONTEXT_VERSION
    )


@dataclass(frozen=True, slots=True)
class PeerSelectionScope:
    project_id: str
    session_id: str
    allowed_strategy_ids: frozenset[str]
    unique_artifact_ids: frozenset[str]

    def __post_init__(self) -> None:
        if not all(
            isinstance(value, str) and value for value in (self.project_id, self.session_id)
        ):
            raise ValueError("Invalid peer selection scope")
        for identifiers in (self.allowed_strategy_ids, self.unique_artifact_ids):
            if not isinstance(identifiers, frozenset) or not all(
                isinstance(value, str) and value for value in identifiers
            ):
                raise ValueError("Invalid peer selection identities")


def peer_selection_scope(
    record: Mapping[str, Any], receiving_strategy: str
) -> PeerSelectionScope | None:
    """Adapt the saved record to identity-only, immutable selection authority."""
    project = record.get("project_id")
    session = record.get("id")
    if not isinstance(project, str) or not project or not isinstance(session, str) or not session:
        return None
    if not isinstance(receiving_strategy, str) or not receiving_strategy:
        return None
    allowed = frozenset(
        item["strategy_id"]
        for item in record.get("strategy_runs", [])
        if isinstance(item, dict)
        and isinstance(item.get("strategy_id"), str)
        and item["strategy_id"]
    ) - {receiving_strategy}
    counts = Counter(
        row["id"]
        for row in record.get("artifacts", [])
        if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"]
    )
    return PeerSelectionScope(
        project, session, allowed, frozenset(key for key, count in counts.items() if count == 1)
    )


def select_peer_rows(scope: PeerSelectionScope, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Selection receives no session record and returns detached wire copies."""
    return [
        deepcopy(row)
        for row in rows
        if isinstance(row, dict)
        and isinstance(row.get("id"), str)
        and row["id"] in scope.unique_artifact_ids
        and isinstance(row.get("strategy_id"), str)
        and row["strategy_id"] in scope.allowed_strategy_ids
        and row.get("project_id") == scope.project_id
        and row.get("session_id") == scope.session_id
    ]


def targeted_peer_candidates(
    record: Mapping[str, Any], receiving_strategy: str, rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Reject foreign or ambiguous saved artifacts before ranking them."""
    scope = peer_selection_scope(record, receiving_strategy)
    return select_peer_rows(scope, rows) if scope is not None else []


def select_prior_findings(
    rows: list[dict[str, Any]],
    *,
    receiving_strategy: str,
    question: str,
    required_ids: set[str],
    approved_ids: set[str],
) -> tuple[list[dict[str, Any]], list[str], int]:
    """Only local relevant history or explicitly authorized continuation.

    Keep local critical evidence and obligation bases regardless of lexical
    relevance. Preserve original rows and distinguish scope from attention
    omissions. Never return foreign IDs as available citation targets.
    """
    counts = Counter(
        row["id"] for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str)
    )
    eligible = [
        row
        for row in rows
        if isinstance(row, dict)
        and isinstance(row.get("id"), str)
        and counts[row["id"]] == 1
        and (row.get("strategy_id") == receiving_strategy or row["id"] in approved_ids)
    ]
    terms = relevance_terms(question)

    def order(row: dict[str, Any]) -> tuple[int, int]:
        session, sequence = row.get("session_number"), row.get("sequence")
        return (
            session if type(session) is int else 0,
            sequence if type(sequence) is int else 0,
        )

    local = [row for row in eligible if row.get("strategy_id") == receiving_strategy]
    latest = max(local, key=order)["id"] if local else None
    selected = [
        row
        for row in eligible
        if row["id"] in required_ids | approved_ids
        or row["id"] == latest
        or row.get("retracted_by_artifact_ids")
        or row.get("coordinator_decision")
        in {"stop_decisive_counterexample", "stop_retracted_claim"}
        or history_relevance(terms, row) > 0
    ]
    selected_ids = {row["id"] for row in selected}
    return (
        [deepcopy(row) for row in selected],
        [row["id"] for row in eligible if row["id"] not in selected_ids],
        len(rows) - len(eligible),
    )
