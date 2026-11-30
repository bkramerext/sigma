"""Scoped evidence dependency observations, separate from scientific findings.

Only final-dispatch outcomes are classified as delivered. Stable dependency
identities intentionally exclude causal request IDs and turn numbers.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from copy import deepcopy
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


def dependency_key(
    project_id: str, session_id: str, strategy_id: str, kind: str, target: str
) -> str:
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
    if row.get("acquisition_retryable") is True:
        return "transient_failure"
    if status in _ABSENT:
        return "absent_or_inaccessible" if status == "not_found_or_inaccessible" else "absent"
    return "unavailable"


def annotate_final_outcomes(record: Mapping[str, Any], context: dict[str, Any]) -> None:
    """Annotate final-wire rows in place, without adding or granting evidence.

    Fingerprints describe observed evidence/condition changes, not proof
    validity. Unknown environmental failures must never become negative tests.
    """
    project_id = record.get("project_id")
    session_id = record.get("id")
    strategy = context.get("strategy")
    strategy_id = strategy.get("id") if isinstance(strategy, dict) else record.get("strategy_id")
    if not (
        isinstance(project_id, str)
        and project_id
        and isinstance(session_id, str)
        and session_id
        and isinstance(strategy_id, str)
        and strategy_id
    ):
        return
    branches = record.get("strategy_runs")
    if isinstance(branches, list):
        if not any(
            isinstance(branch, dict) and branch.get("strategy_id") == strategy_id
            for branch in branches
        ):
            return
    elif record.get("strategy_id") not in (None, strategy_id):
        return
    # The wire context is the caller-owned output adapter. Its nested rows
    # may still share saved-history objects; detach before annotating them.
    if "context_retrieval_results" not in context:
        return
    rows = context["context_retrieval_results"]
    if not isinstance(rows, list):
        return
    rows = deepcopy(rows)
    context["context_retrieval_results"] = rows
    for row in rows:
        if not isinstance(row, dict):
            continue
        kind, target = row.get("kind"), row.get("target")
        if (
            not isinstance(kind, str)
            or not kind.strip()
            or not isinstance(target, str)
            or not target.strip()
        ):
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
                row.get("acquisition_condition"),
                row.get("acquisition_retryable"),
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
        "transient_failure",
    }


def acquisition_condition(
    authority: tuple[frozenset[str], int] | None, saved_lookup: Mapping[str, Any]
) -> str:
    """Use the historical missing hash for a lookup with no usable passage."""
    status = saved_lookup.get("status")
    # A failed acquisition itself can change missing to inaccessible.
    # Keep the original missing digest; recognize older inaccessible hashes
    # separately rather than interpreting a format change as authorization.
    if status == "inaccessible" and not saved_lookup.get("passages"):
        status = "missing"
    return _digest(
        [
            [sorted(authority[0]), authority[1]] if authority is not None else None,
            status,
            [
                [row.get("id"), row.get("content_sha256"), row.get("extract_sha256")]
                for row in saved_lookup.get("passages", [])
            ],
            saved_lookup.get("source_access"),
        ]
    )


def legacy_acquisition_conditions(
    authority: tuple[frozenset[str], int] | None, saved_lookup: Mapping[str, Any]
) -> frozenset[str]:
    """Recognize persisted v1 no-passage failures without changing their bytes."""
    if saved_lookup.get("status") not in {"missing", "inaccessible"} or saved_lookup.get(
        "passages"
    ):
        return frozenset()
    return frozenset(
        {
            _digest(
                [
                    [sorted(authority[0]), authority[1]] if authority is not None else None,
                    "inaccessible",
                    [],
                    saved_lookup.get("source_access"),
                ]
            )
        }
    )


def acquisition_decision(
    history: list[dict[str, Any]],
    *,
    key: str,
    condition: str,
    request_id: str,
    legacy_conditions: frozenset[str] = frozenset(),
) -> tuple[str, dict[str, Any] | None]:
    """Suppress only a matching scoped known failure; never authorize a retry.

    The transport ledger separately enforces the immutable attempt ceiling,
    source permissions and pending-dispatch fence. A distinct request may
    retry an explicitly transient failure at most under that original ceiling.
    """
    prior = next(
        (
            row
            for row in reversed(history)
            if isinstance(row, dict)
            and row.get("dependency_key") == key
            and row.get("acquisition_condition") in {condition, *legacy_conditions}
        ),
        None,
    )
    if prior is None:
        return "evaluate_changed_or_new_condition", None
    # The policy returns a detached observation, never a mutable ledger row.
    prior = deepcopy(prior)
    if prior.get("status") == "available":
        return "reuse_verified_snapshot", prior
    if prior.get("status") == "pending":
        return "suppress_uncertain_delivery", prior
    if prior.get("retryable") is True and prior.get("request_id") != request_id:
        return "bounded_transient_retry", prior
    return "suppress_unchanged_blocker", prior
