"""Opt-in question-directed context selection boundaries.

Peer eligibility is a strict subset of existing same-session authorization.
Selection never promotes peer observations to verified scientific premises.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any

from sigma.research_context_access import history_relevance, relevance_terms

TARGETED_CONTEXT_VERSION = "targeted-v1"


def targeted_context_enabled(record: Mapping[str, Any]) -> bool:
    return (
        record.get("research_context_version") == 3
        and record.get("targeted_context_version") == TARGETED_CONTEXT_VERSION
    )


def targeted_peer_candidates(
    record: Mapping[str, Any], receiving_strategy: str, rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Reject foreign or ambiguous saved artifacts before ranking them."""
    project = record.get("project_id")
    session = record.get("id")
    if not isinstance(project, str) or not isinstance(session, str):
        return []
    allowed = {
        item.get("strategy_id")
        for item in record.get("strategy_runs", [])
        if isinstance(item, dict) and isinstance(item.get("strategy_id"), str)
    } - {receiving_strategy}
    counts = Counter(
        row["id"]
        for row in record.get("artifacts", [])
        if isinstance(row, dict) and isinstance(row.get("id"), str)
    )
    return [
        row
        for row in rows
        if isinstance(row.get("id"), str)
        and counts[row["id"]] == 1
        and row.get("strategy_id") in allowed
        and row.get("project_id") == project
        and row.get("session_id") == session
    ]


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
        row["id"]
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("id"), str)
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
        selected,
        [row["id"] for row in eligible if row["id"] not in selected_ids],
        len(rows) - len(eligible),
    )
