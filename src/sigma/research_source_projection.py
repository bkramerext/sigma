"""Bounded, passive source-quality view over an authorized saved session snapshot.

The caller owns project/guest authorization and snapshot selection. This view
never performs acquisition, edits a record, or grants citation permissions.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime
from typing import Any

from sigma import research_source_quality as quality
from sigma import session_observability as observability

MAX_ROWS = 128
MAX_AUDITS = 512
MAX_IDS = 64
_TERMINAL_AUDIT = "provider_response_received"


def _identifier(value: Any) -> str | None:
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", value):
        return value
    return None


def _digest(value: Any) -> str | None:
    return value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) else None


def _date(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return None
    return value


def _key(source: Any) -> tuple[str | None, str | None, str | None]:
    return (
        _identifier(source.get("id")),
        _digest(source.get("content_sha256") or source.get("sha256")),
        _digest(source.get("excerpt_sha256")),
    )


def _exact_context(step: dict[str, Any]) -> dict[str, Any] | None:
    from sigma.research_sessions import _expand_role_input_audit

    audit = step.get("provider_input_audit")
    if (
        not isinstance(audit, dict)
        or audit.get("status") != _TERMINAL_AUDIT
        or audit.get("kind") != "exact_provider_request_body"
        or audit.get("version") != 1
        or audit.get("encoding") != "zlib+base64-json"
        or type(audit.get("request_body_bytes")) is not int
        or observability._identity_conflict(step)
    ):
        return None
    copy = dict(audit)
    copy.pop("request_body", None)
    _expand_role_input_audit(copy)
    body = copy.get("request_body")
    if not isinstance(body, dict) or copy.get("status") != _TERMINAL_AUDIT:
        return None
    value = body.get("input")
    if isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict):
        value = value[0].get("content") if value[0].get("role") == "user" else None
    if not isinstance(value, str):
        return None
    try:
        from sigma.context_optimization.wire_context import decode_context

        context = decode_context(value)
        if (
            not isinstance(context, dict)
            or context.get("cycle") != step.get("cycle")
            or context.get("strategy", {}).get("id") != step.get("strategy_id")
            or body["text"]["format"]["name"] != f"research_{step['role']}"
        ):
            return None
    except (KeyError, AttributeError, TypeError, ValueError, RecursionError):
        return None
    return context


def _row(session_id: str, source: dict[str, Any], origin: str) -> dict[str, Any]:
    identifier, version, extract = _key(source)
    readiness = quality.source_readiness([source])["sources"][0]
    state = readiness["quality"]
    reason = readiness["reason"]
    if state not in ("adequate", "partial", "inadequate", "unknown"):
        state = "unknown"
    if not isinstance(reason, str) or not re.fullmatch(r"[a-z_]{1,64}", reason):
        reason = "unknown"
    retrieval = readiness["retrieval_status"]
    if retrieval not in ("retrieved", "unavailable"):
        retrieval = "unknown"
    return {
        "session_id": session_id,
        "source_id": identifier,
        "content_sha256": version,
        "extract_sha256": extract,
        "origin": origin,
        "retrieval_status": retrieval,
        "extraction_state": state,
        "extraction_reason": reason,
        "incomplete_extract": source.get("incomplete_extract")
        if type(source.get("incomplete_extract")) is bool
        else None,
        "document_remainder_status": quality._remainder_status(source),
        "publication_date": _date(source.get("publication_date")),
        "retrieved_at": _date(source.get("retrieved_at")),
        "current_use_status": "unknown",
        "supplied_passage_ids": None,
        "cited_passage_ids": None,
        "claimed_inspected_passage_ids": None,
        "inspection_status": "unknown",
        "independently_verified": False,
        "audit_coverage": "unknown",
        "omitted_passage_count": 0,
    }


def _source_rows(record: dict[str, Any]) -> list[tuple[dict[str, Any], str]]:
    from sigma import research_source_versions

    stage = record.get("supplied_evidence_compilation")
    mandatory = stage.get("sources") if isinstance(stage, dict) else None
    if not isinstance(mandatory, list):
        mandatory = record.get("uploaded_project_evidence")
    if research_source_versions.FIELD in record:
        mandatory = research_source_versions.historical_rows(record)
    optional = record.get("optional_external_evidence")
    return [
        (row, origin)
        for rows, origin in ((mandatory, "mandatory"), (optional, "optional"))
        if isinstance(rows, list)
        for row in rows
        if isinstance(row, dict)
    ]


def _step_relations(
    record: dict[str, Any], step: dict[str, Any], context: dict[str, Any]
) -> tuple[dict[str, tuple[str | None, str | None, str | None]], set[str], set[str], bool]:
    passages = context.get("retrieved_source_passages", [])
    if not isinstance(passages, list):
        return {}, set(), set(), False
    allowed = quality.passage_permissions(context, record=record, historical=True)
    by_id = {
        row["id"]: (
            _identifier(row.get("source_id")),
            _digest(row.get("content_sha256")),
            _digest(row.get("extract_sha256")),
        )
        for row in passages
        if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"] in allowed
    }
    complete = all(isinstance(row, dict) and row.get("id") in by_id for row in passages)
    output = step.get("output")
    field = "reasoning_steps" if step["role"] == "investigator" else "reasoning_assessments"
    claims = output.get(field) if isinstance(output, dict) else None
    cited: set[str] = set()
    inspected: set[str] = set()
    if not isinstance(claims, list):
        return by_id, cited, inspected, False
    for claim in claims:
        if not isinstance(claim, dict):
            complete = False
            continue
        basis = claim.get("passage_basis")
        if not isinstance(basis, dict):
            if claim.get("basis_passage_ids") or claim.get("claimed_inspected_passage_ids"):
                complete = False
            continue
        ids = basis.get("cited_passage_ids")
        reported = basis.get("claimed_inspected_passage_ids")
        if (
            not isinstance(ids, list)
            or not isinstance(reported, list)
            or any(not isinstance(item, str) for item in [*ids, *reported])
            or len(ids) != len(set(ids))
            or len(reported) != len(set(reported))
            or not set(ids) <= allowed
            or not set(reported) <= set(ids)
            or ids != claim.get("basis_passage_ids", [])
            or reported != claim.get("claimed_inspected_passage_ids", [])
            or basis.get("independently_verified") is not False
            or (reported and basis.get("inspection_status") != "model_reported")
        ):
            complete = False
            continue
        cited.update(ids)
        inspected.update(reported)
    return by_id, cited, inspected, complete


def source_quality_view(
    sessions: list[dict[str, Any]], unavailable_session_count: int = 0
) -> dict[str, Any]:
    """Project-local saved inventory, with explicit unknown and bounded omissions."""
    from sigma import research_source_versions

    rows: list[dict[str, Any]] = []
    unavailable_audits = 0
    omitted_rows = 0
    remaining_audits = MAX_AUDITS
    partial = bool(unavailable_session_count)
    for record in sorted(sessions, key=lambda item: str(item.get("id", ""))):
        session_id = _identifier(record.get("id"))
        if session_id is None:
            partial = True
            continue
        originals = _source_rows(record)
        trusted, _ = quality._trusted_sources(record)
        trusted_keys = {_key(source) for source in trusted}
        versioned = research_source_versions.FIELD in record
        active_valid = not versioned or research_source_versions.wire_reference(record) is not None
        partial = partial or not active_valid
        versions = Counter(_key(source) for source, _ in originals)
        retracted = {
            _key(source)[:2]
            for source, _ in originals
            if source.get("retracted") or source.get("retracted_by_artifact_ids")
        }
        selected: dict[tuple[str | None, str | None, str | None], list[dict[str, Any]]] = {}
        for source, origin in originals:
            if len(rows) >= MAX_ROWS:
                omitted_rows += 1
                continue
            row = _row(session_id, source, origin)
            key = _key(source)
            if all(key[:2]) and key[:2] in retracted:
                row["current_use_status"] = "retracted"
            elif versions[key] > 1 and key not in trusted_keys:
                row["current_use_status"] = "conflicting"
            elif key in trusted_keys:
                row["current_use_status"] = "eligible"
            elif source.get("status") == "unavailable" or row["extraction_state"] == "inadequate":
                row["current_use_status"] = "unavailable"
            elif versioned and active_valid and origin == "mandatory":
                row["current_use_status"] = "historical_currently_inactive"
            selected.setdefault(key, []).append(row)
            rows.append(row)
            partial = partial or row["extraction_state"] == "unknown" or not all(key)
        if not selected:
            continue
        raw_steps = record.get("steps")
        if not isinstance(raw_steps, list):
            partial = True
            continue
        completed = [
            step
            for step in raw_steps
            if isinstance(step, dict)
            and step.get("role") in ("investigator", "skeptic")
            and step.get("status") == "completed"
        ]
        counts = Counter(_identifier(step.get("id")) for step in completed)
        slots = Counter(
            (_identifier(step.get("strategy_id")), str(step.get("cycle")), step["role"])
            for step in completed
        )
        supplied: dict[tuple[Any, ...], set[str]] = {}
        cited: dict[tuple[Any, ...], set[str]] = {}
        inspected: dict[tuple[Any, ...], set[str]] = {}
        verified = 0
        gaps = 0
        for step in completed:
            identity = _identifier(step.get("id"))
            if remaining_audits <= 0:
                gaps += 1
                continue
            remaining_audits -= 1
            context = (
                _exact_context(step)
                if identity is not None
                and counts[identity] == 1
                and slots[
                    (_identifier(step.get("strategy_id")), str(step.get("cycle")), step["role"])
                ]
                == 1
                and not step.get("observability_conflict")
                and step.get("attempt_status") not in ("not_dispatched", "preparing", "reserved")
                and not step.get("simulated")
                and not record.get("simulated")
                and record.get("mode") != "mock"
                else None
            )
            if context is None:
                gaps += 1
                continue
            try:
                by_id, citation_ids, inspection_ids, complete = _step_relations(
                    record, step, context
                )
            except (TypeError, ValueError, KeyError, AttributeError, RecursionError):
                gaps += 1
                continue
            verified += 1
            if not complete:
                gaps += 1
            for identifier, key in by_id.items():
                supplied.setdefault(key, set()).add(identifier)
                if identifier in citation_ids:
                    cited.setdefault(key, set()).add(identifier)
                if identifier in inspection_ids:
                    inspected.setdefault(key, set()).add(identifier)
        unavailable_audits += gaps
        partial = partial or bool(gaps) or not verified
        for key, group in selected.items():
            for row in group:
                # A retired source can retain an as-of citation; retracted or
                # conflicting evidence remains unavailable for positive attribution.
                if not verified or row["current_use_status"] not in (
                    "eligible",
                    "historical_currently_inactive",
                ):
                    continue
                ids = sorted(supplied.get(key, set()))
                chosen = set(ids[:MAX_IDS])
                row["supplied_passage_ids"] = sorted(chosen)
                row["cited_passage_ids"] = sorted(chosen & cited.get(key, set()))
                row["claimed_inspected_passage_ids"] = sorted(chosen & inspected.get(key, set()))
                row["inspection_status"] = (
                    "model_reported" if row["claimed_inspected_passage_ids"] else "unknown"
                )
                row["omitted_passage_count"] = max(0, len(ids) - MAX_IDS)
                row["audit_coverage"] = "partial" if gaps or len(ids) > MAX_IDS else "complete"
                partial = partial or len(ids) > MAX_IDS
    return {
        "rows": rows,
        "coverage_status": "partial" if partial or omitted_rows else "recorded",
        "unavailable_session_count": unavailable_session_count,
        "unavailable_audit_count": unavailable_audits,
        "omitted_row_count": omitted_rows,
    }
