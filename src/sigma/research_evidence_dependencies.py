"""Scoped evidence dependency observations, separate from scientific findings.

Only final-dispatch outcomes are classified as delivered. Stable dependency
identities intentionally exclude causal request IDs and turn numbers.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

VERSION = "evidence-dependency-v1"
_DELIVERED = frozenset({"available", "selected_for_dispatch"})
_ABSENT = frozenset({"missing", "not_found", "not_found_or_inaccessible"})
_ACCESS = frozenset(
    {
        "denied",
        "inaccessible",
        "not_accessible",
        "omitted_or_invalid_passage",
        "conflicting_source_identity",
        "ambiguous_saved_identity",
        "saved_original_not_available",
        "source_changed_since_previous_attempt",
    }
)
_BUDGET = frozenset(
    {"omitted", "omitted_dispatch_budget", "omitted_result_budget", "omitted_request_budget"}
)


def _digest(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def dependency_key(project_id: str, session_id: str, strategy_id: str, kind: str, target: str) -> str:
    if not all(
        isinstance(value, str) and value.strip()
        for value in (project_id, session_id, strategy_id, kind, target)
    ):
        raise ValueError("Incomplete evidence dependency scope")
    return _digest([VERSION, project_id, session_id, strategy_id, kind, target])


def classify(row: Mapping[str, Any]) -> str:
    status = row.get("status")
    if status in _DELIVERED:
        return "delivered"
    acquisition = row.get("acquisition_status")
    if acquisition == "exhausted" or status in _BUDGET:
        return "budget_or_size"
    if acquisition == "denied" or status in _ACCESS:
        return "inaccessible"
    if acquisition == "pending":
        return "uncertain_delivery"
    if status in _ABSENT:
        return "absent_or_inaccessible" if status == "not_found_or_inaccessible" else "absent"
    return "unavailable"


def annotate_final_outcomes(
    record: Mapping[str, Any], context: dict[str, Any]
) -> None:
    """Annotate final-wire rows in place, without adding or granting evidence.

    Fingerprints describe observed evidence/condition changes, not proof
    validity. Unknown environmental failures must never become negative tests.
    """
    project_id = record.get("project_id")
    session_id = record.get("id")
    strategy_id = context.get("strategy_id", record.get("strategy_id"))
    if not all(isinstance(item, str) and item for item in (project_id, session_id, strategy_id)):
        return
    for row in context.get("context_retrieval_results", []):
        if not isinstance(row, dict):
            continue
        kind, target = row.get("kind"), row.get("target")
        if not isinstance(kind, str) or not isinstance(target, str) or not target.strip():
            continue
        key = dependency_key(project_id, session_id, strategy_id, kind, target)
        category = classify(row)
        row["dependency_key"] = key
        row["dependency_outcome"] = category
        row["condition_fingerprint"] = _digest(
            [
                key,
                row.get("status"),
                row.get("acquisition_status"),
                row.get("acquisition_reason"),
                row.get("source_digest"),
                row.get("artifact_id"),
                row.get("passage_ids", []),
                row.get("source_access"),
            ]
        )
        row["dependency_qualification"] = (
            "Evidence delivery only; not scientific verification."
            if category == "delivered"
            else "Environmental evidence limitation; not a negative scientific test."
        )


def blocked_outcome(row: Mapping[str, Any]) -> bool:
    return row.get("dependency_outcome", classify(row)) in {
        "absent",
        "absent_or_inaccessible",
        "inaccessible",
        "budget_or_size",
        "uncertain_delivery",
        "unavailable",
    }
