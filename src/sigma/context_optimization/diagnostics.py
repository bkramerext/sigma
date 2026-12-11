"""Passive savings projection from verified, received role wires.

Bytes are independently derived. Local proxy counts remain explicitly separate
from reported provider usage; no token estimate is inferred from bytes.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from sigma.context_optimization import OptimizationConfig, pipeline, wire_context
from sigma.context_optimization.tokenization import PROXY_IDENTITY


def _wire(body: dict[str, Any]) -> bytes:
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def verified_measurement(
    config: OptimizationConfig,
    audit: dict[str, Any],
) -> dict[str, Any] | None:
    """Called only after the enclosing receipt and audit hash are verified."""
    try:
        body = audit["request_body"]
        actual_wire = _wire(body)
        digest = hashlib.sha256(actual_wire).hexdigest()
        if audit.get("request_body_sha256") != digest or audit.get("request_body_bytes") != len(
            actual_wire
        ):
            return None
        value = body["input"]
        if isinstance(value, str):
            actual = value
        elif (
            isinstance(value, list)
            and len(value) == 1
            and isinstance(value[0], dict)
            and value[0].get("role") == "user"
            and isinstance(value[0].get("content"), str)
        ):
            actual = value[0]["content"]
        else:
            return None

        canonical = wire_context.canonical_text(actual)
        wire_context.verify_context(canonical, actual, config)
        if canonical == actual:
            # The canonical input and all other body fields are already exact.
            # Reuse the independently checked wire and digest on plain fallback.
            baseline_wire = actual_wire
            baseline_digest = digest
        else:
            baseline_body = dict(body)
            baseline_body["input"] = (
                canonical if isinstance(value, str) else [{**value[0], "content": canonical}]
            )
            baseline_wire = _wire(baseline_body)
            baseline_digest = hashlib.sha256(baseline_wire).hexdigest()
        baseline_size = len(canonical.encode("utf-8"))
        final_size = len(actual.encode("utf-8"))
        meta = audit.get("context_optimization")
        if final_size > baseline_size or len(actual_wire) > len(baseline_wire):
            return None
        if config.enabled:
            if (
                not isinstance(meta, dict)
                or meta.get("version") != 1
                or meta.get("config") != config.snapshot()
                or meta.get("scope") != "context_text"
                or meta.get("baseline_request_sha256") != baseline_digest
                or audit.get("reserved_request_sha256") != digest
                or meta.get("baseline_request_bytes") != len(baseline_wire)
                or meta.get("final_request_bytes") != len(actual_wire)
                or meta.get("baseline_bytes") != baseline_size
                or meta.get("final_bytes") != final_size
            ):
                return None
            status = meta.get("status")
            if status not in ("applied", "unchanged", "fallback"):
                return None
            if (status == "applied") != (actual != canonical):
                return None
        elif actual == canonical and meta is None:
            status = "disabled"
        else:
            return None

        if config.version == 3:
            return _v3_measurement(
                canonical,
                actual,
                meta,
                status,
                len(baseline_wire),
                len(actual_wire),
            )

        baseline_tokens = final_tokens = saved_tokens = None
        json_tokens = toon_tokens = None
        json_saved_bytes = toon_saved_bytes = None
        tokenizer_status = "unavailable"
        json_status = "disabled"
        toon_status = "disabled"
        if isinstance(meta, dict):
            raw_json_status = meta.get("json_status", status if config.compact_json else "disabled")
            if raw_json_status in ("applied", "unchanged", "fallback", "disabled"):
                json_status = raw_json_status
            raw_toon_status = meta.get("toon_status", "disabled")
            if raw_toon_status in (
                "disabled",
                "toon_applied",
                "toon_unavailable",
                "toon_version_mismatch",
                "toon_initialization_failed",
                "toon_fallback",
                "toon_roundtrip_failed",
                "toon_verification_failed",
                "toon_block_integrity_rejected",
                "toon_token_count_unavailable",
                "toon_no_eligible_savings",
                "toon_no_net_savings",
                "toon_ineligible",
                "toon_noncanonical_control",
                "toon_numeric_precision",
            ):
                toon_status = raw_toon_status
            intermediate = meta.get(
                "json_intermediate_bytes", final_size if not config.toon else None
            )
            if (
                type(intermediate) is int
                and final_size <= intermediate <= baseline_size
                and (config.compact_json or intermediate == baseline_size)
                and (config.toon or intermediate == final_size)
                and ((toon_status == "toon_applied") == wire_context.is_mixed(actual))
            ):
                json_saved_bytes = baseline_size - intermediate
                toon_saved_bytes = intermediate - final_size
            if meta.get("tokenizer") == PROXY_IDENTITY:
                counts = (
                    meta.get("baseline_tokens"),
                    meta.get("json_intermediate_tokens"),
                    meta.get("final_tokens"),
                )
                before, between, after = counts
                if (
                    type(before) is int
                    and before >= 0
                    and type(between) is int
                    and between >= 0
                    and type(after) is int
                    and after >= 0
                    and meta.get("saved_tokens") == before - after
                    and (config.compact_json or before == between)
                    and (config.toon or between == after)
                    and (actual != canonical or before == after)
                ):
                    baseline_tokens, final_tokens = before, after
                    saved_tokens = before - after
                    json_tokens, toon_tokens = before - between, between - after
                    tokenizer_status = "local_o200k_base_proxy"
        return {
            "status": status,
            "json_status": json_status,
            "toon_status": toon_status,
            "json_stage_saved_bytes": json_saved_bytes,
            "toon_stage_saved_bytes": toon_saved_bytes,
            "baseline_context_bytes": baseline_size,
            "final_context_bytes": final_size,
            "saved_context_bytes": baseline_size - final_size,
            "baseline_request_bytes": len(baseline_wire),
            "final_request_bytes": len(actual_wire),
            "saved_request_bytes": len(baseline_wire) - len(actual_wire),
            "baseline_tokens": baseline_tokens,
            "final_tokens": final_tokens,
            "saved_tokens": saved_tokens,
            "json_stage_saved_tokens": json_tokens,
            "toon_stage_saved_tokens": toon_tokens,
            "tokenizer_status": tokenizer_status,
        }
    except (KeyError, TypeError, ValueError, RecursionError, UnicodeError):
        return None


def _v3_measurement(
    original: str,
    actual: str,
    meta: Any,
    status: str,
    baseline_request_bytes: int,
    final_request_bytes: int,
) -> dict[str, Any]:
    stage_names = ("structural", "headroom", "json")
    baseline_size = len(original.encode("utf-8"))
    final_size = len(actual.encode("utf-8"))
    result: dict[str, Any] = {
        "status": status,
        "baseline_context_bytes": baseline_size,
        "final_context_bytes": final_size,
        "saved_context_bytes": baseline_size - final_size,
        "baseline_request_bytes": baseline_request_bytes,
        "final_request_bytes": final_request_bytes,
        "saved_request_bytes": baseline_request_bytes - final_request_bytes,
        "baseline_tokens": None,
        "final_tokens": None,
        "saved_tokens": None,
        "tokenizer_status": "unavailable",
        "stages": [],
        "stage_statuses": dict.fromkeys(stage_names, "disabled"),
        "stage_accounting_verified": False,
    }
    if not isinstance(meta, dict):
        return result
    wires = pipeline.stage_wires(original, actual)
    claimed = meta.get("stages")
    statuses = meta.get("stage_statuses")
    if (
        type(claimed) is not list
        or len(claimed) != len(wires)
        or type(statuses) is not dict
        or set(statuses) != set(stage_names)
        or any(
            value
            not in (
                "applied",
                "unchanged",
                "fallback",
                "not_attempted",
                "no_net_savings",
                "tokenizer_unavailable",
                "input_limit",
            )
            for value in statuses.values()
        )
        or {name for name, _ in wires}
        != {name for name, value in statuses.items() if value == "applied"}
    ):
        return result
    previous_bytes = baseline_size
    previous_tokens = meta.get("baseline_tokens")
    token_start = previous_tokens if type(previous_tokens) is int and previous_tokens >= 0 else None
    valid_tokens = token_start is not None
    stages = []
    for (name, wire), row in zip(wires, claimed, strict=True):
        after_bytes = len(wire.encode("utf-8"))
        if (
            type(row) is not dict
            or row.get("name") != name
            or row.get("before_bytes") != previous_bytes
            or row.get("after_bytes") != after_bytes
            or after_bytes > previous_bytes
        ):
            return result
        after_tokens = row.get("after_tokens")
        stage_saved_tokens: int | None = None
        if (
            not valid_tokens
            or type(previous_tokens) is not int
            or row.get("before_tokens") != previous_tokens
            or type(after_tokens) is not int
            or not 0 <= after_tokens < previous_tokens
        ):
            valid_tokens = False
        else:
            stage_saved_tokens = previous_tokens - after_tokens
        stages.append(
            {
                "name": name,
                "saved_bytes": previous_bytes - after_bytes,
                "saved_tokens": stage_saved_tokens,
            }
        )
        previous_bytes = after_bytes
        previous_tokens = after_tokens
    if previous_bytes != final_size:
        return result
    result.update(stages=stages, stage_statuses=dict(statuses), stage_accounting_verified=True)
    if (
        valid_tokens
        and token_start is not None
        and type(previous_tokens) is int
        and meta.get("tokenizer") == PROXY_IDENTITY
        and meta.get("final_tokens") == previous_tokens
        and meta.get("saved_tokens") == token_start - previous_tokens
    ):
        result.update(
            baseline_tokens=token_start,
            final_tokens=previous_tokens,
            saved_tokens=token_start - previous_tokens,
            tokenizer_status="local_o200k_base_proxy",
        )
    else:
        for row in stages:
            row["saved_tokens"] = None
    return result


def _summarize_v3_stages(measured: list[dict[str, Any]]) -> dict[str, Any]:
    valid = [item for item in measured if item["stage_accounting_verified"]]
    token_rows = [item for item in valid if item["saved_tokens"] is not None]
    return {
        "stage_measured_attempts": len(valid),
        "stages": {
            name: {
                "applied_attempts": sum(
                    item["stage_statuses"].get(name) == "applied" for item in valid
                ),
                "saved_bytes": sum(
                    stage["saved_bytes"]
                    for item in valid
                    for stage in item["stages"]
                    if stage["name"] == name
                )
                if valid
                else None,
                "saved_tokens": sum(
                    stage["saved_tokens"]
                    for item in token_rows
                    for stage in item["stages"]
                    if stage["name"] == name
                )
                if token_rows
                else None,
            }
            for name in ("structural", "headroom", "json")
        },
    }


def summarize(
    config: OptimizationConfig, entries: list[dict[str, Any]], *, complete: bool
) -> dict[str, Any]:
    role_entries = [entry for entry in entries if entry["role"] in ("investigator", "skeptic")]
    measured = [
        entry["context_optimization"]
        for entry in role_entries
        if isinstance(entry.get("context_optimization"), dict)
    ]
    recorded = [
        entry["recorded_context_optimization"]
        for entry in role_entries
        if isinstance(entry.get("recorded_context_optimization"), dict)
        and not isinstance(entry.get("context_optimization"), dict)
    ]
    baseline = sum(item["baseline_context_bytes"] for item in measured)
    final = sum(item["final_context_bytes"] for item in measured)
    token_rows = [item for item in measured if item["saved_tokens"] is not None]
    stage_rows = [item for item in measured if item.get("json_stage_saved_bytes") is not None]
    token_baseline = sum(item["baseline_tokens"] for item in token_rows)
    token_final = sum(item["final_tokens"] for item in token_rows)
    return {
        "version": 1,
        "config": config.snapshot(),
        "scope": "investigator_skeptic_confirmed_receipts",
        "identified_role_attempts": len(role_entries),
        "measured_attempts": len(measured),
        "recorded_projection": {
            "basis": "recorded_native_projection_not_raw_wire_replay",
            "attempts": len(recorded),
            "baseline_context_bytes": (
                sum(item["baseline_context_bytes"] for item in recorded) if recorded else None
            ),
            "final_context_bytes": (
                sum(item["final_context_bytes"] for item in recorded) if recorded else None
            ),
            "saved_context_bytes": (
                sum(item["saved_context_bytes"] for item in recorded) if recorded else None
            ),
            "applied_attempts": sum(item["status"] == "applied" for item in recorded),
            "fallback_attempts": sum(item["status"] == "fallback" for item in recorded),
        },
        "unmeasured_attempts": len(role_entries) - len(measured),
        "coverage_complete": complete and len(measured) == len(role_entries),
        "baseline_context_bytes": baseline if measured else None,
        "final_context_bytes": final if measured else None,
        "saved_context_bytes": baseline - final if measured else None,
        "saved_context_percent": (baseline - final) * 100 / baseline if baseline else None,
        "saved_request_bytes": (
            sum(item["saved_request_bytes"] for item in measured) if measured else None
        ),
        "applied_attempts": sum(item["status"] == "applied" for item in measured),
        "fallback_attempts": sum(item["status"] == "fallback" for item in measured),
        **(
            _summarize_v3_stages(measured)
            if config.version == 3
            else {
                "stage_measured_attempts": len(stage_rows),
                "json_stage_saved_bytes": (
                    sum(item["json_stage_saved_bytes"] for item in stage_rows)
                    if stage_rows
                    else None
                ),
                "toon_stage_saved_bytes": (
                    sum(item["toon_stage_saved_bytes"] for item in stage_rows)
                    if stage_rows
                    else None
                ),
                "toon_applied_attempts": sum(
                    item["toon_status"] == "toon_applied" for item in measured
                ),
            }
        ),
        "token_measured_attempts": len(token_rows),
        "estimated_baseline_context_tokens": token_baseline if token_rows else None,
        "estimated_final_context_tokens": token_final if token_rows else None,
        "saved_tokens": token_baseline - token_final if token_rows else None,
        "saved_tokens_percent": (
            (token_baseline - token_final) * 100 / token_baseline if token_baseline else None
        ),
        **(
            {
                "json_stage_saved_tokens": (
                    sum(item["json_stage_saved_tokens"] for item in token_rows)
                    if token_rows
                    else None
                ),
                "toon_stage_saved_tokens": (
                    sum(item["toon_stage_saved_tokens"] for item in token_rows)
                    if token_rows
                    else None
                ),
            }
            if config.version != 3
            else {}
        ),
        "tokenizer_status": "local_o200k_base_proxy" if token_rows else "unavailable",
    }
