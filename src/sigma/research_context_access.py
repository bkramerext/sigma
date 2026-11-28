"""Deterministic dispatch-only context access; no network or provider work."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from typing import Any

MAX_HISTORY_REQUESTS = 4
MAX_HISTORY_RESULT_BYTES = 48_000
MAX_HISTORY_TOTAL_BYTES = 96_000

_STOP_WORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "have",
        "what",
        "which",
        "when",
        "where",
        "into",
        "about",
        "should",
        "would",
        "could",
        "current",
        "research",
        "question",
        "strategy",
        "investigate",
        "find",
    }
)


def relevance_terms(value: str) -> set[str]:
    return set(re.findall(r"[^\W_]{3,}", value[:16_000].casefold())) - _STOP_WORDS


def history_relevance(terms: set[str], artifact: dict[str, Any]) -> int:
    """Exact lexical overlap; not semantic equivalence or proof quality."""
    if not terms:
        return 0
    notes = [
        str(artifact.get(key, ""))[:8_000]
        for key in ("claim_or_question", "method", "assumptions", "objections", "open_obligations")
    ]
    return len(terms & relevance_terms(" ".join(notes)))


def _latest_artifact(record: dict[str, Any]) -> dict[str, Any] | None:
    return next(
        (
            row
            for row in reversed(record.get("artifacts", []))
            if isinstance(row, dict)
            and row.get("strategy_id", record.get("strategy_id")) == record.get("strategy_id")
        ),
        None,
    )


def attach_current_peer(
    context: dict[str, Any], record: dict[str, Any], role: str, cycle: int
) -> None:
    """Supply the complete saved peer output, never a lossy history summary."""
    peer = "investigator" if role == "skeptic" else "skeptic"
    access: dict[str, Any] = {"role": peer, "status": "not_yet_available"}
    if role == "skeptic":
        if isinstance(context.get("investigator_output"), dict):
            access = {
                "role": peer,
                "status": "complete_saved_output_supplied",
                "field": "investigator_output",
                "step_id": context.get("investigator_step_id"),
            }
        else:
            access["status"] = "saved_peer_output_unavailable"
    else:
        latest = _latest_artifact(record)
        if latest is not None:
            output = latest.get("skeptic_output")
            if isinstance(output, dict) and output:
                context["previous_skeptic_output"] = deepcopy(output)
                access = {
                    "role": peer,
                    "status": "complete_saved_output_supplied",
                    "field": "previous_skeptic_output",
                    "artifact_id": latest.get("id"),
                }
            else:
                access["status"] = "saved_peer_output_unavailable"
        elif cycle > 1:
            access["status"] = "saved_peer_output_unavailable"
    context["current_peer_access"] = access
    context["context_manifest"]["current_peer_access"] = dict(access)


def deduplicate_dispatch_notes(context: dict[str, Any]) -> None:
    """Deduplicate only exact derived notes; never mutate the full peer output."""
    removed = 0
    for row in context.get("prior_artifacts", []):
        if not isinstance(row, dict):
            continue
        for key in ("assumptions", "objections", "open_obligations"):
            values = row.get(key)
            if (
                key in row.get("extract_truncated_fields", [])
                or not isinstance(values, list)
                or not all(isinstance(value, str) for value in values)
            ):
                continue
            unique = list(dict.fromkeys(values))
            removed += len(values) - len(unique)
            row[key] = unique
    if removed:
        context["context_manifest"]["exact_duplicate_history_notes_removed"] = removed


def role_retrieval_requests(record: dict[str, Any], role: str) -> list[dict[str, Any]]:
    """Only already accepted role outputs from this strategy may request material."""
    outputs: list[tuple[str, Any]] = []
    if role == "skeptic":
        outputs.append(("investigator", record.get("pending_investigation")))
    latest = _latest_artifact(record)
    if latest is not None:
        outputs.extend((name, latest.get(f"{name}_output")) for name in ("skeptic", "investigator"))
    result: list[dict[str, Any]] = []
    for name, output in outputs:
        if not isinstance(output, dict):
            continue
        requests = output.get("context_requests")
        if not isinstance(requests, list):
            continue
        for request in requests[:2]:
            if not isinstance(request, dict):
                continue
            kind, target = request.get("kind"), request.get("target")
            if (
                kind not in ("historical_artifact", "historical_query", "external_evidence")
                or not isinstance(target, str)
                or not 1 <= len(target) <= 256
                or not target.strip()
            ):
                continue
            entry = {"requested_by": name, "kind": kind, "target": target}
            if entry not in result:
                result.append(entry)
    return result


_HISTORY_FIELDS = (
    "id",
    "strategy_id",
    "session_id",
    "sequence",
    "strategy_cycle",
    "claim_or_question",
    "method",
    "assumptions",
    "evidence_status",
    "objections",
    "open_obligations",
    "investigator_output",
    "skeptic_output",
    "reasoning_steps",
    "objective_review",
    "scientific_objective_review",
    "coordinator_decision",
    "retracted_by_artifact_ids",
)


def select_requested_history(
    requests: list[dict[str, Any]],
    candidates: list[tuple[str, dict[str, Any]]],
    *,
    unavailable_history: bool,
) -> tuple[list[tuple[str, dict[str, Any]]], list[dict[str, Any]]]:
    """Resolve bounded requests against authorized rows supplied by the orchestrator."""
    by_id: dict[str, tuple[str, dict[str, Any]]] = {}
    ambiguous: set[str] = set()
    for category, row in candidates:
        identifier = row.get("id")
        if not isinstance(identifier, str):
            continue
        previous = by_id.get(identifier)
        if previous is not None and previous != (category, row):
            ambiguous.add(identifier)
        else:
            by_id[identifier] = (category, row)

    selected: dict[str, tuple[str, dict[str, Any]]] = {}
    results: list[dict[str, Any]] = []
    remaining = MAX_HISTORY_TOTAL_BYTES
    for index, request in enumerate(requests):
        result = dict(request)
        kind, target = request["kind"], request["target"]
        if index >= MAX_HISTORY_REQUESTS:
            result["status"] = "omitted_request_budget"
        elif kind == "external_evidence":
            result["status"] = "external_service_unavailable"
        else:
            identifier = target
            if kind == "historical_query":
                terms = relevance_terms(target)
                ranked = sorted(
                    (
                        (history_relevance(terms, row), identifier)
                        for identifier, (_, row) in by_id.items()
                        if identifier not in ambiguous
                    ),
                    key=lambda item: (-item[0], item[1]),
                )
                identifier = ranked[0][1] if ranked and ranked[0][0] > 0 else ""
            if identifier in ambiguous:
                result["status"] = "ambiguous_saved_identity"
            elif identifier not in by_id:
                result["status"] = (
                    "history_unavailable" if unavailable_history else "not_found_or_inaccessible"
                )
            else:
                category, row = by_id[identifier]
                result["artifact_id"] = identifier
                result["category"] = category
                projected = {key: row[key] for key in _HISTORY_FIELDS if key in row}
                projected["retrieval_requested"] = True
                projected["evidence_availability"] = "saved_substantive_fields"
                size = len(json.dumps(projected, ensure_ascii=False).encode("utf-8"))
                if identifier in selected:
                    result["status"] = "selected_for_dispatch"
                elif size > min(MAX_HISTORY_RESULT_BYTES, remaining):
                    result["status"] = "omitted_result_budget"
                else:
                    selected[identifier] = (category, deepcopy(projected))
                    remaining -= size
                    result["status"] = "selected_for_dispatch"
        results.append(result)
    return list(selected.values()), results


def reconcile_retrieval_results(context: dict[str, Any]) -> None:
    """A selected result is available only while its original remains on the wire."""
    for result in context.get("context_retrieval_results", []):
        if result.get("status") != "selected_for_dispatch":
            continue
        field = "prior_artifacts" if result.get("category") == "own" else "prior_session_findings"
        available = any(
            row.get("id") == result.get("artifact_id")
            and row.get("retrieval_requested") is True
            and row.get("evidence_availability") != "pointer_only_original_not_supplied"
            for row in context.get(field, [])
            if isinstance(row, dict)
        )
        if not available:
            result["status"] = "omitted_dispatch_budget"
