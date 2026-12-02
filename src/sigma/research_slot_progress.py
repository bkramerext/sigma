"""Read-only accounting of saved finite paired research role slots.

A resolved slot is an accepted role or an intentionally deferred future role,
not a provider attempt, a verified finding, or permission to resume research.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sigma import research_adaptive_schedule as schedule
from sigma import session_observability
from sigma.research_budget_extension import reassess_budget_stop

_ROLES = ("investigator", "skeptic")
Slot = tuple[str, str, int]


def _accepted(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        row
        for row in rows
        if row.get("status") == "completed" and row.get("attempt_status") != "not_dispatched"
    ]


def _deferred_after(
    record: Mapping[str, Any],
    branch: dict[str, Any],
    attempts: dict[Slot, list[dict[str, Any]]],
) -> int | None:
    """Require the native decision and its committed accepted pair basis."""
    if not schedule.enabled(record) or not schedule.intentionally_deferred(branch):
        return None
    decision = branch["adaptive_schedule"]
    cycle = branch.get("cycle")
    sid = branch["strategy_id"]
    if (
        type(cycle) is not int
        or cycle < 1
        or decision.get("version") != schedule.VERSION
        or decision.get("redistribution") is not False
    ):
        return None
    basis = []
    for role in _ROLES:
        rows = attempts.get((sid, role, cycle), [])
        if _attempt_disposition(rows, active=False) != "accepted":
            return None
        accepted = _accepted(rows)[0]
        if not isinstance(accepted.get("id"), str) or not accepted["id"]:
            return None
        basis.append(accepted["id"])
    if len(set(basis)) != 2 or decision.get("basis_step_ids") != basis:
        return None
    artifact_ids = branch.get("artifacts")
    if not isinstance(artifact_ids, list) or not artifact_ids:
        return None
    matching = [
        row
        for row in record.get("artifacts", [])
        if isinstance(row, dict)
        and row.get("id") == artifact_ids[-1]
        and row.get("strategy_id") == sid
        and row.get("strategy_cycle") == cycle
    ]
    if len(matching) != 1:
        return None
    saved = matching[0].get("adaptive_schedule")
    if (
        isinstance(saved, dict)
        and saved.get("state") == "budget_exhausted"
        and decision.get("extension_basis_artifact_id") == matching[0]["id"]
    ):
        # A formerly budget-limited accepted proposal can be reclassified
        # without rewriting its immutable artifact. Re-derive the decision
        # from that exact saved pair, not from an untrusted branch label.
        revised = reassess_budget_stop(
            record,
            {**branch, "adaptive_schedule": saved, "last_decision": "stop_budget_exhausted"},
        )
        if revised is None or any(
            revised.get(key) != decision.get(key)
            for key in ("state", "reason", "basis_step_ids", "reopening")
        ):
            return None
        saved = revised
    if (
        not isinstance(saved, dict)
        or saved.get("version") != schedule.VERSION
        or saved.get("cycle") != cycle
        or saved.get("basis_step_ids") != basis
        or saved.get("state") not in {"parked", "exhausted"}
        or saved.get("state") != decision.get("state")
        or saved.get("redistribution") is not False
    ):
        return None
    return cycle


def _attempt_disposition(rows: list[dict[str, Any]], *, active: bool) -> str:
    accepted = _accepted(rows)
    if len(accepted) == 1 and sum(row.get("status") == "completed" for row in rows) == 1:
        return "accepted"
    if any(row.get("status") == "completed" for row in rows):
        return "unknown"
    dispositions = set()
    for row in rows:
        status = row.get("status")
        audit = row.get("provider_input_audit")
        audit_status = audit.get("status") if isinstance(audit, dict) else None
        if status in {"cancelled", "canceled"} or row.get("failure_kind") == "cancelled":
            dispositions.add("cancelled")
        elif status == "running" and active:
            dispositions.add("in_progress")
        elif status in {"failed", "incomplete"} and (
            row.get("attempt_status") == "not_dispatched"
            or audit_status
            in {
                "provider_response_invalid",
                "provider_response_rejected",
                "provider_response_received",
                "provider_response_incomplete",
            }
            or row.get("hard_budget_status") == "settled"
        ):
            dispositions.add("failed")
        else:
            dispositions.add("unknown")
    # A later accepted output settles a slot; without one, unresolved
    # attempts take precedence over an older known rejection.
    for disposition in ("unknown", "in_progress", "cancelled", "failed"):
        if disposition in dispositions:
            return disposition
    return "unknown"


def project(record: Mapping[str, Any]) -> dict[str, int] | None:
    """Project mutually exclusive dispositions of the current finite role roster."""
    settings = record.get("session_settings")
    if record.get("scheduler_version") != 2 or (
        isinstance(settings, dict) and settings.get("unlimited_turns")
    ):
        return None
    limit = record.get("cycle_limit")
    branches = record.get("strategy_runs")
    steps = record.get("steps")
    if (
        type(limit) is not int
        or limit < 1
        or not isinstance(branches, list)
        or not branches
        or not isinstance(steps, list)
    ):
        return None
    by_id = {}
    for branch in branches:
        if not isinstance(branch, dict):
            return None
        sid = branch.get("strategy_id")
        cycle = branch.get("cycle")
        if (
            not isinstance(sid, str)
            or not sid
            or sid in by_id
            or type(cycle) is not int
            or cycle < 0
        ):
            return None
        by_id[sid] = branch
    declared = record.get("strategy_ids")
    if declared is not None and (not isinstance(declared, list) or declared != list(by_id)):
        return None
    ceiling = record.get("call_ceiling_cycles", limit)
    if type(ceiling) is not int or ceiling < limit:
        return None
    attempts: dict[Slot, list[dict[str, Any]]] = {}
    for step in steps:
        if not isinstance(step, dict):
            return None
        role = step.get("role")
        if role not in _ROLES:
            continue
        sid = step.get("strategy_id")
        cycle = step.get("cycle")
        if not isinstance(sid, str) or sid not in by_id or type(cycle) is not int or cycle < 1:
            return None
        # A reduced ceiling must not silently exclude admitted historical roles.
        if cycle > ceiling:
            return None
        attempts.setdefault((sid, role, cycle), []).append(step)
    counts: dict[str, int] = dict.fromkeys(
        ("accepted", "skipped", "failed", "cancelled", "in_progress", "unstarted", "unknown"), 0
    )
    resolved_by_cycle: dict[int, int] = {}
    for sid, branch in by_id.items():
        deferred = _deferred_after(record, branch, attempts)
        active = record.get("status") in {"running", "queued"} and branch.get("status") in {
            "running",
            "queued",
        }
        for cycle in range(1, limit + 1):
            for role in _ROLES:
                rows = attempts.get((sid, role, cycle))
                if rows:
                    disposition = _attempt_disposition(rows, active=active)
                elif deferred is not None and cycle > deferred:
                    disposition = "skipped"
                elif cycle <= branch["cycle"]:
                    # A saved cursor is not proof of a completed or skipped role.
                    disposition = "unknown"
                else:
                    disposition = "unstarted"
                counts[disposition] += 1
                if disposition in {"accepted", "skipped"}:
                    resolved_by_cycle[cycle] = resolved_by_cycle.get(cycle, 0) + 1
    resolved_turns = 0
    for cycle in range(1, limit + 1):
        if resolved_by_cycle.get(cycle) != len(by_id) * len(_ROLES):
            break
        resolved_turns = cycle
    return {
        **counts,
        "target": len(by_id) * limit * 2,
        "resolved": counts["accepted"] + counts["skipped"],
        "resolved_turns": resolved_turns,
        "historical_accepted": sum(
            cycle > limit and _attempt_disposition(rows, active=False) == "accepted"
            for (_, _, cycle), rows in attempts.items()
        ),
    }


def completion_verified(record: Mapping[str, Any]) -> bool:
    """Verify finite completion without treating failed v2 projection as legacy.

    Older paired records may contain only the declared strategy roster, limit
    and role rows. Never use that compatibility path for a malformed v2 record
    or for unlimited/unknown scheduler versions.
    """
    version = record.get("scheduler_version")
    settings = record.get("session_settings")
    if isinstance(settings, dict) and settings.get("unlimited_turns"):
        return False
    if version == 2:
        progress = project(record)
        return progress is not None and progress["accepted"] == progress["target"]
    if version is not None and (type(version) is not int or version != 1):
        return False
    ids = record.get("strategy_ids")
    limit = record.get("cycle_limit")
    steps = record.get("steps")
    if (
        not isinstance(ids, list)
        or not ids
        or any(not isinstance(sid, str) or not sid for sid in ids)
        or len(set(ids)) != len(ids)
        or type(limit) is not int
        or limit < 1
        or not isinstance(steps, list)
    ):
        return False
    ceiling = record.get("call_ceiling_cycles", limit)
    if type(ceiling) is not int or ceiling < limit:
        return False
    attempts: dict[Slot, list[dict[str, Any]]] = {}
    for step in steps:
        if not isinstance(step, dict):
            return False
        role = step.get("role")
        if role not in _ROLES:
            continue
        sid = step.get("strategy_id")
        cycle = step.get("cycle")
        if (
            not isinstance(sid, str)
            or sid not in ids
            or type(cycle) is not int
            or not 1 <= cycle <= ceiling
        ):
            return False
        attempts.setdefault((sid, role, cycle), []).append(step)
    return all(
        _attempt_disposition(attempts.get((sid, role, cycle), []), active=False) == "accepted"
        for sid in ids
        for cycle in range(1, limit + 1)
        for role in _ROLES
    )


def attempt_progress(record: Mapping[str, Any]) -> dict[str, int | bool]:
    """Recorded attempt inventory, separate from mutually exclusive role slots.

    Lifecycle status and dispatch knowledge are independent axes: a failed or
    interrupted role can also have unknown dispatch. The compiler is separately
    recorded and is not part of calls_used. Incomplete inventories never imply
    that recorded subtotals are exact totals.
    """
    snapshot = dict(record)
    attempts, gap = session_observability.attempts(snapshot, include_auxiliary=True)
    dispatched = [row for row in attempts if row.get("attempt_status") != "not_dispatched"]
    roles = [row for row in dispatched if row.get("role") in _ROLES]
    return {
        "role_attempts": len(roles),
        "failed_role_attempts": sum(row.get("status") in {"failed", "incomplete"} for row in roles),
        "interrupted_role_attempts": sum(
            row.get("status") in {"interrupted", "cancelled", "canceled"} for row in roles
        ),
        "unknown_role_attempts": sum(
            row.get("attempt_status") in {"unknown", "dispatched_unknown"} for row in roles
        ),
        "supervisor_attempts": sum(row.get("role") == "supervisor" for row in dispatched),
        "auxiliary_attempts": sum(
            row.get("role") not in {"investigator", "skeptic", "supervisor", "reference_compiler"}
            for row in dispatched
        ),
        "reference_compiler_attempts": sum(
            row.get("role") == "reference_compiler" for row in dispatched
        ),
        "recorded_budget_attempts": sum(
            row.get("role") != "reference_compiler" for row in dispatched
        ),
        "unrecorded_attempts": gap,
        "inventory_complete": session_observability.inventory_complete(
            snapshot, attempts, gap, include_auxiliary=True
        ),
        "counts_are_recorded": True,
        "role_status_counts_nonexclusive": True,
        "calls_used_excludes_reference_compiler": True,
    }
