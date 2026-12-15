"""Provider-free projections of existing session checkpoints.

These helpers never dispatch, reserve, retry, mutate budgets, or probe tools.
The diagnostic clock and attempt metadata are optional persisted observations.
Historical gaps remain unknown; these helpers never change enforcement.
"""

from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Any, Literal, cast

ATTEMPT_INVENTORY_VERSION = 2

_ACTIVE = ("queued", "running")
_TERMINAL = ("completed", "ended", "failed", "stopped")


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        return parsed if parsed.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None


def _number(value: Any) -> float | None:
    if type(value) not in (int, float):
        return None
    try:
        result = float(value)
    except OverflowError:
        return None
    return result if math.isfinite(result) and result >= 0 else None


def _seconds(start: Any, finish: Any) -> float | None:
    first, last = _timestamp(start), _timestamp(finish)
    if first is None or last is None:
        return None
    return _number((last - first).total_seconds())


def new_clock(started_at: str) -> dict[str, Any]:
    return {
        "version": 1,
        "active_seconds": 0.0,
        "active_since": started_at,
        "inactive_since": None,
        "active_uncertain": False,
        "terminal_at": None,
    }


def checkpoint_clock(record: dict[str, Any], now: datetime) -> None:
    """Checkpoint the union of active intervals at durable save boundaries."""
    clock = record.get("observability_clock")
    if not isinstance(clock, dict) or clock.get("version") != 1:
        return
    stamp = now.isoformat()
    status = record.get("status")
    previous_start = clock.get("active_since")
    if previous_start is not None:
        # A confirmed Stop/provider-limit timestamp may precede persistence.
        end = stamp
        if status not in _ACTIVE:
            stopped = record.get("stopped_at")
            if (
                _seconds(previous_start, stopped) is not None
                and _seconds(stopped, stamp) is not None
            ):
                end = stopped
            elif _timestamp(stopped) is not None and _seconds(stopped, previous_start) is not None:
                clock["active_uncertain"] = True
                clock["active_seconds"] = None
                end = previous_start
        interval = _seconds(previous_start, end)
        previous = _number(clock.get("active_seconds"))
        if previous is None or interval is None:
            clock["active_uncertain"] = True
        else:
            clock["active_seconds"] = previous + interval
        if status in _ACTIVE and interval is None:
            # Do not double-count when the wall clock catches up after rollback.
            return
        clock["active_since"] = stamp if status in _ACTIVE else None
        if status not in _ACTIVE:
            clock["inactive_since"] = end
    elif status in _ACTIVE:
        clock["active_since"] = stamp
        clock["inactive_since"] = None
    elif clock.get("inactive_since") is None:
        clock["inactive_since"] = stamp

    if status in _ACTIVE:
        clock["terminal_at"] = None
    elif status in _TERMINAL and clock.get("terminal_at") is None:
        stopped = record.get("stopped_at")
        start = record.get("created_at") or record.get("started_at")
        clock["terminal_at"] = (
            stopped
            if status == "stopped"
            and _seconds(start, stopped) is not None
            and _seconds(stopped, stamp) is not None
            else stamp
        )


def invalidate_open_clock(record: dict[str, Any]) -> None:
    """Retain completed intervals, but do not charge an unknown dead-worker gap."""
    clock = record.get("observability_clock")
    if isinstance(clock, dict) and clock.get("active_since") is not None:
        clock["active_uncertain"] = True
        clock["active_since"] = None


def session_times(record: dict[str, Any], now: datetime) -> dict[str, float | None]:
    clock = record.get("observability_clock")
    active = None
    lower_bound = None
    stamp = now.isoformat()
    status = record.get("status")
    end = stamp
    if status in _TERMINAL:
        recorded_end = clock.get("terminal_at") if isinstance(clock, dict) else None
        end = recorded_end or (
            record.get("stopped_at") or record.get("updated_at")
            if status == "stopped"
            else record.get("updated_at")
        )
    start = record.get("created_at") or record.get("started_at")
    wall = _seconds(start, end)
    if isinstance(clock, dict) and clock.get("version") == 1:
        lower_bound = _number(clock.get("active_seconds"))
        current = _seconds(clock.get("active_since"), stamp) if status in _ACTIVE else 0.0
        consistent = status in _ACTIVE or clock.get("active_since") is None
        if (
            lower_bound is not None
            and current is not None
            and consistent
            and not clock.get("active_uncertain")
        ):
            active = lower_bound + current
        if active is not None and (wall is None or active > wall):
            active = None
        if lower_bound is not None and wall is not None and lower_bound > wall:
            lower_bound = None
    # Legacy event history does not prove continuous activity. Without a
    # diagnostic clock, only wall time is established by saved timestamps.
    return {
        "wall_seconds": wall,
        "active_seconds": active,
        "active_seconds_lower_bound": lower_bound,
    }


def _identity(row: dict[str, Any]) -> str | None:
    key = row.get("id") or row.get("attempt_id")
    return key if isinstance(key, str) and key else None


_AUDIT_EVIDENCE_FIELDS = (
    "version",
    "encoding",
    "request_body_bytes",
    "compressed_envelope_present",
    "kind",
    "status",
    "request_body_sha256",
    "provider_request_id",
    "provider_response_id",
    "attempt_id",
)


def _audit_evidence(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    evidence = {key: value[key] for key in _AUDIT_EVIDENCE_FIELDS if value.get(key) is not None}
    if "request_body_compressed" in value:
        evidence["compressed_envelope_present"] = True
    return evidence


def _aliases(row: dict[str, Any]) -> set[str]:
    aliases = {
        value for key in ("id", "attempt_id") if isinstance(value := row.get(key), str) and value
    }
    saved = row.get("observability_aliases")
    if row.get("observability_conflict") and isinstance(saved, list):
        aliases.update(value for value in saved if isinstance(value, str) and value)
    return aliases


def _identity_conflict(row: dict[str, Any]) -> bool:
    if len(_aliases(row)) > 1 or any(
        row.get(key) is not None and (not isinstance(row[key], str) or not row[key])
        for key in ("id", "attempt_id", "provider_request_id", "provider_response_id")
    ):
        return True
    audit = row.get("provider_input_audit")
    if not isinstance(audit, dict):
        return False
    for key in ("provider_request_id", "provider_response_id", "attempt_id"):
        values = [value for value in (row.get(key), audit.get(key)) if value is not None]
        if key == "attempt_id" and _identity(row) is not None:
            values.append(_identity(row))
        if any(not isinstance(value, str) or not value for value in values):
            return True
        if values and any(value != values[0] for value in values[1:]):
            return True
    return False


def failure_message_class(row: dict[str, Any]) -> str | None:
    """Compare only the bounded classifications used by the existing counters."""
    message = row.get("failure_message")
    if not isinstance(message, str) or not message:
        return None
    message = message[:4096]
    if "timeout" in message.lower():
        return "timed out"
    match = re.search(r"HTTP\s+(\d{3})", message)
    return "rejected" if match and 400 <= int(match.group(1)) < 500 else "failed"


def _disagree(first: dict[str, Any], second: dict[str, Any], fields: tuple[str, ...]) -> bool:
    return any(
        first.get(key) is not None
        and second.get(key) is not None
        and (type(first[key]) is not type(second[key]) or first[key] != second[key])
        for key in fields
    )


def _conflicts(first: dict[str, Any], second: dict[str, Any]) -> bool:
    fields = (
        "status",
        "role",
        "strategy_id",
        "cycle",
        "attempt_status",
        "request_id",
        "purpose",
        "request_body_bytes",
        "token_usage",
        "observed_token_usage",
        "token_usage_status",
        "usage_status",
        "model",
        "reasoning_effort",
        "backend_build_commit",
        "started_at",
        "finished_at",
        "id",
        "attempt_id",
        "number",
        "assessment",
        "output",
        "provider_attempt_duration_seconds",
        "provider_error_code",
        "provider_http_status",
        "retry_decision",
        "automatic_retry_of",
        "resume_sequence",
        "execution_settings",
        "observed_cached_input_tokens",
        "observed_reasoning_tokens",
        "observed_cache_metadata_status",
        "provider_response_observed",
        "_observed_audit_integrity",
        "simulated",
        "provider_response_channel",
        "provider_response_status",
        "provider_request_id",
        "provider_response_id",
        "provider_stream_event",
        "diagnostic_provider_http_status",
        "diagnostic_provider_error_code",
        "failure_kind",
        "failure_type",
        "failure_exception_type",
        "validation_failure",
        "mode",
    )
    if _identity_conflict(first) or _identity_conflict(second):
        return True
    first_failure = failure_message_class(first)
    second_failure = failure_message_class(second)
    if first_failure is not None and second_failure is not None and first_failure != second_failure:
        return True
    left_id, right_id = _identity(first), _identity(second)
    if left_id is not None and right_id is not None and left_id != right_id:
        return True
    if _disagree(first, second, fields):
        return True
    left = first.get("provider_input_audit")
    right = second.get("provider_input_audit")
    if left is not None and right is not None:
        if not isinstance(left, dict) or not isinstance(right, dict):
            return True
        if _disagree(_audit_evidence(left), _audit_evidence(right), _AUDIT_EVIDENCE_FIELDS):
            return True
    # Some historical schemas saved response/request IDs at the top level
    # rather than inside the input audit. Compare both explicit locations.
    for key in ("provider_request_id", "provider_response_id"):
        values = [
            value
            for value in (
                first.get(key),
                second.get(key),
                _audit_evidence(left).get(key),
                _audit_evidence(right).get(key),
            )
            if value is not None
        ]
        if values and any(value != values[0] for value in values[1:]):
            return True
    return False


def _combine(first: dict[str, Any], second: dict[str, Any]) -> dict[str, Any]:
    if (
        first.get("observability_conflict")
        or second.get("observability_conflict")
        or _conflicts(first, second)
    ):
        # Preserve identity for the inventory, not a disputed usage/result.
        left_id, right_id = _identity(first), _identity(second)
        return {
            "id": left_id if left_id == right_id else None,
            "observability_aliases": sorted(_aliases(first) | _aliases(second)),
            "number": first.get("number") if first.get("number") == second.get("number") else None,
            "role": first.get("role") if first.get("role") == second.get("role") else None,
            "observability_conflict": True,
        }
    merged = {**second, **{key: value for key, value in first.items() if value is not None}}
    # A sparse duplicate must not conceal affirmative or contradictory audit
    # evidence. Project only the bounded audit fields; never compare/copy a
    # provider request body into the reconciled observation.
    left = first.get("provider_input_audit")
    right = second.get("provider_input_audit")
    if isinstance(left, dict) or isinstance(right, dict):
        merged["provider_input_audit"] = {**_audit_evidence(right), **_audit_evidence(left)}
    return merged


def unique_rows(value: Any) -> list[dict[str, Any]]:
    """Reconcile connected identity aliases; keep contradictions as unknown rows."""
    if not isinstance(value, list):
        return []
    result: list[dict[str, Any] | None] = []
    seen: dict[str, int] = {}
    for row in value:
        if not isinstance(row, dict):
            continue
        aliases = _aliases(row)
        if _identity_conflict(row):
            row = _combine(row, row)
        indices = sorted({seen[key] for key in aliases if key in seen})
        if not indices:
            index = len(result)
            result.append(row)
        else:
            index = indices[0]
            for other in indices:
                previous = result[other]
                if previous is not None:
                    aliases.update(_aliases(previous))
                    row = _combine(previous, row)
                if other != index:
                    result[other] = None
            result[index] = row
        for key in aliases:
            seen[key] = index
    return [row for row in result if row is not None]


def inventory_complete(
    record: dict[str, Any],
    rows: list[dict[str, Any]],
    gap: int,
    *,
    include_auxiliary: bool = False,
) -> bool:
    if gap or type(record.get("calls_used")) is not int or record["calls_used"] < 0:
        return False
    for key in ("steps", "supervisor_reviews"):
        source = record.get(key, [] if key == "supervisor_reviews" else None)
        if not isinstance(source, list) or any(not isinstance(row, dict) for row in source):
            return False
    if include_auxiliary:
        source = record.get("obligation_curation_attempts", [])
        if not isinstance(source, list) or any(
            not isinstance(row, dict)
            or not isinstance(row.get("request_id"), str)
            or not row["request_id"]
            or row.get("attempt_status")
            not in (
                "preparing",
                "dispatched_unknown",
                "settled",
                "unknown",
                "rejected",
                "not_dispatched",
            )
            for row in source
        ):
            return False
    compiler = record.get("reference_compilation")
    if isinstance(compiler, dict) and "attempts" in compiler:
        source = compiler["attempts"]
        if not isinstance(source, list) or any(not isinstance(row, dict) for row in source):
            return False
    counted = sum(
        row.get("role") != "reference_compiler" and row.get("attempt_status") != "not_dispatched"
        for row in rows
    )
    return counted == record["calls_used"] and all(
        not row.get("observability_conflict")
        and not (
            row.get("attempt_status") in ("preparing", "reserved")
            and row.get("status") in ("completed", "incomplete")
        )
        and (
            _identity(row) is not None
            or (row.get("role") == "reference_compiler" and type(row.get("number")) is int)
        )
        and (
            row.get("attempt_status") == "not_dispatched"
            or row.get("status") in ("running", "completed", "failed", "incomplete", "interrupted")
        )
        for row in rows
    )


def compiler_execution(stage: dict[str, Any]) -> dict[str, Any]:
    saved = stage.get("attempt_execution")
    metadata = saved if isinstance(saved, dict) else {}
    return {
        **{
            key: metadata[key]
            for key in (
                "model",
                "reasoning_effort",
                "backend_build_commit",
                "execution_settings",
                "resume_sequence",
            )
            if key in metadata
        },
        "attempt_id": stage.get("attempt_id") or stage.get("admitted_attempt_id"),
    }


def _compiler_terminal_observation(item: dict[str, Any]) -> bool:
    observation = item.get("inference_observation")
    usage = item.get("token_usage")
    if (
        not isinstance(observation, dict)
        or not isinstance(usage, dict)
        or item.get("usage_status") != "known"
        or _identity(item) is None
        or observation.get("attempt_id") != _identity(item)
        or observation.get("receipt_state") != "terminal"
        or any(
            not isinstance(observation.get(key), str) or not observation[key]
            for key in ("claim_id", "wire_sha256", "provider", "model", "reasoning_effort")
        )
    ):
        return False
    observed = observation.get("usage")
    return (
        isinstance(observed, dict)
        and observed.get("invalid") is False
        and all(
            type(observed.get(key)) is int and observed[key] >= 0
            for key in ("input_tokens", "output_tokens")
        )
        and usage
        == {
            "input_tokens": observed.get("input_tokens"),
            "output_tokens": observed.get("output_tokens"),
            "cached_input_tokens": observed.get("cached_input_tokens"),
            "reasoning_tokens": observed.get("reasoning_output_tokens"),
        }
    )


def _compiler_row(item: dict[str, Any]) -> dict[str, Any]:
    status = item.get("status")
    usage_status = item.get("usage_status")
    admitted = isinstance(item.get("inference_observation"), dict)
    terminal = _compiler_terminal_observation(item)
    return {
        **item,
        "role": "reference_compiler",
        "cycle": 0,
        "status": (
            "interrupted"
            if status == "unknown"
            else "failed"
            if status in ("rejected", "not_dispatched")
            else status
        ),
        "attempt_status": (
            "not_dispatched"
            if status == "not_dispatched" or usage_status == "not_dispatched"
            else "settled"
            if status == "interrupted" and terminal
            else "unknown"
            if status in ("unknown", "running", "interrupted")
            else "provider_rejected"
            if status == "rejected"
            else None
        ),
        "failure_kind": ("provider_rejected" if status == "rejected" else item.get("failure_type")),
        "token_usage_status": (
            "reported" if usage_status == "known" and (not admitted or terminal) else "unavailable"
        ),
    }


def _curation_row(item: dict[str, Any]) -> dict[str, Any]:
    """Preserve accounting metadata without manufacturing a transport receipt."""
    identifier = item.get("request_id")
    status = item.get("attempt_status")
    conflict = (
        not isinstance(identifier, str)
        or not identifier
        or any(
            item.get(key) is not None and item[key] != identifier for key in ("id", "attempt_id")
        )
        or any(
            item.get(key) not in (None, "", "obligation_curation") for key in ("role", "purpose")
        )
    )
    aliases = sorted(
        {
            value
            for key in ("id", "attempt_id", "request_id")
            if isinstance(value := item.get(key), str) and value
        }
    )
    return {
        **item,
        "id": identifier,
        "role": "obligation_curation",
        "purpose": "obligation_curation",
        "status": (
            "running"
            if status in ("preparing", "dispatched_unknown")
            else "interrupted"
            if status == "unknown"
            else "completed"
            if status == "settled" and item.get("status") == "completed"
            else "failed"
        ),
        "failure_kind": "provider_rejected" if status == "rejected" else item.get("failure_type"),
        **({"observability_conflict": True, "observability_aliases": aliases} if conflict else {}),
    }


def attempts(
    record: dict[str, Any], *, include_auxiliary: bool = False
) -> tuple[list[dict[str, Any]], int]:
    """Reconcile persisted call identities; never invent a missing invocation.

    calls_used includes roles, Supervisor and curation, but excludes compiler.
    Explicit v2 callers include auxiliary rows exactly once; legacy callers
    retain their existing inventory until the companion evaluator migrates.
    Rejected calls count; proven not-dispatched reservations do not.
    """
    rows = unique_rows(record.get("steps"))
    for review in unique_rows(record.get("supervisor_reviews")):
        if (
            review.get("observability_conflict")
            or review.get("status") in ("running", "completed", "failed", "interrupted")
            or review.get("attempt_status") == "not_dispatched"
        ):
            rows.append({**review, "role": "supervisor"})
    if include_auxiliary:
        auxiliary = record.get("obligation_curation_attempts", [])
        if isinstance(auxiliary, list):
            rows.extend(_curation_row(item) for item in auxiliary if isinstance(item, dict))
    rows = unique_rows(rows)
    counted = sum(row.get("attempt_status") != "not_dispatched" for row in rows)
    saved = record.get("calls_used")
    gap = max(0, saved - counted) if type(saved) is int and saved >= 0 else 0

    compiler = record.get("reference_compilation")
    if isinstance(compiler, dict):
        history = unique_rows(compiler.get("attempts"))
        by_number: dict[int, dict[str, Any]] = {}
        unidentified = []
        for item in history:
            number = item.get("number")
            if type(number) is int:
                by_number[number] = (
                    _combine(by_number[number], item) if number in by_number else item
                )
            else:
                unidentified.append(item)
        rows.extend(_compiler_row(item) for item in by_number.values())
        rows.extend(_compiler_row(item) for item in unidentified)
        current = compiler.get("attempt_number")
        admitted_id = compiler.get("admitted_attempt_id")
        # Admitted compiler checkpoints predating attempt_number still identify
        # their physical attempt by ID. Do not invent an extra interrupted row.
        admitted_in_history = (
            isinstance(admitted_id, str)
            and bool(admitted_id)
            and any(item.get("attempt_id") == admitted_id for item in history)
        )
        if (
            compiler.get("status") in ("running", "interrupted")
            and not admitted_in_history
            and (type(current) is not int or current not in by_number)
        ):
            rows.append(
                _compiler_row(
                    {
                        **compiler_execution(compiler),
                        "number": current,
                        "status": compiler["status"],
                        "usage_status": "unknown",
                        "started_at": compiler.get("attempt_started_at"),
                    }
                )
            )
        elif not history and (
            isinstance(compiler.get("token_usage"), dict)
            or compiler.get("usage_status") == "unknown"
            or (compiler.get("status") == "completed" and compiler.get("started_at"))
        ):
            rows.append(
                _compiler_row(
                    {
                        **compiler,
                        **compiler_execution(compiler),
                        "usage_status": (
                            compiler.get("usage_status")
                            or ("known" if isinstance(compiler.get("token_usage"), dict) else None)
                        ),
                    }
                )
            )
    return unique_rows(rows), gap


def accepted_counts(
    steps: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    *,
    simulated: bool = False,
    select_simulated: bool = False,
) -> dict[str, int]:
    def selected(row: dict[str, Any]) -> bool:
        local = simulated or row.get("simulated") is True or row.get("mode") == "mock"
        return local == select_simulated

    conflicts = {
        alias for row in rows if row.get("observability_conflict") for alias in _aliases(row)
    }
    accepted = {
        role: sum(
            step.get("role") == role
            and step.get("status") == "completed"
            and selected(step)
            and not step.get("observability_conflict")
            and not (_aliases(step) & conflicts)
            and not _identity_conflict(step)
            and step.get("attempt_status") not in ("not_dispatched", "preparing", "reserved")
            for step in steps
        )
        for role in ("investigator", "skeptic")
    }
    return {
        "research_calls": sum(accepted.values()),
        "accepted_investigator_calls": accepted["investigator"],
        "accepted_skeptic_calls": accepted["skeptic"],
        "supervisor_reviews": sum(
            row.get("role") == "supervisor"
            and row.get("status") == "completed"
            and isinstance(row.get("assessment"), dict)
            and selected(row)
            and row.get("attempt_status") not in ("not_dispatched", "preparing", "reserved")
            and not row.get("observability_conflict")
            and not _identity_conflict(row)
            for row in rows
        ),
    }


def partial_provider_usage(raw: Any) -> dict[str, int | None] | None:
    """Capture independently valid provider counts; not a settlement authorization."""
    usage = raw.get("usage") if isinstance(raw, dict) else None
    if not isinstance(usage, dict):
        return None
    details = usage.get("input_tokens_details")
    return _partial_usage(
        {
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "cached_input_tokens": details.get("cached_tokens")
            if isinstance(details, dict)
            else None,
            "reasoning_tokens": observed_reasoning(raw),
        }
    )


def _partial_usage(usage: dict[str, Any]) -> dict[str, int | None] | None:
    inp, out = usage.get("input_tokens"), usage.get("output_tokens")
    inp = inp if type(inp) is int and inp >= 0 else None
    out = out if type(out) is int and out >= 0 else None
    cached, reasoning = usage.get("cached_input_tokens"), usage.get("reasoning_tokens")
    cached = cached if type(cached) is int and inp is not None and 0 <= cached <= inp else None
    reasoning = (
        reasoning if type(reasoning) is int and out is not None and 0 <= reasoning <= out else None
    )
    if inp is None and out is None:
        return None
    return {
        "input_tokens": inp,
        "output_tokens": out,
        "cached_input_tokens": cached,
        "reasoning_tokens": reasoning,
    }


def partial_reported_usage(
    row: dict[str, Any], *, simulated: bool = False
) -> dict[str, int | None] | None:
    """Independently known fields from a saved provider response, not a billing total."""
    if (
        simulated
        or row.get("simulated") is True
        or row.get("mode") == "mock"
        or row.get("attempt_status") in ("not_dispatched", "preparing", "reserved")
        or row.get("observability_conflict")
        or _identity_conflict(row)
    ):
        return None
    explicit = row.get("observed_token_usage")
    if isinstance(explicit, dict) and (
        audit_receipt_basis(row) is not None
        or row.get("provider_response_observed") is True
        or row.get("provider_response_status") in ("completed", "incomplete")
    ):
        return _partial_usage(explicit)
    status = row.get("token_usage_status")
    if status in ("estimated", "unknown"):
        return None
    if (
        status == "unavailable"
        and audit_receipt_basis(row) is None
        and (
            row.get("provider_response_observed") is not True
            and row.get("provider_response_status") not in ("completed", "incomplete")
        )
    ):
        return None
    if not (
        row.get("status") in ("completed", "incomplete")
        or row.get("attempt_status") == "settled"
        or status in ("reported", "partial_reported")
        or audit_receipt_basis(row) is not None
        or row.get("provider_response_observed") is True
        or row.get("provider_response_status") in ("completed", "incomplete")
    ):
        return None
    usage = row.get("token_usage")
    if not isinstance(usage, dict):
        return None
    if (
        row.get("attempt_status") == "usage_estimated"
        and status != "reported"
        and audit_receipt_basis(row) is None
        and row.get("provider_response_observed") is not True
    ):
        return None
    values = dict(usage)
    if row.get("role") == "supervisor":
        if values.get("cached_input_tokens") is None:
            values["cached_input_tokens"] = row.get("observed_cached_input_tokens")
        if values.get("reasoning_tokens") is None:
            values["reasoning_tokens"] = row.get("observed_reasoning_tokens")
    return _partial_usage(values)


def reported_usage(row: dict[str, Any], *, simulated: bool = False) -> dict[str, int | None] | None:
    if (
        simulated
        or row.get("simulated") is True
        or row.get("mode") == "mock"
        or row.get("attempt_status") in ("not_dispatched", "preparing", "reserved")
        or row.get("observability_conflict")
        or _identity_conflict(row)
    ):
        return None
    # Production's usage_estimated describes the cost estimate, not the
    # token source, when explicit reported token metadata is also present.
    if (
        row.get("attempt_status") == "usage_estimated"
        and row.get("token_usage_status") != "reported"
    ):
        return None
    if not (
        row.get("status") in ("completed", "incomplete")
        or row.get("attempt_status") == "settled"
        or row.get("token_usage_status") == "reported"
    ):
        return None
    if row.get("token_usage_status") in ("unavailable", "estimated", "unknown"):
        return None
    usage = row.get("token_usage")
    if not isinstance(usage, dict):
        return None
    inp, out, cached = (
        usage.get("input_tokens"),
        usage.get("output_tokens"),
        usage.get("cached_input_tokens"),
    )
    if type(inp) is not int or type(out) is not int or inp < 0 or out < 0:
        return None
    if cached is None and row.get("role") == "supervisor":
        cached = row.get("observed_cached_input_tokens")
    if type(cached) is not int or not 0 <= cached <= inp:
        cached = None
    return {
        "input_tokens": cast(int, inp),
        "output_tokens": cast(int, out),
        "cached_input_tokens": cast(int | None, cached),
    }


def audit_receipt_basis(
    row: dict[str, Any],
) -> Literal["verified_body", "historical_declaration"] | None:
    audit = row.get("provider_input_audit")
    if not isinstance(audit, dict) or audit.get("kind") != "exact_provider_request_body":
        return None
    if audit.get("status") not in (
        "provider_response_received",
        "provider_response_incomplete",
        "provider_response_invalid",
    ):
        return None
    digest = audit.get("request_body_sha256")
    if digest is not None and (
        not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None
    ):
        return None
    modern = any(
        key in audit
        for key in (
            "version",
            "encoding",
            "request_body_bytes",
            "request_body_compressed",
            "compressed_envelope_present",
        )
    )
    if not modern:
        return "historical_declaration"
    if (
        type(audit.get("version")) is int
        and audit["version"] == 1
        and audit.get("encoding") == "zlib+base64-json"
        and type(audit.get("request_body_bytes")) is int
        and 0 < audit["request_body_bytes"] <= 1_000_000
        and isinstance(digest, str)
        and row.get("_observed_audit_integrity") is True
    ):
        return "verified_body"
    return None


def receipt_state(
    row: dict[str, Any], *, simulated: bool = False
) -> Literal["confirmed", "uncertain", "not_dispatched", "simulated"]:
    """Remote receipt requires transport/usage evidence, never lifecycle status alone."""
    attempt_status = row.get("attempt_status")
    if attempt_status == "not_dispatched":
        return "not_dispatched"
    if simulated or row.get("simulated") is True or row.get("mode") == "mock":
        return "simulated"
    if row.get("observability_conflict") or _identity_conflict(row):
        return "uncertain"
    role = row.get("role")
    compiler = role == "reference_compiler"
    identified = _identity(row) is not None or (
        compiler and type(row.get("number")) is int and row["number"] > 0
    )
    if (
        not identified
        or role not in ("investigator", "skeptic", "supervisor", "reference_compiler")
        or attempt_status in ("preparing", "reserved")
        or row.get("status") not in ("completed", "incomplete", "failed", "interrupted", "running")
    ):
        return "uncertain"
    if audit_receipt_basis(row) is not None:
        return "confirmed"
    if row.get("token_usage_status") == "reported" and reported_usage(row) is not None:
        return "confirmed"
    if role == "supervisor" and row.get("provider_response_observed") is True:
        return "confirmed"
    status = row.get("provider_http_status")
    diagnostic_status = row.get("diagnostic_provider_http_status")
    if (
        type(status) is int
        and 100 <= status <= 599
        and (compiler or row.get("provider_response_channel") in ("http", "stream"))
    ) or (compiler and type(diagnostic_status) is int and 100 <= diagnostic_status <= 599):
        return "confirmed"
    return "uncertain"


def dispatch_uncertain(row: dict[str, Any]) -> bool:
    return receipt_state(row) == "uncertain"


def cache_metadata_status(row: dict[str, Any]) -> str:
    if row.get("observed_cache_metadata_status") in ("reported", "missing", "malformed"):
        return row["observed_cache_metadata_status"]
    usage = row.get("token_usage")
    if not isinstance(usage, dict) or usage.get("cached_input_tokens") is None:
        return "missing"
    cached = usage["cached_input_tokens"]
    inp = usage.get("input_tokens")
    return (
        "reported"
        if type(cached) is int and type(inp) is int and 0 <= cached <= inp
        else "malformed"
    )


def observed_reasoning(raw: Any) -> int | None:
    """Responses API reasoning tokens are a subset of reported output."""
    usage = raw.get("usage") if isinstance(raw, dict) else None
    if not isinstance(usage, dict):
        return None
    details = usage.get("output_tokens_details")
    value = details.get("reasoning_tokens") if isinstance(details, dict) else None
    output = usage.get("output_tokens")
    if type(value) is int and type(output) is int and 0 <= value <= output:
        return value
    return None


def observed_cache(raw: Any) -> dict[str, Any]:
    """Optional Supervisor cache provenance, independent of settlement input."""
    usage = raw.get("usage") if isinstance(raw, dict) else None
    if not isinstance(usage, dict):
        return {"observed_cache_metadata_status": "missing"}
    details = usage.get("input_tokens_details")
    if details is None:
        return {"observed_cache_metadata_status": "missing"}
    if not isinstance(details, dict):
        return {"observed_cache_metadata_status": "malformed"}
    cached = details.get("cached_tokens")
    inp = usage.get("input_tokens")
    if cached is None:
        return {"observed_cache_metadata_status": "missing"}
    if type(cached) is int and type(inp) is int and 0 <= cached <= inp:
        return {
            "observed_cache_metadata_status": "reported",
            "observed_cached_input_tokens": cached,
        }
    return {"observed_cache_metadata_status": "malformed"}


def budget_observation(record: dict[str, Any]) -> dict[str, Any]:
    ledger = record.get("hard_budget_ledger")
    entries = ledger.get("calls") if isinstance(ledger, dict) else None
    if not isinstance(entries, list):
        return {"ledger_inventory_complete": False} if ledger is not None else {}
    counts: dict[str, int] = {}
    cost: dict[str, float | None] = {}
    seen: set[str] = set()
    complete = True
    for item in entries:
        if not isinstance(item, dict):
            return {"ledger_inventory_complete": False}
        identifier, status = item.get("call_id"), item.get("status")
        if (
            not isinstance(identifier, str)
            or not identifier
            or identifier in seen
            or status
            not in (
                "settled",
                "reserved",
                "unknown",
                "rejected",
                "unknown_supervisor_abandoned",
                "unknown_compiler_abandoned",
                "unknown_curation_abandoned",
            )
        ):
            return {"ledger_inventory_complete": False}
        seen.add(identifier)
        counts[status] = counts.get(status, 0) + 1
        amount = _number(item.get("cost_bound_usd"))
        if amount is None:
            complete = False
        previous = cost.get(status, 0.0)
        cost[status] = previous + amount if previous is not None and amount is not None else None
    return {
        "ledger_inventory_complete": complete,
        "ledger_call_counts": counts,
        "ledger_cost_bound_usd_by_status": cost,
    }


def _ledger_attempt_consistent(row: dict[str, Any], item: dict[str, Any], purpose: str) -> bool:
    """Check lifecycle and saved settlement without inferring a transport receipt."""
    attempt_status = row.get("attempt_status")
    status = item.get("status")
    abandoned = {
        "unknown_supervisor_abandoned": "supervisor",
        "unknown_compiler_abandoned": "reference_compiler",
        "unknown_curation_abandoned": "obligation_curation",
    }
    if not isinstance(status, str) or (status in abandoned and abandoned[status] != purpose):
        return False
    expected: tuple[str, ...] | None = None
    if attempt_status in ("settled", "usage_estimated"):
        expected = ("settled",)
    elif attempt_status in ("rejected", "provider_rejected"):
        expected = ("rejected",)
    elif attempt_status == "unknown":
        expected = ("unknown", *(key for key, owner in abandoned.items() if owner == purpose))
    elif attempt_status in ("preparing", "reserved", "dispatched_unknown"):
        expected = ("reserved",)
    elif attempt_status == "not_dispatched":
        return False
    if expected is not None and status not in expected:
        return False
    if status == "settled":
        if purpose == "reference_compiler" and row.get("status") == "interrupted":
            if not _compiler_terminal_observation(row):
                return False
            observation = row["inference_observation"]
            if any(
                item.get(key) is not None and item[key] != observation.get(key)
                for key in ("claim_id", "wire_sha256")
            ):
                return False
        usage = row.get("token_usage")
        return isinstance(usage, dict) and all(
            type(usage.get(key)) is int and usage[key] == item.get(key)
            for key in ("input_tokens", "output_tokens")
        )
    return True


def purpose_observation(
    record: dict[str, Any], rows: list[dict[str, Any]], *, simulated: bool = False
) -> dict[str, Any]:
    """Reconcile saved attempts and hard-ledger settlement, separately from receipts.

    Missing or contradictory identities remain unattributed. A rejected call
    has zero liability, not a token receipt. Held values are bounds, not spend.
    """
    groups: dict[str, dict[str, Any]] = {}

    def group(purpose: str) -> dict[str, Any]:
        return groups.setdefault(
            purpose,
            {
                "attempt_status_counts": {},
                "receipt_counts": {},
                "ledger_status_counts": {},
                "known_settled_input_tokens": 0,
                "known_settled_output_tokens": 0,
                "known_settled_cost_bound_usd": 0.0,
                "known_held_input_tokens": 0,
                "known_held_output_tokens": 0,
                "known_held_cost_bound_usd": 0.0,
                "missing_accounting_rows": 0,
            },
        )

    def increment(counts: dict[str, int], key: str) -> None:
        counts[key] = counts.get(key, 0) + 1

    def purpose_for_role(row: dict[str, Any]) -> str:
        if row.get("observability_conflict") or _identity(row) is None:
            return "unattributed"
        role = row.get("role")
        if role in ("investigator", "skeptic"):
            return "research"
        if role in ("supervisor", "reference_compiler", "obligation_curation"):
            return str(role)
        return "unattributed"

    by_id: dict[str, dict[str, Any]] = {}
    missing_attempts = 0
    for row in rows:
        purpose = purpose_for_role(row)
        bucket = group(purpose)
        status = row.get("attempt_status") or row.get("status")
        increment(bucket["attempt_status_counts"], str(status or "unknown"))
        increment(bucket["receipt_counts"], receipt_state(row, simulated=simulated))
        if row.get("attempt_status") == "not_dispatched":
            continue
        identifier = _identity(row)
        if identifier is None or row.get("observability_conflict"):
            missing_attempts += 1
        else:
            by_id[identifier] = row

    ledger = record.get("hard_budget_ledger")
    calls = ledger.get("calls") if isinstance(ledger, dict) else None
    if not isinstance(calls, list):
        return {"by_purpose": groups, "ledger_reconciled": False}
    seen: set[str] = set()
    unmatched = 0
    for item in calls:
        if not isinstance(item, dict):
            unmatched += 1
            continue
        identifier = item.get("call_id")
        if not isinstance(identifier, str) or not identifier or identifier in seen:
            unmatched += 1
            continue
        seen.add(identifier)
        attempt = by_id.get(identifier)
        purpose = item.get("purpose")
        if purpose == "compiler":
            purpose = "reference_compiler"
        if purpose is None and attempt is not None and purpose_for_role(attempt) == "research":
            purpose = "research"
        if purpose not in ("research", "supervisor", "reference_compiler", "obligation_curation"):
            purpose = "unattributed"
        if (
            attempt is None
            or purpose == "unattributed"
            or purpose_for_role(attempt) != purpose
            or not _ledger_attempt_consistent(attempt, item, str(purpose))
        ):
            unmatched += 1
            purpose = "unattributed"
        bucket = group(str(purpose))
        status = item.get("status")
        increment(bucket["ledger_status_counts"], str(status or "unknown"))
        if status == "settled":
            prefix = "known_settled"
            inp, out = item.get("input_tokens"), item.get("output_tokens")
        elif status == "rejected":
            if (
                item.get("input_tokens") != 0
                or item.get("output_tokens") != 0
                or item.get("cost_bound_usd") != 0
            ):
                bucket["missing_accounting_rows"] += 1
            continue
        elif status in (
            "reserved",
            "unknown",
            "unknown_supervisor_abandoned",
            "unknown_compiler_abandoned",
            "unknown_curation_abandoned",
        ):
            prefix = "known_held"
            inp, out = item.get("input_token_bound"), item.get("output_token_reservation")
        else:
            bucket["missing_accounting_rows"] += 1
            continue
        cost = _number(item.get("cost_bound_usd"))
        if type(inp) is not int or inp < 0 or type(out) is not int or out < 0 or cost is None:
            bucket["missing_accounting_rows"] += 1
            continue
        bucket[prefix + "_input_tokens"] += inp
        bucket[prefix + "_output_tokens"] += out
        bucket[prefix + "_cost_bound_usd"] += cost
    unmatched += len(set(by_id) - seen)
    return {
        "by_purpose": groups,
        "unmatched_ledger_or_attempt_rows": unmatched + missing_attempts,
        "ledger_reconciled": not (
            not inventory_complete(record, rows, 0, include_auxiliary=True)
            or unmatched
            or missing_attempts
            or any(bucket["missing_accounting_rows"] for bucket in groups.values())
        ),
        "qualification": "Saved ledger settlement and liability bounds, not invoice or raw receipt.",
    }


def attempt_seconds(row: dict[str, Any]) -> float | None:
    if row.get("observability_conflict"):
        return None
    observed = _number(row.get("provider_attempt_duration_seconds"))
    if observed is not None:
        return observed
    # Historical step intervals include non-provider work; do not present them
    # as observed provider durations.
    return None


def aggregate_attempt_seconds(rows: list[dict[str, Any]], gap: int) -> float | None:
    values = [attempt_seconds(row) for row in rows]
    if gap or any(value is None for value in values):
        return None
    return sum(cast(float, value) for value in values)


def limit_categories(rows: list[dict[str, Any]]) -> dict[str, int]:
    result: dict[str, int] = {}
    for row in rows:
        code = row.get("diagnostic_provider_error_code") or row.get("provider_error_code")
        status = row.get("diagnostic_provider_http_status") or row.get("provider_http_status")
        kind = row.get("failure_kind")
        if code == "subscription_sharing_usage_limit_exceeded":
            category = "subscription_usage_exhausted"
        elif code in (
            "project_spend_limit_exceeded",
            "insufficient_quota",
            "billing_hard_limit_reached",
            "billing_not_active",
        ):
            category = "quota_or_billing_exhausted"
        elif code in ("rate_limit_exceeded", "rate_limit_error"):
            category = "rate_limited"
        elif status == 429:
            category = "http_429_unspecified"
        elif kind == "provider_rate_limited":
            category = "rate_limit_unspecified"
        elif kind == "provider_limited":
            category = "provider_limit_unspecified"
        else:
            continue
        result[category] = result.get(category, 0) + 1
    return result


def execution_settings(record: dict[str, Any]) -> dict[str, Any]:
    """Capture only effective, non-sensitive execution controls, no prompts."""
    settings = record.get("session_settings")
    source = settings if isinstance(settings, dict) else {}
    result = {
        key: source[key]
        for key in (
            "brainstorm_mode",
            "supervisor_mode",
            "supervisor_steering_policy_version",
            "unlimited_turns",
            "turn_limit",
        )
        if key in source and type(source[key]) in (bool, int, str)
    }
    for key in (
        "mode",
        "output_token_limit",
        "duration_limit_minutes",
        "call_limit",
        "scheduler_version",
    ):
        if key in record and (record[key] is None or type(record[key]) in (bool, int, str)):
            result[key] = record[key]
    return result


def tool_observations(steps: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Latest recorded capability observations, never a new runtime probe."""
    result: dict[str, dict[str, Any]] = {}
    timestamps: dict[str, datetime] = {}
    for step in steps:
        tools = step.get("execution_tools")
        if not isinstance(tools, list):
            continue
        for tool in tools:
            if not isinstance(tool, dict):
                continue
            runtime = tool.get("runtime")
            observed = _timestamp(tool.get("observed_at"))
            if runtime not in ("python", "sagemath") or observed is None:
                continue
            if runtime in timestamps and observed < timestamps[runtime]:
                continue
            timestamps[runtime] = observed
            image = tool.get("image_id")
            available = tool.get("available")
            result[runtime] = {
                "observed_at": tool["observed_at"],
                "available": available if type(available) is bool else None,
                "image_id": image if isinstance(image, str) else None,
                "step_id": step.get("id"),
            }
    return result


def resume_sequence(record: dict[str, Any]) -> int | None:
    """Identify an actual saved resume event; missing history is unknown."""
    events = record.get("events")
    if not isinstance(events, list) or not events:
        return None
    queued = False
    latest = 0
    for sequence, event in enumerate(events, start=1):
        if (
            not isinstance(event, dict)
            or type(event.get("sequence")) is not int
            or event["sequence"] != sequence
        ):
            return None
        kind = event.get("kind")
        if kind in ("queued", "simulation.queued"):
            if queued:
                return None
            queued = True
        elif not queued:
            # start_session records reference diagnostics before its initial
            # queued event. Other pre-queue history is not established.
            if kind not in ("references.retrieval.limited", "references.compilation.queued"):
                return None
        elif kind == "resumed":
            latest = sequence
    return latest if queued else None


def retry_origins(rows: list[dict[str, Any]], legacy_strategy: Any) -> dict[str, int]:
    """Classify only distinct later attempts with explicit causal evidence."""
    result = {"automatic": 0, "operator": 0, "unknown": 0}
    prior: dict[tuple[str, int, str], dict[str, Any]] = {}
    for row in rows:
        role = row.get("role")
        cycle = row.get("cycle")
        strategy = row.get("strategy_id")
        if not isinstance(strategy, str):
            strategy = str(legacy_strategy)
        if not isinstance(role, str) or type(cycle) is not int:
            continue
        key = (strategy, cycle, role)
        previous = prior.get(key)
        if previous is not None:
            before = previous.get("resume_sequence")
            after = row.get("resume_sequence")
            if type(before) is int and type(after) is int and after > before:
                result["operator"] += 1
            elif (
                isinstance(row.get("automatic_retry_of"), str)
                and row["automatic_retry_of"] == _identity(previous)
            ) or (
                role == "reference_compiler"
                and previous.get("retry_decision") == "retry"
                and type(before) is int
                and before == after
            ):
                result["automatic"] += 1
            else:
                result["unknown"] += 1
        prior[key] = row
    return result
