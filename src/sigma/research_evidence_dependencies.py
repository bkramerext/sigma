"""Scoped evidence dependency observations, separate from scientific findings.

Only final-dispatch outcomes are classified as delivered. Stable dependency
identities intentionally exclude causal request IDs and turn numbers.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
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


@dataclass(frozen=True, slots=True)
class EvidenceScope:
    project_id: str
    session_id: str
    strategy_id: str

    def __post_init__(self) -> None:
        if not all(
            isinstance(value, str) and value.strip()
            for value in (self.project_id, self.session_id, self.strategy_id)
        ):
            raise ValueError("Incomplete evidence scope")


def evidence_scope(record: Mapping[str, Any], context: Mapping[str, Any]) -> EvidenceScope | None:
    """Project only authoritative identity facts at the orchestration boundary."""
    project_id = record.get("project_id")
    session_id = record.get("id")
    strategy = context.get("strategy")
    strategy_id = strategy.get("id") if isinstance(strategy, dict) else record.get("strategy_id")
    if not (
        isinstance(project_id, str)
        and project_id.strip()
        and isinstance(session_id, str)
        and session_id.strip()
        and isinstance(strategy_id, str)
        and strategy_id.strip()
    ):
        return None
    branches = record.get("strategy_runs")
    if isinstance(branches, list):
        if not any(
            isinstance(branch, dict) and branch.get("strategy_id") == strategy_id
            for branch in branches
        ):
            return None
    elif record.get("strategy_id") not in (None, strategy_id):
        return None
    return EvidenceScope(project_id, session_id, strategy_id)


def annotate_final_outcomes(scope: EvidenceScope | None, context: dict[str, Any]) -> None:
    """Annotate the caller-owned final wire; never grant evidence or proof."""
    if scope is None:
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
        key = dependency_key(scope.project_id, scope.session_id, scope.strategy_id, kind, target)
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


@dataclass(frozen=True, slots=True)
class LookupFacts:
    status: str | None
    passages: tuple[tuple[str | None, str | None, str | None], ...]
    source_access_json: str

    def __post_init__(self) -> None:
        if (
            (self.status is not None and not isinstance(self.status, str))
            or not isinstance(self.passages, tuple)
            or any(
                not isinstance(passage, tuple)
                or len(passage) != 3
                or any(value is not None and not isinstance(value, str) for value in passage)
                for passage in self.passages
            )
            or not isinstance(self.source_access_json, str)
        ):
            raise ValueError("Invalid lookup facts")


def lookup_facts(saved_lookup: Mapping[str, Any]) -> LookupFacts:
    """Detach only the exact condition inputs, not passage bodies or source state."""
    status = saved_lookup.get("status")
    passages = []
    for row in saved_lookup.get("passages", []):
        values = tuple(row.get(key) for key in ("id", "content_sha256", "extract_sha256"))
        if any(value is not None and not isinstance(value, str) for value in values):
            raise ValueError("Invalid passage identity facts")
        passages.append((values[0], values[1], values[2]))
    if status is not None and not isinstance(status, str):
        raise ValueError("Invalid lookup status")
    return LookupFacts(
        status,
        tuple(passages),
        json.dumps(saved_lookup.get("source_access"), ensure_ascii=False),
    )


def acquisition_condition(
    authority: tuple[frozenset[str], int] | None, saved_lookup: LookupFacts
) -> str:
    """Use the historical missing hash for a lookup with no usable passage."""
    status = saved_lookup.status
    # A failed acquisition itself can change missing to inaccessible.
    # Keep the original missing digest; recognize older inaccessible hashes
    # separately rather than interpreting a format change as authorization.
    if status == "inaccessible" and not saved_lookup.passages:
        status = "missing"
    return _digest(
        [
            [sorted(authority[0]), authority[1]] if authority is not None else None,
            status,
            saved_lookup.passages,
            json.loads(saved_lookup.source_access_json),
        ]
    )


def legacy_acquisition_conditions(
    authority: tuple[frozenset[str], int] | None, saved_lookup: LookupFacts
) -> frozenset[str]:
    """Recognize persisted v1 no-passage failures without changing their bytes."""
    if saved_lookup.status not in {"missing", "inaccessible"} or saved_lookup.passages:
        return frozenset()
    return frozenset(
        {
            _digest(
                [
                    [sorted(authority[0]), authority[1]] if authority is not None else None,
                    "inaccessible",
                    [],
                    json.loads(saved_lookup.source_access_json),
                ]
            )
        }
    )


@dataclass(frozen=True, slots=True)
class AcquisitionObservation:
    dependency_key: str
    condition: str
    request_id: str | None
    status: str
    reason: str | None
    retryable: bool

    def __post_init__(self) -> None:
        if (
            not isinstance(self.dependency_key, str)
            or not isinstance(self.condition, str)
            or not isinstance(self.status, str)
            or (self.request_id is not None and not isinstance(self.request_id, str))
            or (self.reason is not None and not isinstance(self.reason, str))
            or type(self.retryable) is not bool
        ):
            raise ValueError("Invalid acquisition observation")


def acquisition_history(rows: Any) -> tuple[AcquisitionObservation, ...]:
    """Project matching inputs from the existing authoritative request journal."""
    if not isinstance(rows, list):
        return ()
    return tuple(
        AcquisitionObservation(
            row["dependency_key"],
            row["acquisition_condition"],
            row.get("request_id") if isinstance(row.get("request_id"), str) else None,
            row["status"] if isinstance(row.get("status"), str) else "unavailable",
            row.get("reason") if isinstance(row.get("reason"), str) else None,
            row.get("retryable") is True,
        )
        for row in rows
        if isinstance(row, dict)
        and isinstance(row.get("dependency_key"), str)
        and isinstance(row.get("acquisition_condition"), str)
    )


def acquisition_decision(
    history: tuple[AcquisitionObservation, ...],
    *,
    key: str,
    condition: str,
    request_id: str,
    legacy_conditions: frozenset[str] = frozenset(),
) -> tuple[str, AcquisitionObservation | None]:
    """Suppress only a matching scoped known failure; never authorize a retry.

    The transport ledger separately enforces the immutable attempt ceiling,
    source permissions and pending-dispatch fence. A distinct request may
    retry an explicitly transient failure at most under that original ceiling.
    """
    prior = next(
        (
            row
            for row in reversed(history)
            if row.dependency_key == key and row.condition in {condition, *legacy_conditions}
        ),
        None,
    )
    if prior is None:
        return "evaluate_changed_or_new_condition", None
    if prior.status == "available":
        return "reuse_verified_snapshot", prior
    if prior.status == "pending":
        return "suppress_uncertain_delivery", prior
    if prior.retryable and prior.request_id != request_id:
        return "bounded_transient_retry", prior
    return "suppress_unchanged_blocker", prior
