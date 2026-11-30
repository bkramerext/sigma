"""Read-only obligation attention projection, not scientific disposition (#979).

The authoritative obligation ledger remains owned by obligation_lifecycle and
research_sessions. This module returns IDs and advisory attention reasons only;
it never mutates ledger rows, assigns scientific status, or authorizes closure.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from sigma.obligation_lifecycle import OPEN_STATES

ATTENTION_VERSION = "attention-v1"
DEFAULT_ACTIVE_LIMIT = 48

AttentionState = Literal["active", "deferred", "deprioritized"]


@dataclass(frozen=True, slots=True)
class AttentionEntry:
    obligation_id: str
    state: AttentionState
    reason: str


@dataclass(frozen=True, slots=True)
class AttentionProjection:
    entries: tuple[AttentionEntry, ...]
    active_limit: int
    protected_overflow: int

    @property
    def active_ids(self) -> tuple[str, ...]:
        return tuple(row.obligation_id for row in self.entries if row.state == "active")


def project_attention(
    ledger: Sequence[Mapping[str, Any]],
    *,
    active_limit: int = DEFAULT_ACTIVE_LIMIT,
    protected_ids: frozenset[str] = frozenset(),
) -> AttentionProjection:
    """Bound routine attention without treating an omitted note as resolved.

    Current Investigator notes, explicit objective blockers, prerequisites and
    incomplete text are protected. Uncertain importance is not low importance.
    Only explicitly nonblocking administrative work is deprioritized by type.
    """
    if type(active_limit) is not int or not 1 <= active_limit <= 512:
        raise ValueError("Invalid attention limit")
    ids = [row.get("obligation_id") for row in ledger]
    if any(not isinstance(identifier, str) or not identifier for identifier in ids):
        raise ValueError("Missing obligation identity")
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate obligation identity")
    if not protected_ids <= set(ids):
        raise ValueError("Unknown protected obligation")

    # Dependencies are authoritative ledger edges, not a model's estimate.
    open_rows = [row for row in ledger if row.get("status") in OPEN_STATES]
    required = {
        dependency
        for row in open_rows
        for dependency in row.get("depends_on", [])
        if isinstance(dependency, str)
    }
    protected = set(protected_ids) | required
    routine: list[str] = []
    entries: dict[str, AttentionEntry] = {}
    for row in open_rows:
        identifier = row["obligation_id"]
        importance = row.get("importance")
        level = importance.get("level") if isinstance(importance, dict) else None
        if (
            identifier in protected
            or level == "objective_blocking"
            or row.get("epistemic_status") == "current_investigator_open_obligation"
            or not row.get("text_complete", True)
        ):
            entries[identifier] = AttentionEntry(identifier, "active", "protected")
        elif row.get("kind") == "administrative" and level == "nonblocking_followup":
            entries[identifier] = AttentionEntry(
                identifier, "deprioritized", "explicit_nonblocking_administration"
            )
        else:
            routine.append(identifier)

    protected_count = len([row for row in entries.values() if row.state == "active"])
    available = max(0, active_limit - protected_count)
    # Retain the existing newest-first tie-break for unclassified routine work.
    # No inferred significance ranking or semantic grouping is introduced here.
    selected = set(routine[-available:]) if available else set()
    for identifier in routine:
        entries[identifier] = AttentionEntry(
            identifier,
            "active" if identifier in selected else "deferred",
            "routine_attention" if identifier in selected else "attention_capacity",
        )
    return AttentionProjection(
        tuple(entries[row["obligation_id"]] for row in open_rows),
        active_limit,
        max(0, protected_count - active_limit),
    )
