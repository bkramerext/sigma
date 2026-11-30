"""Opt-in question-directed context selection boundaries.

Peer eligibility is a strict subset of existing same-session authorization.
Selection never promotes peer observations to verified scientific premises.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any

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
