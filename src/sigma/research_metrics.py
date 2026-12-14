"""Passive research measurement from existing, reconciled session evidence.

Reported input/output totals remain authoritative. Category allocations are
wire-byte-weighted estimates, not provider tokenizer or cache measurements.
This module neither invokes a provider nor changes research decisions.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import OrderedDict
from collections.abc import Callable
from copy import deepcopy
from importlib import import_module
from importlib.util import find_spec
from threading import Lock
from typing import Any

from sigma import research_admitted_evidence
from sigma import session_observability as obs
from sigma.context_optimization import OptimizationConfig, mixed, pipeline, wire_context
from sigma.context_optimization import diagnostics as optimization_diagnostics
from sigma.research_original_accounting import settlement_projection

PRICE_BASIS = (
    "Reviewed standard API-rate equivalents: OpenAI 2026-10-23; "
    "Vertex global 2026-12-12 upper rates. Missing cache splits use conservative "
    "uncached estimates. Not historical settlement, billing or plan allowance."
)
DIMENSIONS = (
    "objective_alignment",
    "originality",
    "substantive_advancement",
    "evidence_validation",
    "research_health",
)
TOKEN_FIELDS = ("input_tokens", "output_tokens", "cached_input_tokens", "reasoning_tokens")
MAX_FINGERPRINTS = 100_000
MAX_ANALYZED_WIRE_BYTES = 16_000_000
MAX_EXPORT_BYTES = 2_000_000

# Cache only bounded derived measurements of verified plain wires, never raw
# request bodies, receipt authority, or session-relative attribution.
_MAX_WIRE_CACHE_ENTRIES = 256
_MAX_CACHED_UNITS = 512
_wire_cache_lock = Lock()
_unit_cache: OrderedDict[tuple[str, int], tuple[tuple[str, str, int], ...]] = OrderedDict()
_measurement_cache: OrderedDict[tuple[str, int, OptimizationConfig, str], dict[str, Any]] = (
    OrderedDict()
)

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
    "previous_skeptic_output": "current_peer",
    "current_peer_access": "audit_metadata",
    "context_retrieval_results": "audit_metadata",
    "retrieved_source_passages": "source_material",
    "current_investigation": "current_peer",
    "problem": "objective_and_strategy",
    "investigator_output": "current_peer",
    "skeptic_output": "current_peer",
    "execution_tools": "tool_metadata",
}


def _json(value: Any, *, canonical: bool = False) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=canonical, separators=(",", ":"))


def _wire_bytes(value: Any) -> int:
    return len(_json(value).encode("utf-8"))


def _escaped_bytes(value: Any, *, compact: bool = False) -> int:
    # JSON context is itself a string in the request; count its escaping.
    separators = (",", ":") if compact else None
    return _wire_bytes(json.dumps(value, ensure_ascii=False, separators=separators)) - 2


def _context_from_body(body: dict[str, Any]) -> dict[str, Any] | None:
    """Read the exact supported JSON user context, never reconstruct a prompt."""
    value = body.get("input")
    if isinstance(value, list):
        if len(value) != 1 or not isinstance(value[0], dict):
            return None
        if value[0].get("role") != "user":
            return None
        value = value[0].get("content")
    if not isinstance(value, str):
        return None
    try:
        parsed = wire_context.decode_context(value)
    except (ValueError, RecursionError):
        return None
    return parsed if isinstance(parsed, dict) else None


def peer_transfer_counts(
    record: dict[str, Any],
    verified_reviews: list[tuple[dict[str, Any], dict[str, Any]]],
    *,
    complete: bool,
    unverified_reviews: int,
) -> dict[str, Any]:
    """Historical model-reported usefulness, never independent scientific benefit.

    Only accepted Skeptic reviews reconciled with actual request bodies and
    the authoritative completed pair count. Availability or a queued handoff
    alone is not a transfer. Conflicting identities remain unknown.
    """
    raw = record.get("artifacts")
    artifacts: dict[str, list[dict[str, Any]]] = {}
    pairs: dict[tuple[str, int], list[dict[str, Any]]] = {}
    if not isinstance(raw, list) or len(raw) > 4096:
        complete = False
        raw = []
    for artifact in raw:
        if not isinstance(artifact, dict):
            complete = False
            continue
        identifier = artifact.get("id")
        strategy = artifact.get("strategy_id")
        cycle = artifact.get("strategy_cycle", artifact.get("sequence"))
        if (
            not isinstance(identifier, str)
            or not isinstance(strategy, str)
            or type(cycle) is not int
            or artifact.get("project_id") != record.get("project_id")
            or artifact.get("session_id") != record.get("id")
        ):
            complete = False
            continue
        artifacts.setdefault(identifier, []).append(artifact)
        pairs.setdefault((strategy, cycle), []).append(artifact)

    def peer_bearing(artifact: dict[str, Any]) -> bool:
        output = artifact.get("skeptic_output")
        return bool(artifact.get("peer_handoffs_prompted")) or (
            isinstance(output, dict) and bool(output.get("peer_handoff_reviews"))
        )

    expected = {key for key, group in pairs.items() if any(peer_bearing(item) for item in group)}
    reconciled: dict[tuple[str, int], int] = {}
    dispositions: dict[str, tuple[str, str, str, str, bool]] = {}
    conflicts: set[str] = set()
    unknown = unverified_reviews
    for row, body in verified_reviews:
        context = _context_from_body(body)
        output = row.get("output")
        strategy = _strategy(row, record)
        cycle = row.get("cycle")
        if (
            context is None
            or not isinstance(output, dict)
            or strategy is None
            or type(cycle) is not int
            or not isinstance(context.get("strategy"), dict)
            or context["strategy"].get("id") != strategy
            or context.get("cycle") != cycle
            or not isinstance(body.get("text"), dict)
            or not isinstance(body["text"].get("format"), dict)
            or body["text"]["format"].get("name") != "research_skeptic"
        ):
            unknown += 1
            continue
        supplied = context.get("peer_handoffs", [])
        reviews = output.get("peer_handoff_reviews", [])
        scope = (strategy, cycle)
        if supplied == [] and reviews == [] and scope not in expected:
            continue
        pair = pairs.get(scope, [])
        pair_output = pair[0].get("skeptic_output") if len(pair) == 1 else None
        if (
            len(pair) != 1
            or not isinstance(pair_output, dict)
            # The commit transaction may reconcile other obligation fields.
            # The accepted handoff reviews themselves must match exactly.
            or pair_output.get("peer_handoff_reviews", []) != reviews
            or not isinstance(supplied, list)
            or not isinstance(reviews, list)
            or len(supplied) > 12
            or len(reviews) != len(supplied)
            or not all(isinstance(item, dict) for item in supplied + reviews)
            or not all(isinstance(item.get("handoff_id"), str) for item in supplied + reviews)
        ):
            unknown += 1
            continue
        supplied_by_id = {item["handoff_id"]: item for item in supplied}
        reviewed_by_id = {item["handoff_id"]: item for item in reviews}
        prompted = pair[0].get("peer_handoffs_prompted")
        if (
            len(supplied_by_id) != len(supplied)
            or len(reviewed_by_id) != len(reviews)
            or supplied_by_id.keys() != reviewed_by_id.keys()
            or not isinstance(prompted, list)
            or len(prompted) != len(supplied)
            or not all(
                isinstance(item, dict) and isinstance(item.get("handoff_id"), str)
                for item in prompted
            )
        ):
            unknown += 1
            continue
        prompted_by_id = {item["handoff_id"]: item for item in prompted}
        if (
            len(prompted_by_id) != len(prompted)
            or prompted_by_id.keys() != supplied_by_id.keys()
            or not supplied
        ):
            unknown += 1
            continue
        reconciled[scope] = reconciled.get(scope, 0) + 1
        for identifier, handoff in supplied_by_id.items():
            review = reviewed_by_id[identifier]
            original = prompted_by_id.get(identifier)
            source, target = handoff.get("source_artifact_id"), handoff.get("target_artifact_id")
            source_strategy = handoff.get("source_strategy_id")
            disposition = review.get("disposition")
            retracted = handoff.get("retracted")
            if (
                not isinstance(original, dict)
                or not isinstance(source, str)
                or not isinstance(target, str)
                or not isinstance(source_strategy, str)
                or source_strategy == strategy
                or handoff.get("target_strategy_id") != strategy
                or type(retracted) is not bool
                or ("retracted" in original and original["retracted"] is not retracted)
                or disposition not in ("narrow", "accept_for_local_testing", "reject", "unresolved")
                or any(
                    original.get(key) != handoff.get(key)
                    for key in (
                        "source_artifact_id",
                        "target_artifact_id",
                        "source_strategy_id",
                        "target_strategy_id",
                        "relation",
                    )
                )
                or len(artifacts.get(source, [])) != 1
                or len(artifacts.get(target, [])) != 1
                or artifacts[source][0].get("strategy_id") != source_strategy
                or artifacts[target][0].get("strategy_id") != strategy
            ):
                conflicts.add(identifier)
                unknown += 1
                continue
            identity = (source, target, strategy, disposition, retracted)
            if identifier in dispositions and dispositions[identifier] != identity:
                conflicts.add(identifier)
            dispositions[identifier] = identity

    # A missing or empty counterpart must never erase saved peer-bearing history.
    missing_scopes = {scope for scope in expected if reconciled.get(scope) != 1}
    unknown += len(missing_scopes)
    for scope in missing_scopes:
        for pair in pairs[scope]:
            output = pair.get("skeptic_output")
            for items in (
                pair.get("peer_handoffs_prompted"),
                output.get("peer_handoff_reviews") if isinstance(output, dict) else None,
            ):
                if isinstance(items, list):
                    for handoff in items:
                        if isinstance(handoff, dict) and isinstance(handoff.get("handoff_id"), str):
                            conflicts.add(handoff["handoff_id"])
    accepted = [value for key, value in dispositions.items() if key not in conflicts]
    active = [value[3] for value in accepted if not value[4]]
    useful = sum(item in ("narrow", "accept_for_local_testing") for item in active)
    known = complete and unknown == 0 and not conflicts
    return {
        "status": "observed" if known else "incomplete",
        "model_reported_useful_known_subtotal": useful,
        "model_reported_useful_total": useful if known else None,
        "rejected_known_subtotal": active.count("reject"),
        "unresolved_known_subtotal": active.count("unresolved"),
        "withdrawn_at_review_known_subtotal": sum(value[4] for value in accepted),
        "unverified_review_observations": unknown,
        "unreconciled_peer_pair_count": len(missing_scopes),
        "conflicting_handoff_identities": len(conflicts),
        "qualification": (
            "Distinct historical wire-supplied handoffs accepted for local testing or "
            "narrowed by a model review; not independent benefit or current validity."
        ),
    }


def passage_development(
    record: dict[str, Any],
    row: dict[str, Any],
    body: dict[str, Any],
) -> dict[str, Any] | None:
    """Count recorded validated citation relations, not actual reading or truth.

    PURPLE's trusted frozen source verifier is the authority. A local helper
    cannot grant its own citation permission, including for imported history.
    """
    if (
        row.get("role") not in ("investigator", "skeptic")
        or row.get("status") != "completed"
        or row.get("observability_conflict")
        or row.get("attempt_status") in ("not_dispatched", "preparing", "reserved")
        or row.get("simulated") is True
        or record.get("simulated") is True
        or record.get("mode") == "mock"
    ):
        return None
    context = _context_from_body(body)
    output = row.get("output")
    if context is None or not isinstance(output, dict):
        return None
    field = "reasoning_steps" if row["role"] == "investigator" else "reasoning_assessments"
    claims = output.get(field)
    passages = context.get("retrieved_source_passages")
    if not isinstance(claims, list) or not isinstance(passages, list):
        return None
    if find_spec("sigma.research_source_quality") is None:
        return None
    source_quality = import_module("sigma.research_source_quality")
    allowed = source_quality.passage_permissions(context, record=record)
    provenance = {
        item["id"]: item
        for item in passages
        if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"] in allowed
    }
    # The saved completed pair owns any recorded withdrawal. An unfinished
    # or ambiguous pair cannot establish that a claim is still active.
    artifacts = record.get("artifacts")
    pair = (
        [
            item
            for item in artifacts
            if isinstance(item, dict)
            and item.get("strategy_id", record.get("strategy_id")) == _strategy(row, record)
            and item.get("strategy_cycle", item.get("sequence")) == row.get("cycle")
        ]
        if isinstance(artifacts, list)
        else []
    )
    withdrawn = None
    artifact_id = None
    if len(pair) == 1 and pair[0].get(f"{row['role']}_output") == output:
        artifact_id = _safe_label(pair[0].get("id"))
        withdrawn = bool(pair[0].get("retracted_by_artifact_ids"))
    links = []
    unknown = 0
    for index, item in enumerate(claims[:128]):
        if not isinstance(item, dict):
            unknown += 1
            continue
        basis = item.get("passage_basis")
        if not isinstance(basis, dict):
            unknown += 1
            continue
        ids = basis.get("cited_passage_ids")
        if (
            not isinstance(ids, list)
            or not ids
            or any(not isinstance(value, str) for value in ids)
            or len(ids) != len(set(ids))
            or ids != item.get("basis_passage_ids")
            or not set(ids) <= set(provenance)
        ):
            unknown += 1
            continue
        try:
            expected = source_quality.claim_basis(item, context, record=record)
        except ValueError:
            unknown += 1
            continue
        if expected != basis:
            unknown += 1
            continue
        links.append(
            {
                "claim_index": index,
                "artifact_id": artifact_id,
                "withdrawn": withdrawn,
                "epistemic_basis": _safe_label(basis.get("epistemic_basis")),
                "passages": [
                    {
                        "passage_id": _safe_label(identifier),
                        "source_id": _safe_label(provenance[identifier].get("source_id")),
                        "content_sha256": _safe_label(provenance[identifier].get("content_sha256")),
                        "extract_sha256": _safe_label(provenance[identifier].get("extract_sha256")),
                    }
                    for identifier in ids
                ],
                "inspection_status": "unknown",
                "independent_verification": None,
            }
        )
    return {
        "recorded_claim_rows": len(claims),
        "validated_citation_relations": links,
        "unknown_claim_rows": unknown + max(0, len(claims) - 128),
        "delivered_passages_with_verified_source": len(provenance),
        "qualification": "A validated citation is not actual inspection or claim verification.",
    }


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
        context = wire_context.decode_context(input_value)
        if not isinstance(context, dict):
            return None
        if pipeline.is_encoded(input_value):
            # Shared dictionaries cross categories. Do not invent attribution or reuse.
            units = [("wire_overhead_or_unknown", "", _wire_bytes(input_value) - 2)]
            for field, category in (("instructions", "instructions"), ("text", "response_schema")):
                if field in body:
                    fingerprint = hashlib.sha256(
                        _json([field, body[field]], canonical=True).encode("utf-8")
                    ).hexdigest()
                    units.append((category, fingerprint, _wire_bytes(body[field])))
            residual = expected_bytes - sum(size for _, _, size in units)
            if residual < 0:
                return None
            if residual:
                units.append(("wire_overhead_or_unknown", "", residual))
            return units
        blocks: dict[str, str] = {}
        measured_context = context
        measured_text = input_value
        if wire_context.is_mixed(input_value):
            envelope = mixed.parse_envelope(input_value)
            measured_context = envelope
            measured_text = input_value[len(mixed.HEADER) :]
            blocks = envelope["toon_blocks"]
        if json.dumps(measured_context, ensure_ascii=False) == measured_text:
            compact = False
        elif _json(measured_context) == measured_text:
            compact = True
        else:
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
            if key in blocks:
                # The whole encoded block is a measured category. Do not
                # pretend to know exact per-record reuse in TOON syntax.
                units.append((category, "", _escaped_bytes(blocks[key], compact=compact)))
                continue
            if isinstance(value, list):
                for item in value:
                    add(category, key, item, _escaped_bytes(item, compact=compact))
            else:
                add(category, key, value, _escaped_bytes(value, compact=compact))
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


def _plain_role_wire(body: dict[str, Any]) -> bool:
    """Exclude optional codecs whose availability can change between projections."""
    value = body.get("input")
    if isinstance(value, list):
        if len(value) != 1 or not isinstance(value[0], dict) or value[0].get("role") != "user":
            return False
        value = value[0].get("content")
    return isinstance(value, str) and value.startswith("{")


def _units_for_verified_wire(
    body: dict[str, Any], size: int, digest: str
) -> list[tuple[str, str, int]] | None:
    # Caller has freshly checked exact full wire digest, size and receipt.
    # Each projection still recomputes history/reuse for its own role/strategy.
    if not _plain_role_wire(body):
        return _units(body, size)
    key = (digest, size)
    with _wire_cache_lock:
        cached = _unit_cache.get(key)
        if cached is not None:
            _unit_cache.move_to_end(key)
            return list(cached)
    units = _units(body, size)
    if units is not None and len(units) <= _MAX_CACHED_UNITS:
        with _wire_cache_lock:
            _unit_cache[key] = tuple(units)
            _unit_cache.move_to_end(key)
            while len(_unit_cache) > _MAX_WIRE_CACHE_ENTRIES:
                _unit_cache.popitem(last=False)
    return units


def _measurement_for_verified_wire(
    config: OptimizationConfig, audit: dict[str, Any]
) -> dict[str, Any] | None:
    # The caller freshly checked the actual full wire. Bind all other inputs
    # used by verified_measurement, including the exact reservation and stage
    # metadata; changed or corrupt metadata must never hit a previous result.
    if not _plain_role_wire(audit["request_body"]):
        return optimization_diagnostics.verified_measurement(config, audit)
    try:
        metadata = _json([audit.get("reserved_request_sha256"), audit.get("context_optimization")])
        if len(metadata) > 16_384:
            return optimization_diagnostics.verified_measurement(config, audit)
        key = (
            audit["request_body_sha256"],
            audit["request_body_bytes"],
            config,
            hashlib.sha256(metadata.encode("utf-8")).hexdigest(),
        )
    except (KeyError, TypeError, ValueError, RecursionError, UnicodeError):
        return optimization_diagnostics.verified_measurement(config, audit)
    with _wire_cache_lock:
        cached = _measurement_cache.get(key)
        if cached is not None:
            _measurement_cache.move_to_end(key)
            return deepcopy(cached)
    result = optimization_diagnostics.verified_measurement(config, audit)
    if result is not None:
        with _wire_cache_lock:
            _measurement_cache[key] = deepcopy(result)
            _measurement_cache.move_to_end(key)
            while len(_measurement_cache) > _MAX_WIRE_CACHE_ENTRIES:
                _measurement_cache.popitem(last=False)
    return result


def _allocate(total: int, weights: dict[str, int]) -> dict[str, int]:
    """Largest remainder apportionment; exactly reconciles to reported input."""
    denominator = sum(weights.values())
    if not denominator:
        return {"wire_overhead_or_unknown": total}
    allocation = {key: total * value // denominator for key, value in weights.items()}
    remainder = total - sum(allocation.values())
    ordered = sorted(weights, key=lambda key: (-(total * weights[key] % denominator), key))
    for key in ordered[:remainder]:
        allocation[key] += 1
    return allocation


def _identifier(row: dict[str, Any]) -> str | None:
    value = row.get("id") or row.get("attempt_id")
    return value if isinstance(value, str) and value else None


def _safe_label(value: Any) -> str | None:
    return (
        value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", value) else None
    )


def _strategy(row: dict[str, Any], record: dict[str, Any]) -> str | None:
    value = row.get("strategy_id")
    if value is None and row.get("role") != "reference_compiler":
        branches = record.get("strategy_runs")
        if not isinstance(branches, list) or len(branches) <= 1:
            value = record.get("strategy_id")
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


def _summary(entries: list[dict[str, Any]], *, complete: bool) -> dict[str, Any]:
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
                "attempt_id": _safe_label(_identifier(row)),
                "strategy_id": _safe_label(row.get("strategy_id")),
                "cycle": row.get("cycle") if type(row.get("cycle")) is int else None,
                "committed": committed,
                "status": _safe_label(row.get("status")),
                "scores": scores,
                "latch": None,  # No durable latch marker in the historical review schema.
            }
        )
    return timeline


def supervisor_slots(record: dict[str, Any], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Retain saved review slots that were never provider attempts."""
    attempts = [row for row in rows if row.get("role") == "supervisor"]
    known = {_identifier(row) for row in attempts if _identifier(row)}
    raw = record.get("supervisor_reviews")
    for row in obs.unique_rows(raw):
        if _identifier(row) in known:
            continue
        if row.get("status") not in ("running", "completed", "failed", "interrupted"):
            attempts.append({**row, "role": "supervisor"})
    # Per-strategy chronological pair slot; retain persisted order within a slot.
    attempts.sort(
        key=lambda row: (
            str(row.get("strategy_id") or ""),
            row["cycle"] if type(row.get("cycle")) is int else float("inf"),
        )
    )
    return supervisor_timeline(attempts)


def project(
    record: dict[str, Any],
    rows: list[dict[str, Any]],
    expanded_steps: list[dict[str, Any]],
    *,
    inventory_complete: bool,
    unrecorded_attempts: int,
    estimate_cost: Callable[[str, dict[str, int | None]], float | None],
    expansion_skips: int = 0,
    continuity: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Shared passive read model for session diagnostics and offline export."""
    simulated = record.get("simulated") is True or record.get("mode") == "mock"
    optimization_config = None
    if "context_optimization_config" in record and not simulated:
        try:
            optimization_config = OptimizationConfig.from_snapshot(
                record["context_optimization_config"]
            )
        except ValueError:
            pass
    credited_optimization_ids: set[str] = set()
    recorded_optimization_ids: set[str] = set()
    audits: dict[tuple[str, str], dict[str, Any]] = {}
    for step in expanded_steps:
        identifier = _identifier(step)
        audit = step.get("provider_input_audit")
        if (
            identifier
            and isinstance(audit, dict)
            and isinstance(audit.get("request_body_sha256"), str)
            and isinstance(audit.get("request_body"), dict)
            and audit.get("status") != "audit_unavailable_or_corrupt"
        ):
            audits[identifier, audit["request_body_sha256"]] = audit

    history: dict[tuple[str, str | None], set[str]] = {}
    uncertain_history: set[tuple[str, str | None]] = set()

    def possibly_same_scope(left: tuple[str, str | None], right: tuple[str, str | None]) -> bool:
        return (left[0] == right[0] or "unknown" in (left[0], right[0])) and (
            left[1] == right[1] or None in (left[1], right[1])
        )

    fingerprints = 0
    analyzed_wire_bytes = 0
    skipped_wire_attempts = expansion_skips
    entries: list[dict[str, Any]] = []
    verified_peer_reviews: list[tuple[dict[str, Any], dict[str, Any]]] = []
    unverified_peer_reviews = 0
    groups: dict[tuple[str, str | None, int | None], list[dict[str, Any]]] = {}
    role_groups: dict[str, list[dict[str, Any]]] = {}
    strategy_groups: dict[str | None, list[dict[str, Any]]] = {}
    for row in rows:
        receipt = obs.receipt_state(row, simulated=simulated)
        if receipt == "not_dispatched":
            continue
        role, strategy = _role(row), _safe_label(_strategy(row, record))
        scope = (role, strategy)
        identifier = _identifier(row)
        cycle = row.get("cycle")
        cycle = cycle if type(cycle) is int else None
        usage = obs.partial_reported_usage(row, simulated=simulated)
        entry: dict[str, Any] = {
            "attempt_id": _safe_label(identifier),
            "role": role,
            "strategy_id": _safe_label(strategy),
            "cycle": cycle,
            "receipt": receipt,
            "status": _safe_label(row.get("status")),
            "attempt_status": _safe_label(row.get("attempt_status")),
            "usage_status": _safe_label(row.get("token_usage_status")),
            "failure_kind": _safe_label(row.get("failure_kind")),
            "resume_sequence": (
                row.get("resume_sequence") if type(row.get("resume_sequence")) is int else None
            ),
            "automatic_retry_of": _safe_label(row.get("automatic_retry_of")),
            "model": _safe_label(row.get("model")),
            "reasoning_effort": _safe_label(row.get("reasoning_effort")),
            "backend_build_commit": _safe_label(row.get("backend_build_commit")),
            **{field: usage.get(field) if usage else None for field in TOKEN_FIELDS},
            "api_rate_equivalent_usd": None,
            "context_allocation": None,
            "context_reuse": None,
            "passage_development": None,
        }
        if usage is not None:
            entry["reasoning_tokens"] = usage.get("reasoning_tokens")
            if entry["reasoning_tokens"] is None:
                entry["reasoning_tokens"] = _reasoning(row, usage)
            model = row.get("model")
            if isinstance(model, str) and all(
                type(usage.get(field)) is int for field in ("input_tokens", "output_tokens")
            ):
                entry["api_rate_equivalent_usd"] = estimate_cost(model, usage)

        audit = row.get("provider_input_audit")
        digest = audit.get("request_body_sha256") if isinstance(audit, dict) else None
        expanded = (
            audits.get((identifier, digest)) if identifier and isinstance(digest, str) else None
        )
        units = None
        verified_wire = False
        if (
            expanded is not None
            and receipt == "confirmed"
            and obs.audit_receipt_basis(row) == "verified_body"
        ):
            size = expanded.get("request_body_bytes")
            if type(size) is int and 0 < size <= MAX_ANALYZED_WIRE_BYTES - analyzed_wire_bytes:
                analyzed_wire_bytes += size
                wire = _json(expanded["request_body"]).encode("utf-8")
                actual_digest = hashlib.sha256(wire).hexdigest()
                verified_wire = actual_digest == digest and len(wire) == size
                units = (
                    _units_for_verified_wire(expanded["request_body"], size, actual_digest)
                    if verified_wire
                    else _units(expanded["request_body"], size)
                )
                if units is not None and not simulated:
                    entry["passage_development"] = passage_development(
                        record, row, expanded["request_body"]
                    )
            else:
                skipped_wire_attempts += 1
        if (
            optimization_config is not None
            and role in ("investigator", "skeptic")
            and identifier is not None
            and identifier not in credited_optimization_ids
            and verified_wire
            and expanded is not None
        ):
            credited_optimization_ids.add(identifier)
            measurement = _measurement_for_verified_wire(optimization_config, expanded)
            if measurement is not None:
                entry["context_optimization"] = measurement
        if (
            optimization_config is not None
            and role in ("investigator", "skeptic")
            and identifier is not None
            and identifier not in recorded_optimization_ids
            and identifier not in credited_optimization_ids
        ):
            recorded = research_admitted_evidence.recorded_optimization(row, optimization_config)
            if recorded is not None:
                recorded_optimization_ids.add(identifier)
                entry["recorded_context_optimization"] = recorded
        if role == "skeptic" and row.get("status") == "completed":
            if (
                verified_wire
                and expanded is not None
                and expanded.get("status") == "provider_response_received"
                and not simulated
                and receipt == "confirmed"
                and not row.get("observability_conflict")
                and row.get("attempt_status") not in ("not_dispatched", "preparing", "reserved")
            ):
                verified_peer_reviews.append((row, expanded["request_body"]))
            else:
                unverified_peer_reviews += 1
        if units is None or role == "unknown" or strategy is None:
            uncertain_history.add(scope)
        if units is not None:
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
                elif (
                    role == "unknown"
                    or strategy is None
                    or any(
                        candidate in uncertain_history
                        for candidate in (
                            scope,
                            (role, None),
                            ("unknown", strategy),
                            ("unknown", None),
                        )
                    )
                    or not inventory_complete
                ):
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
    unknown_roles = any(entry["role"] == "unknown" for entry in entries)
    unknown_strategies = any(entry["strategy_id"] is None for entry in entries)
    unknown_cycles = {
        (entry["role"], entry["strategy_id"]) for entry in entries if entry["cycle"] is None
    }
    changes = recorded_research_changes(continuity)
    source_metrics = source_coverage(record)
    passage_observations = [
        entry["passage_development"]
        for entry in entries
        if entry["passage_development"] is not None
    ]
    source_metrics["attempts_with_validated_passage_inventory"] = len(passage_observations)
    source_metrics["recorded_cited_claim_rows_known_subtotal"] = (
        sum(len(item["validated_citation_relations"]) for item in passage_observations)
        if passage_observations
        else None
    )
    return {
        "version": 1,
        "definitions": {
            "price_basis": PRICE_BASIS,
            "usage_subsets": "cached input is part of input; reasoning is part of output",
            "context_estimate": (
                "byte-weighted allocation of reported input; not exact tokenizer attribution"
            ),
            "reuse": "exact content versions; not semantic equivalence or provider cache hits",
            "supervisor": "advisory process observations, not independent research quality",
        },
        "session": _summary(entries, complete=complete),
        "roles": [
            {"role": key, **_summary(value, complete=complete and not unknown_roles)}
            for key, value in sorted(role_groups.items())
        ],
        "strategies": [
            {
                "strategy_id": key,
                **_summary(value, complete=complete and key is not None and not unknown_strategies),
            }
            for key, value in strategy_groups.items()
        ],
        "turns": [
            {
                "role": key[0],
                "strategy_id": key[1],
                "cycle": key[2],
                **_summary(
                    value,
                    complete=(
                        complete
                        and not unknown_roles
                        and not unknown_strategies
                        and key[1] is not None
                        and key[2] is not None
                        and not any(
                            possibly_same_scope((key[0], key[1]), scope) for scope in unknown_cycles
                        )
                    ),
                ),
            }
            for key, value in groups.items()
        ],
        "attempts": entries,
        "original_settlement": settlement_projection(None),
        **(
            {
                "context_optimization": optimization_diagnostics.summarize(
                    optimization_config, entries, complete=complete
                )
            }
            if optimization_config is not None
            else {}
        ),
        "unattributed_usage": {
            dimension: _summary(
                [entry for entry in entries if entry[field] == missing], complete=False
            )
            for dimension, field, missing in (
                ("role", "role", "unknown"),
                ("strategy", "strategy_id", None),
                ("turn", "cycle", None),
            )
        },
        "unrecorded_attempts": unrecorded_attempts,
        "not_dispatched_attempts": sum(
            row.get("attempt_status") == "not_dispatched" for row in rows
        ),
        "attempts_without_reported_usage": sum(
            entry["input_tokens"] is None or entry["output_tokens"] is None for entry in entries
        ),
        "predispatch_estimates": reservation_estimates(record),
        "analyzed_wire_bytes": analyzed_wire_bytes,
        "wire_attempts_skipped_at_size_limit": skipped_wire_attempts,
        "receipt_counts": {
            kind: sum(entry["receipt"] == kind for entry in entries)
            for kind in ("confirmed", "uncertain", "simulated")
        },
        "source_coverage": source_metrics,
        "peer_transfer_counts": peer_transfer_counts(
            record,
            verified_peer_reviews,
            complete=complete,
            unverified_reviews=unverified_peer_reviews,
        ),
        "recorded_research_changes": changes,
        "advisory": {
            "state": "insufficient_independent_evidence",
            "provider_limit_categories": obs.limit_categories(rows),
            "recorded_blockers": changes.get("blockers"),
            "automatic_stop": False,
        },
        "retry_origins": obs.retry_origins(
            [row for row in rows if row.get("attempt_status") != "not_dispatched"],
            record.get("strategy_id"),
        ),
        "supervisor_timeline": supervisor_slots(record, rows),
        "supervisor_timeline_order": "strategy_then_saved_cycle_then_saved_attempt_order",
    }


def from_saved_record(
    record: dict[str, Any],
    *,
    expand_audit: Callable[[dict[str, Any]], None],
    estimate_cost: Callable[[str, dict[str, int | None]], float | None],
    identity_state: bytes | None = None,
) -> dict[str, Any]:
    """Recompute the same projection for an explicitly private diagnostic export."""
    diagnostic_steps = []
    expanded_steps = []
    remaining = MAX_ANALYZED_WIRE_BYTES
    expansion_skips = 0
    raw_steps = record.get("steps")
    for step in raw_steps if isinstance(raw_steps, list) else []:
        if not isinstance(step, dict):
            continue
        copy = dict(step)
        copy["_observed_audit_integrity"] = None
        saved = step.get("provider_input_audit")
        if isinstance(saved, dict):
            # Legacy/malformed declarations can expand up to the per-body hard limit.
            # Reserve that amount before any decompression; never trust a small
            # unverified declaration to authorize another large expansion.
            size = saved.get("request_body_bytes")
            reservation = 1_000_000
            if remaining < reservation:
                expansion_skips += 1
            else:
                remaining -= reservation
                audit = dict(saved)
                audit.pop("request_body", None)
                expand_audit(audit)
                copy["_observed_audit_integrity"] = audit.get(
                    "status"
                ) != "audit_unavailable_or_corrupt" and isinstance(audit.get("request_body"), dict)
                if copy["_observed_audit_integrity"]:
                    actual = _wire_bytes(audit["request_body"])
                    if type(size) is int and actual == size and actual <= reservation:
                        remaining += reservation - actual
                        expanded_steps.append({**copy, "provider_input_audit": audit})
        diagnostic_steps.append(copy)
    rows, gap = obs.attempts(
        {**record, "steps": diagnostic_steps} if isinstance(raw_steps, list) else record
    )
    outcome = record.get("outcome")
    continuity = outcome.get("continuity_synthesis") if isinstance(outcome, dict) else None
    economics = project(
        record,
        rows,
        expanded_steps,
        inventory_complete=obs.inventory_complete(record, rows, gap),
        unrecorded_attempts=gap,
        estimate_cost=estimate_cost,
        expansion_skips=expansion_skips,
        continuity=continuity if isinstance(continuity, dict) else None,
    )

    from sigma import research_advancement

    economics["advancement_checkpoint"] = research_advancement.checkpoint(
        record, economics, expanded_steps=expanded_steps, identity_state=identity_state
    )
    return economics


def reservation_estimates(record: dict[str, Any]) -> dict[str, Any]:
    """Compare frozen advisory estimates to reported settlement, never authorize dispatch."""
    ledger = record.get("hard_budget_ledger")
    calls = ledger.get("calls") if isinstance(ledger, dict) else None
    if not isinstance(calls, list):
        return {"status": "unavailable", "observed_pairs": 0}
    entries = []
    errors: list[int] = []

    def numeric(value: Any) -> int | float | None:
        return value if type(value) in (int, float) and 0 <= value < math.inf else None

    for row in calls:
        if not isinstance(row, dict):
            continue
        estimated = row.get("estimated_input_tokens")
        if type(estimated) is not int or estimated < 0:
            estimated = None
        actual = row.get("input_tokens") if row.get("status") == "settled" else None
        if type(actual) is not int or actual < 0:
            actual = None
        delta = actual - estimated if actual is not None and estimated is not None else None
        if delta is not None:
            errors.append(delta)
        entries.append(
            {
                "call_id": _safe_label(row.get("call_id")),
                "estimated_input_tokens": estimated,
                "settled_input_tokens": actual,
                "actual_minus_estimate": delta,
                "estimate_basis": _safe_label(row.get("estimate_basis")),
                "price_basis": _safe_label(row.get("estimate_price_basis")),
                "request_body_bytes": numeric(row.get("request_body_bytes")),
                "reserved_output_tokens": numeric(row.get("output_token_reservation")),
                "estimate_input_price_per_million": numeric(
                    row.get("estimate_input_price_per_million")
                ),
                "estimate_output_price_per_million": numeric(
                    row.get("estimate_output_price_per_million")
                ),
                "estimated_cost_usd_uncached_output_reservation": numeric(
                    row.get("estimated_cost_usd_uncached_output_reservation")
                ),
            }
        )
    return {
        "status": "recorded" if errors else "insufficient_settled_pairs",
        "observed_pairs": len(errors),
        "mean_absolute_input_error": (
            sum(abs(error) for error in errors) / len(errors) if errors else None
        ),
        "entries": entries,
        "qualification": "Advisory uncalibrated estimates; hard bounds and actual usage prevail.",
    }


def source_coverage(record: dict[str, Any]) -> dict[str, Any]:
    """Use PURPLE's saved source-quality metadata; legacy extraction is unknown."""
    compilation = record.get("supplied_evidence_compilation")
    rows = compilation.get("sources") if isinstance(compilation, dict) else None
    mandatory = rows if isinstance(rows, list) else record.get("uploaded_project_evidence")
    optional = record.get("optional_external_evidence")
    known_mandatory = isinstance(mandatory, list)
    known_optional = isinstance(optional, list)
    if not known_mandatory and not known_optional:
        return {"status": "unavailable", "independent_claim_verification": None}
    rows = (mandatory if isinstance(mandatory, list) else []) + (
        optional if isinstance(optional, list) else []
    )
    versions: dict[tuple[str, str | None], set[str]] = {}
    retrieval_counts: dict[tuple[str, str | None], set[str]] = {}
    unidentified = 0
    for row in rows:
        if not isinstance(row, dict):
            unidentified += 1
            continue
        identifier = _safe_label(row.get("id"))
        if identifier is None:
            unidentified += 1
            continue
        digest = row.get("content_sha256") or row.get("sha256")
        version = (
            digest if isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest) else None
        )
        quality = row.get("extraction_quality")
        state = quality.get("state") if isinstance(quality, dict) else None
        if state not in ("adequate", "inadequate", "unavailable") or version is None:
            state = "unknown"
        versions.setdefault((identifier, version), set()).add(state)
        raw_retrieval = row.get("retrieval_status") or row.get("status")
        retrieval = (
            raw_retrieval
            if raw_retrieval in ("retrieved", "unavailable", "failed", "not_requested")
            else "unknown"
        )
        retrieval_counts.setdefault((identifier, version), set()).add(retrieval)
    counts: dict[str, int] = dict.fromkeys(("adequate", "inadequate", "unavailable", "unknown"), 0)
    for values in versions.values():
        state = next(iter(values)) if len(values) == 1 else "unknown"
        counts[state] += 1
    return {
        "status": (
            "partial"
            if unidentified or counts["unknown"] or not (known_mandatory and known_optional)
            else "recorded"
        ),
        "inventory_scope": {
            "mandatory_saved_inventory": known_mandatory,
            "optional_saved_inventory": known_optional,
        },
        "retrieval_status": {
            **{
                kind: sum(values == {kind} for values in retrieval_counts.values())
                for kind in ("retrieved", "unavailable", "failed", "not_requested")
            },
            "unknown_or_conflicting": sum(
                len(values) != 1 or "unknown" in values for values in retrieval_counts.values()
            ),
        },
        "source_versions": len(versions),
        "extraction_quality": counts,
        "unidentified_rows": unidentified,
        "inspected_claims": None,
        "independent_claim_verification": None,
        "qualification": "Extraction metadata is not claim inspection or scientific verification.",
    }


def recorded_research_changes(continuity: dict[str, Any] | None) -> dict[str, Any]:
    """Consume GRAY's existing synthesis; do not infer independent novelty or rigor."""
    if not isinstance(continuity, dict):
        return {"status": "unavailable", "independent_advancement_rate": None}
    raw_counts = continuity.get("change_counts")
    counts = {}
    if isinstance(raw_counts, dict):
        for key in (
            "correction_reported",
            "retraction_reported",
            "repetition",
            "first_recorded",
            "refinement_recorded",
            "new_claim_recorded",
            "changed_unclassified",
        ):
            count = raw_counts.get(key)
            if type(count) is int and count >= 0:
                counts[key] = count
    blockers = []
    raw_blockers = continuity.get("blockers")
    if isinstance(raw_blockers, list):
        for blocker in raw_blockers[:8]:
            if isinstance(blocker, dict):
                blockers.append(
                    {
                        "kind": _safe_label(blocker.get("kind")),
                        "code": _safe_label(blocker.get("code")),
                        "source_id": _safe_label(blocker.get("source_id")),
                    }
                )
    return {
        "status": "recorded" if isinstance(raw_counts, dict) else "unavailable",
        "change_counts": counts,
        "blockers": blockers if isinstance(raw_blockers, list) else None,
        "additional_blockers": (
            continuity.get("additional_blockers")
            if type(continuity.get("additional_blockers")) is int
            else None
        ),
        "independent_advancement_rate": None,
        "qualification": "Recorded changes are not independently assessed research quality.",
    }


def obligation_rates(
    ledger: dict[str, Any], *, window_start: str, window_end: str, include_end: bool = False
) -> dict[str, Any]:
    """Consume GREEN's canonical read-only lifecycle, without deriving identities."""
    from datetime import datetime

    def timestamp(value: Any) -> datetime | None:
        if not isinstance(value, str):
            return None
        try:
            parsed = datetime.fromisoformat(value)
            return parsed if parsed.tzinfo is not None else None
        except ValueError:
            return None

    start, end = timestamp(window_start), timestamp(window_end)
    if start is None or end is None or end <= start:
        raise ValueError("Obligation metrics require an ordered timezone-aware window")
    start_bound, end_bound = start, end

    def in_window(at: datetime) -> bool:
        return start_bound <= at and (at <= end_bound if include_end else at < end_bound)

    rows = ledger.get("obligations")
    if not isinstance(rows, list):
        return {"status": "unavailable", "window_start": window_start, "window_end": window_end}
    created: set[str] = set()
    aliases: set[str] = set()
    alias_events: dict[str, tuple[str, str, datetime, str]] = {}
    conflicting_events: set[str] = set()
    alias_event_ids: dict[tuple[str, str], str] = {}
    equivalent_observations: set[tuple[str, str, str]] = set()
    unknown_alias_events = 0
    resolved: set[str] = set()
    reported_resolved: set[str] = set()
    unsupported_resolved: set[str] = set()
    reopened: set[str] = set()
    canonical_v2 = ledger.get("version") == 2
    seen: set[str] = set()
    missing = 0
    for row in rows:
        identifier = row.get("obligation_id") if isinstance(row, dict) else None
        if not isinstance(identifier, str) or identifier in seen:
            missing += 1
            continue
        seen.add(identifier)
        first = timestamp(row.get("first_observed_at"))
        if first is None:
            missing += 1
        elif in_window(first):
            created.add(identifier)
        for alias in row.get("alias_ids", []) if isinstance(row.get("alias_ids"), list) else []:
            if isinstance(alias, str) and alias != identifier:
                aliases.add(alias)
        alias_history = row.get("alias_observations")
        if isinstance(alias_history, list):
            for observation in alias_history:
                if not isinstance(observation, dict):
                    unknown_alias_events += 1
                    continue
                # Equivalent-original observations are not timed merges.
                observed_at = timestamp(observation.get("observed_at"))
                text = observation.get("text")
                if (
                    observation.get("kind") == "equivalent_original_observed"
                    and observed_at is not None
                    and in_window(observed_at)
                    and isinstance(text, str)
                ):
                    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
                    equivalent_observations.add((identifier, digest, observed_at.isoformat()))
                if observation.get("kind") == "equivalent_original_observed":
                    # Observation of equivalent wording is not an allocator event.
                    continue
                at = timestamp(observation.get("merge_at"))
                alias = observation.get("alias_id")
                event_id = observation.get("event_id")
                group = observation.get("equivalence_key")
                if (
                    observation.get("kind") != "canonical_alias_recorded"
                    or observation.get("canonical_id") != identifier
                    or at is None
                    or timestamp(observation.get("observed_at")) != at
                    or not isinstance(alias, str)
                    or re.fullmatch(r"[0-9a-f]{64}", alias) is None
                    or not isinstance(event_id, str)
                    or re.fullmatch(r"[0-9a-f]{64}", event_id) is None
                    or not isinstance(group, str)
                    or re.fullmatch(r"[0-9a-f]{64}", group) is None
                ):
                    unknown_alias_events += 1
                    continue
                event = (identifier, alias, at, group)
                previous_event = alias_events.setdefault(event_id, event)
                if previous_event != event:
                    conflicting_events.add(event_id)
                pair = (identifier, alias)
                previous_id = alias_event_ids.setdefault(pair, event_id)
                if previous_id != event_id:
                    conflicting_events.update((previous_id, event_id))
        elif row.get("alias_ids"):
            unknown_alias_events += 1
        history = row.get("disposition_history")
        if (
            history is None
            and ledger.get("disposition_history_complete") is True
            and isinstance(row.get("original_observations"), list)
            and row.get("status") == "unresolved"
        ):
            history = []
        if not isinstance(history, list):
            missing += 1
            continue
        previous = None
        previous_at = None
        transitions: list[tuple[datetime, str, bool]] = []
        for event in history:
            if not isinstance(event, dict):
                missing += 1
                break
            status = event.get("status")
            at = timestamp(event.get("observed_at") or event.get("timestamp"))
            if (
                at is None
                or not isinstance(status, str)
                or (previous_at is not None and at < previous_at)
            ):
                missing += 1
                break
            supported = canonical_v2 and event.get("basis_validation") == "accepted_exact_wire"
            transitions.append((at, status, supported))
            previous_at = at
        else:
            for at, status, supported in transitions:
                # The canonical event retains the reported disposition even
                # when its accepted basis was unavailable. Never promote it.
                effective = status
                if status in ("addressed", "superseded", "retracted") and not supported:
                    effective = "unresolved"
                if in_window(at):
                    if status == "addressed":
                        reported_resolved.add(identifier)
                        if not supported:
                            unsupported_resolved.add(identifier)
                        elif previous != "addressed":
                            resolved.add(identifier)
                    if (
                        previous in ("addressed", "superseded", "retracted")
                        and effective in ("unresolved", "actionable", "blocked")
                        and status == effective
                    ):
                        reopened.add(identifier)
                previous = effective
    timed_events = sum(
        event_id not in conflicting_events and in_window(event[2])
        for event_id, event in alias_events.items()
    )
    unknown_alias_events += len(conflicting_events)
    duration_hours = (end - start).total_seconds() / 3600
    complete = (
        missing == 0
        and ledger.get("unavailable_session_count") == 0
        and ledger.get("disposition_history_complete") is not False
        and ledger.get("chronology_unknown_count", 0) == 0
        and ledger.get("chronology_status") != "partial"
    )
    resolution_complete = complete and canonical_v2
    counts = ledger.get("counts")
    reported_counts = ledger.get("reported_counts")
    current_addressed = counts.get("addressed") if isinstance(counts, dict) else None
    current_reported = (
        reported_counts.get("addressed") if isinstance(reported_counts, dict) else None
    )
    return {
        "status": "observed" if complete else "incomplete",
        "window_start": window_start,
        "window_end": window_end,
        "window_end_inclusive": include_end,
        "unique_created": len(created),
        "unique_addressed": len(resolved),
        "unique_reported_addressed": len(reported_resolved),
        "unique_unsupported_reported_addressed": len(unsupported_resolved),
        "unique_reopened": len(reopened),
        "current_effective_addressed": current_addressed if canonical_v2 else None,
        "current_reported_addressed": current_reported if canonical_v2 else None,
        "resolution_basis": "accepted_exact_wire_history" if canonical_v2 else "unavailable",
        "observed_aliases_all_time": len(aliases),
        "observed_timed_alias_merges": timed_events,
        "conflicting_alias_event_count": len(conflicting_events),
        "alias_history_complete": ledger.get("alias_history_complete") is True,
        "equivalent_original_observations": len(equivalent_observations),
        "unknown_alias_timing_observations": unknown_alias_events,
        "deduplication_rate": (
            timed_events / duration_hours
            if complete
            and unknown_alias_events == 0
            and ledger.get("alias_history_complete") is True
            else None
        ),
        "creation_per_hour": len(created) / duration_hours if complete else None,
        "resolution_per_hour": len(resolved) / duration_hours if resolution_complete else None,
        "unknown_observations": missing,
        "limitations": (
            "Historical accepted-wire resolutions may later reopen or be invalidated; "
            "current effective counts are separate. Neither establishes scientific truth."
        ),
    }


def project_obligation_rates(ledger: dict[str, Any]) -> dict[str, Any]:
    """Use the canonical observed checkpoint envelope, not the current clock."""
    window = ledger.get("observed_window")
    unavailable = {"status": "unavailable", "scope": "project_observed_checkpoint_window"}
    if not isinstance(window, dict) or window.get("status") != "available":
        return unavailable
    start, end = window.get("window_start"), window.get("window_end")
    if not isinstance(start, str) or not isinstance(end, str):
        return unavailable
    try:
        result = obligation_rates(ledger, window_start=start, window_end=end, include_end=True)
    except ValueError:
        return unavailable
    return {
        **result,
        "scope": "project_observed_checkpoint_window",
        "window_basis": "saved_session_creation_and_last_checkpoint",
        "incomplete_session_count": window.get("incomplete_session_count"),
    }


def frozen_obligation_rates(
    records: list[dict[str, Any]], *, identity_state: bytes | None, unavailable: int = 0
) -> dict[str, Any]:
    """Project private export from captured records and frozen identity bytes only."""
    if find_spec("sigma.obligation_lifecycle") is None:
        return {"status": "unavailable", "reason": "canonical_lifecycle_not_integrated"}
    lifecycle = import_module("sigma.obligation_lifecycle")
    sessions = import_module("sigma.research_sessions")
    if identity_state is None:
        return {"status": "unavailable", "reason": "canonical_identity_snapshot_missing"}
    artifacts = []
    accepted_steps = []
    for record in sorted(records, key=lambda item: str(item.get("created_at", ""))):
        raw = record.get("artifacts")
        if not isinstance(raw, list):
            unavailable += 1
            continue
        if len(artifacts) + len(raw) > 4096:
            return {"status": "unavailable", "reason": "artifact_inventory_size_limit"}
        for item in raw:
            if not isinstance(item, dict):
                unavailable += 1
                continue
            artifact = dict(item)
            artifact.setdefault("session_id", record.get("id"))
            artifact.setdefault("project_id", record.get("project_id"))
            artifacts.append(artifact)
        steps = record.get("steps")
        if isinstance(steps, list):
            if len(accepted_steps) + len(steps) > 4096:
                return {"status": "unavailable", "reason": "accepted_step_inventory_size_limit"}
            for step in steps:
                if isinstance(step, dict) and step.get("role") == "skeptic":
                    accepted_steps.append({**step, "session_id": record.get("id")})
    from inspect import signature

    from sigma.projects import ProjectError

    try:
        if "accepted_steps" not in signature(sessions.obligation_ledger_view).parameters:
            return {"status": "unavailable", "reason": "canonical_v2_lifecycle_not_integrated"}
        ledger = sessions.obligation_ledger_view(
            artifacts, identity_state=identity_state, accepted_steps=accepted_steps
        )
    except ProjectError:
        return {"status": "unavailable", "reason": "canonical_identity_snapshot_invalid"}
    ledger["unavailable_session_count"] = unavailable
    ledger["observed_window"] = lifecycle.observed_window(records, unavailable)
    return project_obligation_rates(ledger)


def attach_independent_advisory(
    metrics: dict[str, Any], windows: list[dict[str, Any]], *, saved_records: list[dict[str, Any]]
) -> dict[str, Any]:
    """Explicit human/offline read-model attachment; never saved into active control state."""
    from sigma import rq_benchmarks

    existing = metrics.get("advisory")
    existing = existing if isinstance(existing, dict) else {}
    blockers = existing.get("recorded_blockers")
    blockers = blockers if isinstance(blockers, list) else []
    return {
        **metrics,
        "advisory": {
            **existing,
            **rq_benchmarks.advisory(windows, blockers, saved_records=saved_records),
        },
    }
