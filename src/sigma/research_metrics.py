"""Passive research measurement from existing, reconciled session evidence.

Reported input/output totals remain authoritative. Category allocations are
wire-byte-weighted estimates, not provider tokenizer or cache measurements.
This module neither invokes a provider nor changes research decisions.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable
from typing import Any

from sigma import session_observability as obs

PRICE_BASIS = "API rates checked 2026-10-23; not billing or plan allowance"
DIMENSIONS = (
    "objective_alignment",
    "originality",
    "substantive_advancement",
    "evidence_validation",
    "research_health",
)
TOKEN_FIELDS = ("input_tokens", "output_tokens", "cached_input_tokens", "reasoning_tokens")
MAX_FINGERPRINTS = 100_000

_CONTEXT_CATEGORIES = {
    "objective": "objective_and_strategy",
    "research_objective": "objective_and_strategy",
    "strategy": "objective_and_strategy",
    "strategy_title": "objective_and_strategy",
    "strategy_approach": "objective_and_strategy",
    "desired_outcomes": "objective_and_strategy",
    "project_strategy_snapshot": "objective_and_strategy",
    "uploaded_project_evidence": "source_material",
    "methodology_source_material": "source_material",
    "source_material": "source_material",
    "obligation_ledger": "obligations",
    "outstanding_obligations": "obligations",
    "obligation_ledger_omitted_ids": "audit_metadata",
    "context_manifest": "audit_metadata",
    "evidence_catalog": "audit_metadata",
    "context_artifact_ids": "audit_metadata",
    "prior_session_artifact_ids": "audit_metadata",
    "prior_artifacts": "historical_findings",
    "prior_session_artifacts": "historical_findings",
    "prior_session_findings": "historical_findings",
    "current_investigator": "current_peer",
    "current_investigator_output": "current_peer",
    "question": "objective_and_strategy",
    "other_strategy_evidence": "peer_strategy_evidence",
    "peer_handoffs": "peer_strategy_evidence",
    "approved_continuation": "continuation",
    "current_investigation": "current_peer",
    "investigator_output": "current_peer",
    "skeptic_output": "current_peer",
    "execution_tools": "tool_metadata",
}


def _json(value: Any, *, canonical: bool = False) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=canonical, separators=(",", ":")
    )


def _wire_bytes(value: Any) -> int:
    return len(_json(value).encode("utf-8"))


def _escaped_bytes(value: Any) -> int:
    # JSON context is itself a string in the request; count its escaping.
    return _wire_bytes(json.dumps(value, ensure_ascii=False)) - 2


def _units(body: dict[str, Any], expected_bytes: Any) -> list[tuple[str, str, int]] | None:
    """Disjoint, approximate byte weights and content-version identities.

    The supported role payloads have one JSON context string, either directly
    or in one user message. Unknown shapes remain explicitly unattributed.
    """
    if type(expected_bytes) is not int or expected_bytes <= 0:
        return None
    try:
        if _wire_bytes(body) != expected_bytes:
            return None
        input_value = body.get("input")
        if isinstance(input_value, list):
            if len(input_value) != 1 or not isinstance(input_value[0], dict):
                return None
            if input_value[0].get("role") != "user":
                return None
            input_value = input_value[0].get("content")
        if not isinstance(input_value, str):
            return None
        context = json.loads(input_value)
        if not isinstance(context, dict) or json.dumps(context, ensure_ascii=False) != input_value:
            return None
        units: list[tuple[str, str, int]] = []

        def add(category: str, key: str, value: Any, size: int) -> None:
            if size:
                fingerprint = hashlib.sha256(
                    _json([key, value], canonical=True).encode("utf-8")
                ).hexdigest()
                units.append((category, fingerprint, size))

        for key, value in context.items():
            category = _CONTEXT_CATEGORIES.get(key, "other_context")
            if isinstance(value, list):
                for item in value:
                    add(category, key, item, _escaped_bytes(item))
            else:
                add(category, key, value, _escaped_bytes(value))
        for field, category in (("instructions", "instructions"), ("text", "response_schema")):
            if field in body:
                add(category, field, body[field], _wire_bytes(body[field]))
        residual = expected_bytes - sum(size for _, _, size in units)
        if residual < 0:
            return None
        if residual:
            units.append(("wire_overhead_or_unknown", "", residual))
        return units
    except (ValueError, TypeError, RecursionError, UnicodeError):
        return None


def _allocate(total: int, weights: dict[str, int]) -> dict[str, int]:
    """Largest remainder apportionment; exactly reconciles to reported input."""
    denominator = sum(weights.values())
    if not denominator:
        return {"wire_overhead_or_unknown": total}
    allocation = {key: total * value // denominator for key, value in weights.items()}
    remainder = total - sum(allocation.values())
    ordered = sorted(
        weights, key=lambda key: (-(total * weights[key] % denominator), key)
    )
    for key in ordered[:remainder]:
        allocation[key] += 1
    return allocation


def _identifier(row: dict[str, Any]) -> str | None:
    value = row.get("id") or row.get("attempt_id")
    return value if isinstance(value, str) and value else None


def _strategy(row: dict[str, Any], record: dict[str, Any]) -> str | None:
    value = row.get("strategy_id") or record.get("strategy_id")
    return value if isinstance(value, str) and value else None


def _role(row: dict[str, Any]) -> str:
    role = row.get("role")
    return (
        role
        if role in ("investigator", "skeptic", "supervisor", "reference_compiler")
        else "unknown"
    )


def _reasoning(row: dict[str, Any], usage: dict[str, int | None]) -> int | None:
    raw = row.get("token_usage")
    value = raw.get("reasoning_tokens") if isinstance(raw, dict) else None
    if value is None and row.get("role") == "supervisor":
        value = row.get("observed_reasoning_tokens")
    output = usage.get("output_tokens")
    return value if type(value) is int and type(output) is int and 0 <= value <= output else None


def _summary(
    entries: list[dict[str, Any]], *, complete: bool
) -> dict[str, Any]:
    result: dict[str, Any] = {"attempts": len(entries), "inventory_complete": complete}
    for field in (*TOKEN_FIELDS, "api_rate_equivalent_usd"):
        values = [entry[field] for entry in entries if entry.get(field) is not None]
        subtotal = sum(values) if values else 0 if complete and not entries else None
        result[field] = {
            "reported_attempts": len(values),
            "known_subtotal": subtotal,
            "total": subtotal if complete and len(values) == len(entries) else None,
        }
    return result


def _dimension(value: Any) -> float | None:
    if type(value) not in (int, float):
        return None
    if not 0 <= value <= 10 or not math.isfinite(value):
        return None
    return float(value)


def supervisor_timeline(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Recorded review slots, including explicit gaps; never interpolate."""
    timeline = []
    for row in rows:
        if row.get("role") != "supervisor":
            continue
        assessment = row.get("assessment")
        committed = (
            row.get("status") == "completed"
            and isinstance(assessment, dict)
            and not row.get("observability_conflict")
            and row.get("attempt_status") not in ("not_dispatched", "preparing", "reserved")
        )
        dimensions = (
            assessment.get("dimensions") if committed and isinstance(assessment, dict) else None
        )
        scores = {
            key: _dimension(dimensions.get(key)) if isinstance(dimensions, dict) else None
            for key in DIMENSIONS
        }
        timeline.append(
            {
                "attempt_id": _identifier(row),
                "strategy_id": row.get("strategy_id"),
                "cycle": row.get("cycle"),
                "committed": committed,
                "scores": scores,
            }
        )
    return timeline


def project(
    record: dict[str, Any],
    rows: list[dict[str, Any]],
    expanded_steps: list[dict[str, Any]],
    *,
    inventory_complete: bool,
    unrecorded_attempts: int,
    estimate_cost: Callable[[str, dict[str, int | None]], float | None],
) -> dict[str, Any]:
    """Shared passive read model for session diagnostics and offline export."""
    simulated = record.get("simulated") is True or record.get("mode") == "mock"
    audits: dict[tuple[str, str], dict[str, Any]] = {}
    for step in expanded_steps:
        identifier = _identifier(step)
        audit = step.get("provider_input_audit")
        if (
            identifier
            and isinstance(audit, dict)
            and isinstance(audit.get("request_body_sha256"), str)
        ):
            if (
                isinstance(audit.get("request_body"), dict)
                and audit.get("status") != "audit_unavailable_or_corrupt"
            ):
                audits[identifier, audit["request_body_sha256"]] = audit

    history: dict[tuple[str, str | None], set[str]] = {}
    uncertain_history: set[tuple[str, str | None]] = set()
    fingerprints = 0
    entries: list[dict[str, Any]] = []
    groups: dict[tuple[str, str | None, int | None], list[dict[str, Any]]] = {}
    role_groups: dict[str, list[dict[str, Any]]] = {}
    strategy_groups: dict[str | None, list[dict[str, Any]]] = {}
    for row in rows:
        receipt = obs.receipt_state(row, simulated=simulated)
        if receipt == "not_dispatched":
            continue
        role, strategy = _role(row), _strategy(row, record)
        scope = (role, strategy)
        identifier = _identifier(row)
        cycle = row.get("cycle")
        cycle = cycle if type(cycle) is int else None
        usage = obs.reported_usage(row, simulated=simulated)
        entry: dict[str, Any] = {
            "attempt_id": identifier,
            "role": role,
            "strategy_id": strategy,
            "cycle": cycle,
            "receipt": receipt,
            "status": row.get("status"),
            "resume_sequence": row.get("resume_sequence"),
            "automatic_retry_of": row.get("automatic_retry_of"),
            "model": row.get("model"),
            "reasoning_effort": row.get("reasoning_effort"),
            "backend_build_commit": row.get("backend_build_commit"),
            **{field: usage.get(field) if usage else None for field in TOKEN_FIELDS},
            "api_rate_equivalent_usd": None,
            "context_allocation": None,
            "context_reuse": None,
        }
        if usage is not None:
            entry["reasoning_tokens"] = _reasoning(row, usage)
            model = row.get("model")
            if isinstance(model, str):
                entry["api_rate_equivalent_usd"] = estimate_cost(model, usage)

        audit = row.get("provider_input_audit")
        digest = audit.get("request_body_sha256") if isinstance(audit, dict) else None
        expanded = audits.get((identifier, digest)) if identifier and isinstance(digest, str) else None
        units = None
        if (
            expanded is not None
            and receipt == "confirmed"
            and obs.audit_receipt_basis(row) == "verified_body"
        ):
            units = _units(expanded["request_body"], expanded.get("request_body_bytes"))
        if units is None:
            uncertain_history.add(scope)
        else:
            seen = history.setdefault(scope, set())
            current: set[str] = set()
            categories: dict[str, int] = {}
            reuse: dict[str, int] = {}
            for category, fingerprint, size in units:
                categories[category] = categories.get(category, 0) + size
                if not fingerprint:
                    kind = "unknown"
                elif fingerprint in current:
                    kind = "duplicate_within_request"
                elif fingerprint in seen:
                    kind = "repeated"
                elif scope in uncertain_history or not inventory_complete or strategy is None:
                    kind = "unknown"
                else:
                    kind = "new"
                reuse[kind] = reuse.get(kind, 0) + size
                if fingerprint:
                    current.add(fingerprint)
            for fingerprint in current - seen:
                if fingerprints >= MAX_FINGERPRINTS:
                    uncertain_history.add(scope)
                    break
                seen.add(fingerprint)
                fingerprints += 1
            inp = entry["input_tokens"]
            entry["context_allocation"] = {
                "basis": "verified_wire_byte_weights",
                "byte_weights": categories,
                "estimated_input_tokens": _allocate(inp, categories) if type(inp) is int else None,
            }
            entry["context_reuse"] = {
                "basis": "exact_content_versions_within_role_and_strategy_in_saved_attempt_order",
                "byte_weights": reuse,
                "estimated_input_tokens": _allocate(inp, reuse) if type(inp) is int else None,
            }
        entries.append(entry)
        groups.setdefault((role, strategy, cycle), []).append(entry)
        role_groups.setdefault(role, []).append(entry)
        strategy_groups.setdefault(strategy, []).append(entry)

    complete = inventory_complete and not simulated and unrecorded_attempts == 0
    return {
        "version": 1,
        "definitions": {
            "price_basis": PRICE_BASIS,
            "token_subsets": "cached input is part of input; reasoning is part of output",
            "context_estimate": "byte-weighted allocation of reported input; not exact tokenizer attribution",
            "reuse": "exact content versions; not semantic equivalence or provider cache hits",
            "supervisor": "advisory process observations, not independent research quality",
        },
        "session": _summary(entries, complete=complete),
        "roles": [
            {"role": key, **_summary(value, complete=complete)}
            for key, value in sorted(role_groups.items())
        ],
        "strategies": [
            {"strategy_id": key, **_summary(value, complete=complete and key is not None)}
            for key, value in strategy_groups.items()
        ],
        "turns": [
            {
                "role": key[0],
                "strategy_id": key[1],
                "cycle": key[2],
                **_summary(value, complete=complete and key[1] is not None and key[2] is not None),
            }
            for key, value in groups.items()
        ],
        "attempts": entries,
        "unrecorded_attempts": unrecorded_attempts,
        "retry_origins": obs.retry_origins(
            [row for row in rows if row.get("attempt_status") != "not_dispatched"],
            record.get("strategy_id"),
        ),
        "supervisor_timeline": supervisor_timeline(rows),
    }
