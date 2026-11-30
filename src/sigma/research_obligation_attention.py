"""Read-only obligation attention projection, not scientific disposition (#979).

The authoritative obligation ledger remains owned by obligation_lifecycle and
research_sessions. This module returns IDs and advisory attention reasons only;
it never mutates ledger rows, assigns scientific status, or authorizes closure.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Literal

from sigma.obligation_lifecycle import OPEN_STATES

ATTENTION_VERSION = "attention-v1"
ATTENTION_V2 = "attention-v2"
ATTENTION_VERSIONS = (ATTENTION_VERSION, ATTENTION_V2)
DEFAULT_ACTIVE_LIMIT = 48

AttentionState = Literal["active", "deferred", "deprioritized"]


@dataclass(frozen=True, slots=True)
class AttentionEntry:
    obligation_id: str
    state: AttentionState
    reason: str
    reopening_ids: tuple[str, ...] = ()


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
    prioritized_ids: frozenset[str] = frozenset(),
    deprioritized_ids: frozenset[str] = frozenset(),
    policy_version: str = ATTENTION_VERSION,
) -> AttentionProjection:
    """Bound routine attention without treating an omitted note as resolved.

    Current Investigator notes, explicit objective blockers, prerequisites and
    incomplete text are protected. Uncertain importance is not low importance.
    Only explicitly nonblocking administrative work is deprioritized by type.
    """
    if policy_version not in ATTENTION_VERSIONS:
        raise ValueError("Unknown attention policy")
    if type(active_limit) is not int or not 1 <= active_limit <= 512:
        raise ValueError("Invalid attention limit")
    ids = [row.get("obligation_id") for row in ledger]
    if any(not isinstance(identifier, str) or not identifier for identifier in ids):
        raise ValueError("Missing obligation identity")
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate obligation identity")
    if not (protected_ids | prioritized_ids | deprioritized_ids) <= set(ids):
        raise ValueError("Unknown attention obligation")
    if prioritized_ids & deprioritized_ids:
        raise ValueError("Conflicting attention directions")

    # Dependencies are authoritative ledger edges, not a model's estimate.
    open_rows = [row for row in ledger if row.get("status") in OPEN_STATES]
    required = prerequisite_ids(ledger)
    protected = set(protected_ids) | required
    routine: list[str] = []
    entries: dict[str, AttentionEntry] = {}
    by_id = {row["obligation_id"]: row for row in ledger}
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
        elif missing := tuple(
            sorted(
                dependency
                for dependency in row.get("depends_on", [])
                if by_id.get(dependency, {}).get("status") != "addressed"
                or by_id.get(dependency, {}).get("justification_status") != "accepted_exact_wire"
            )
        ):
            entries[identifier] = AttentionEntry(
                identifier, "deferred", "unresolved_prerequisite", missing
            )
        elif identifier in deprioritized_ids and level == "nonblocking_followup":
            entries[identifier] = AttentionEntry(
                identifier, "deprioritized", "validated_nonblocking_curation"
            )
        elif row.get("kind") == "administrative" and level == "nonblocking_followup":
            entries[identifier] = AttentionEntry(
                identifier, "deprioritized", "explicit_nonblocking_administration"
            )
        else:
            routine.append(identifier)

    protected_count = len([row for row in entries.values() if row.state == "active"])
    available = max(0, active_limit - protected_count)

    # Prefer explicitly actionable, feasible requirements to unclassified
    # recent notes, and explicitly nonblocking follow-up last. Model priority
    # remains advisory and can only choose from this feasible routine set.
    def priority(identifier: str) -> tuple[bool, bool, bool]:
        row = by_id[identifier]
        importance = row.get("importance")
        nonblocking = isinstance(importance, dict) and (
            importance.get("level") == "nonblocking_followup"
        )
        return not nonblocking, row.get("status") == "actionable", identifier in prioritized_ids

    if policy_version == ATTENTION_VERSION:
        routine.sort(key=lambda identifier: identifier in prioritized_ids)
    else:
        routine.sort(key=priority)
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


def prerequisite_ids(ledger: Sequence[Mapping[str, Any]]) -> set[str]:
    """Transitive saved prerequisites, including already addressed support."""
    by_id = {row["obligation_id"]: row for row in ledger}
    pending = [
        dependency
        for row in ledger
        if row.get("status") in OPEN_STATES
        for dependency in row.get("depends_on", [])
        if isinstance(dependency, str)
    ]
    required: set[str] = set()
    while pending:
        identifier = pending.pop()
        if identifier in required:
            continue
        required.add(identifier)
        pending.extend(
            item
            for item in by_id.get(identifier, {}).get("depends_on", [])
            if isinstance(item, str)
        )
    return required


def dispatch_projection(
    ledger: Sequence[Mapping[str, Any]],
    *,
    active_limit: int,
    prioritized_ids: frozenset[str] = frozenset(),
    deprioritized_ids: frozenset[str] = frozenset(),
    protected_ids: frozenset[str] = frozenset(),
    policy_version: str = ATTENTION_VERSION,
) -> tuple[list[dict[str, Any]], list[str], dict[str, Any]]:
    """Select dispatch copies only; retain prerequisites and negative dispositions.

    Scope is the entire available frozen strategy ledger, not any history that
    was already omitted at session admission. Omitted rows remain authoritative.
    """
    projection = project_attention(
        ledger,
        active_limit=active_limit,
        prioritized_ids=prioritized_ids,
        deprioritized_ids=deprioritized_ids,
        protected_ids=protected_ids,
        policy_version=policy_version,
    )
    active = set(projection.active_ids)
    protected = (
        set(protected_ids)
        | prerequisite_ids(ledger)
        | {item.obligation_id for item in projection.entries if item.reason == "protected"}
    )
    selected = []
    omitted = []
    for row in ledger:
        identifier = row["obligation_id"]
        if (
            identifier in active
            or identifier in protected
            or row.get("status")
            in {
                "retracted",
                "unknown",
            }
        ):
            selected.append(
                {
                    **deepcopy(dict(row)),
                    "attention_protected": identifier in protected
                    or row.get("status") in {"retracted", "unknown"},
                }
            )
        else:
            omitted.append(identifier)
    diagnostic = {
        "version": policy_version,
        "available_ledger_count": len(ledger),
        "open_count": len(projection.entries),
        "active_count_before_wire_budget": len(active),
        "deferred_count": sum(item.state == "deferred" for item in projection.entries),
        "deprioritized_count": sum(item.state == "deprioritized" for item in projection.entries),
        "prerequisite_deferred_count": sum(
            item.reason == "unresolved_prerequisite" for item in projection.entries
        ),
        "reopening_conditions": [
            {
                "obligation_id": item.obligation_id,
                "require_addressed_with_accepted_basis": list(item.reopening_ids),
            }
            for item in projection.entries
            if item.reopening_ids
        ][:32],
        "active_limit": active_limit,
        "protected_overflow": projection.protected_overflow,
        "qualification": "Attention only; omitted requirements remain in saved scientific history.",
    }
    if policy_version == ATTENTION_V2:
        diagnostic["reason_counts"] = {
            reason: sum(item.reason == reason for item in projection.entries)
            for reason in sorted({item.reason for item in projection.entries})
        }
    return selected, omitted, diagnostic
