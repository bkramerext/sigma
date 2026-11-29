"""Passive, bounded, project-scoped knowledge read model (O11/E11).

No scheduler recovery, provider dispatch, external acquisition, or mutation.
The existing project access boundary is enforced by inspect_project and the
session snapshot reader; imported record pointers never select another path.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from importlib import import_module
from importlib.util import find_spec
from typing import Any

from sigma import obligation_lifecycle, research_sessions
from sigma.project_obligation_ids import read_project_obligation_state
from sigma.projects import inspect_project

# Bounds for the passive project knowledge projection.
MAX_SESSIONS = 128
MAX_RECORD_ITEMS = 4096
MAX_ROWS = 128
MAX_HISTORY = 16
MAX_TEXT = 700
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


def _text(value: Any, limit: int = MAX_TEXT) -> str | None:
    return value[:limit] if isinstance(value, str) else None


def _strings(value: Any, limit: int = MAX_HISTORY) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item[:128] for item in value[:limit] if isinstance(item, str)]


def _history(value: Any, fields: tuple[str, ...]) -> tuple[list[dict[str, Any]], int]:
    if not isinstance(value, list):
        return [], 0
    rows = [
        {
            **{key: _text(item.get(key)) for key in fields if key in item},
            "truncated": any(
                isinstance(item.get(key), str) and len(item[key]) > MAX_TEXT for key in fields
            ),
        }
        for item in value[:MAX_HISTORY]
        if isinstance(item, dict)
    ]
    return rows, len(value) - len(rows)


def _unavailable_sources(unavailable: int) -> dict[str, Any]:
    return {
        "rows": [],
        "coverage_status": "unavailable",
        "unavailable_session_count": unavailable,
        "unavailable_audit_count": None,
        "omitted_row_count": None,
    }


def _empty_ledger(unavailable: int) -> dict[str, Any]:
    return {
        "coverage_status": "unavailable",
        "counts": None,
        "reported_counts": None,
        "rows": [],
        "omitted_row_count": None,
        "unavailable_session_count": unavailable,
    }


def knowledge_view(path: str) -> dict[str, Any]:
    view = inspect_project(path)
    records, unavailable = research_sessions.read_session_snapshot(view.path)
    project_id = view.project.id
    # Fail explicitly rather than silently calculate totals from a prefix.
    record_items = 0
    for record in records:
        for field in ("artifacts", "steps"):
            value = record.get(field, [])
            if not isinstance(value, list):
                unavailable += 1
            else:
                record_items += len(value)
    if len(records) > MAX_SESSIONS or record_items > MAX_RECORD_ITEMS:
        return {
            "project_id": project_id,
            "snapshot_revision": None,
            "obligations": _empty_ledger(unavailable),
            "source_quality": _unavailable_sources(unavailable),
            "reason": "saved_inventory_limit",
        }
    artifacts: list[dict[str, Any]] = []
    safe_records: list[dict[str, Any]] = []
    pointers: dict[tuple[str, str], dict[str, Any]] = {}
    # Artifact IDs are used as evidence identities across the project. Never
    # allow an ambiguous saved identity to enter the ledger or authorize basis.
    artifact_counts = Counter(
        item["id"]
        for record in records
        if isinstance(record.get("artifacts"), list)
        for item in record["artifacts"]
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    )
    ambiguous_ids = {key for key, count in artifact_counts.items() if count > 1}
    for record in sorted(records, key=lambda row: (str(row.get("created_at")), str(row["id"]))):
        if type(record.get("session_number")) is not int or record["session_number"] < 1:
            unavailable += 1
            continue
        raw = record.get("artifacts", [])
        steps = record.get("steps", [])
        if not isinstance(raw, list) or not isinstance(steps, list):
            continue
        accepted_artifacts = []
        for item in raw:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("id"), str)
                or not item["id"]
                or len(item["id"]) > 128
                or item["id"] in ambiguous_ids
                or item.get("project_id", project_id) != project_id
                or item.get("session_id", record["id"]) != record["id"]
            ):
                unavailable += 1
                continue
            artifact = {**item, "project_id": project_id, "session_id": record["id"]}
            accepted_artifacts.append(artifact)
            artifacts.append(artifact)
            pointer_key = (record["id"], item["id"])
            pointers[pointer_key] = {
                "project_id": project_id,
                "session_id": record["id"],
                "session_number": record["session_number"],
                "artifact_id": item["id"],
                "available": True,
            }
        safe_records.append({**record, "artifacts": accepted_artifacts})
    identity = read_project_obligation_state(view.path)
    if identity is None:
        # Match the canonical path-backed view for absent identity state.
        identity = b'{"next":1,"by_digest":{}}'
    accepted_steps = research_sessions._session_obligation_steps(safe_records)
    if ambiguous_ids:
        # A saved review referencing an ambiguous artifact cannot establish
        # closure even if its original request audit is otherwise intact.
        accepted_steps = [
            step
            for step in accepted_steps
            if not any(
                isinstance(review, dict)
                and isinstance(review.get("basis_artifact_ids"), list)
                and any(
                    isinstance(identifier, str) and identifier in ambiguous_ids
                    for identifier in review["basis_artifact_ids"]
                )
                for review in (
                    step["output"].get("obligation_reviews", [])
                    if isinstance(step.get("output"), dict)
                    and isinstance(step["output"].get("obligation_reviews"), list)
                    else []
                )
            )
        ]
    ledger = research_sessions.obligation_ledger_view(
        artifacts,
        identity_state=identity,
        accepted_steps=accepted_steps,
    )
    blockers, unavailable_acquisition = research_sessions._project_acquisition_blockers(
        view.path, safe_records
    )
    rows = []
    for row in ledger["obligations"][:MAX_ROWS]:
        refs = row.get("source_refs", [])
        sources = []
        for ref in refs[:MAX_HISTORY]:
            if not isinstance(ref, dict):
                continue
            sid, aid = ref.get("session_id"), ref.get("artifact_id")
            pointer = (
                pointers.get((sid, aid)) if isinstance(sid, str) and isinstance(aid, str) else None
            )
            if pointer is not None and ref.get("project_id") == project_id:
                sources.append(pointer)
            else:
                sources.append({"available": False})
        originals, omitted_originals = _history(
            row.get("original_observations"), ("text", "observed_at")
        )
        history, omitted_history = _history(
            row.get("disposition_history"),
            (
                "event_type",
                "status",
                "previous_status",
                "observed_at",
                "rationale",
                "basis_validation",
            ),
        )
        aliases, omitted_alias_events = _history(
            row.get("alias_observations"),
            ("kind", "alias_id", "text", "merge_at", "observed_at"),
        )
        importance = row.get("importance")
        importance_view = (
            {
                "level": _text(importance.get("level")),
                "reason": _text(importance.get("reason")),
            }
            if isinstance(importance, dict)
            else None
        )
        acquisition = row.get("acquisition_reference")
        matched = [
            blocker
            for blocker in blockers
            if isinstance(acquisition, dict)
            and all(blocker.get(key) == value for key, value in acquisition.items())
        ]
        rows.append(
            {
                "obligation_id": row["obligation_id"],
                "text": _text(row.get("text")),
                "text_complete": row.get("text_complete") is True,
                "status": row.get("status", "unknown"),
                "reported_status": row.get("reported_status", row.get("status", "unknown")),
                "kind": _text(row.get("kind")),
                "justification_status": _text(row.get("justification_status")),
                "rationale": _text(row.get("rationale")),
                "first_observed_at": _text(row.get("first_observed_at"), 80),
                "last_observed_at": _text(row.get("last_observed_at"), 80),
                "chronology_status": _text(row.get("chronology_status")),
                "importance": importance_view,
                "depends_on": _strings(row.get("depends_on"), 32),
                "blocking_dependencies": _strings(row.get("blocking_dependencies"), 32),
                "omitted_dependency_count": max(0, len(row.get("depends_on", [])) - 32),
                "dependency_rationale": _text(row.get("dependency_rationale")),
                "alias_ids": _strings(row.get("alias_ids")),
                "alias_count": len(row.get("alias_ids", [])),
                "alias_observations": aliases,
                "omitted_alias_event_count": omitted_alias_events,
                "source_refs": sources,
                "omitted_source_count": max(0, len(refs) - len(sources)),
                "original_observations": originals,
                "omitted_original_count": omitted_originals,
                "disposition_history": history,
                "omitted_disposition_count": omitted_history,
                "acquisition_access_status": (
                    _text(matched[0].get("status")) if len(matched) == 1 else None
                ),
            }
        )
    omitted = len(ledger["obligations"]) - len(rows)
    result = {
        "project_id": project_id,
        "obligations": {
            "coverage_status": (
                "partial"
                if unavailable or omitted or not ledger["disposition_history_complete"]
                else "complete"
            ),
            "counts": ledger["counts"],
            "reported_counts": ledger["reported_counts"],
            "rows": rows,
            "omitted_row_count": omitted,
            "unavailable_session_count": unavailable,
            "unavailable_acquisition_history_count": unavailable_acquisition,
            "chronology_status": ledger["chronology_status"],
            "alias_history_complete": ledger["alias_history_complete"],
            "observed_window": obligation_lifecycle.observed_window(safe_records, unavailable),
        },
        "source_quality": _unavailable_sources(unavailable),
    }
    if find_spec("sigma.research_source_projection") is not None:
        result["source_quality"] = import_module(
            "sigma.research_source_projection"
        ).source_quality_view(safe_records, unavailable)
    encoded = json.dumps(result, sort_keys=True, ensure_ascii=False).encode()
    if len(encoded) > MAX_RESPONSE_BYTES:
        return {
            "project_id": project_id,
            "snapshot_revision": None,
            "obligations": _empty_ledger(unavailable),
            "source_quality": _unavailable_sources(unavailable),
            "reason": "response_size_limit",
        }
    return {**result, "snapshot_revision": hashlib.sha256(encoded).hexdigest()}
