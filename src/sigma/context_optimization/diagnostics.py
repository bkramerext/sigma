"""Passive compact-JSON savings projection from verified, received role wires.

Byte counts are independently derived from the actual request and its canonical
JSON representation. No provider call or token estimate is inferred from bytes.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from sigma.context_optimization import OptimizationConfig, compact_json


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
        if (
            audit.get("request_body_sha256") != digest
            or audit.get("request_body_bytes") != len(actual_wire)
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

        canonical = json.dumps(json.loads(actual), ensure_ascii=False)
        compact_json.verify_equivalent(canonical, actual)
        baseline_body = dict(body)
        baseline_body["input"] = (
            canonical if isinstance(value, str) else [{**value[0], "content": canonical}]
        )
        baseline_wire = _wire(baseline_body)
        baseline_size = len(canonical.encode("utf-8"))
        final_size = len(actual.encode("utf-8"))
        meta = audit.get("context_optimization")
        if config.compact_json:
            if (
                not isinstance(meta, dict)
                or meta.get("version") != 1
                or meta.get("config") != config.snapshot()
                or meta.get("scope") != "context_text"
                or meta.get("baseline_request_sha256")
                != hashlib.sha256(baseline_wire).hexdigest()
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

        return {
            "status": status,
            "baseline_context_bytes": baseline_size,
            "final_context_bytes": final_size,
            "saved_context_bytes": baseline_size - final_size,
            "baseline_request_bytes": len(baseline_wire),
            "final_request_bytes": len(actual_wire),
            "saved_request_bytes": len(baseline_wire) - len(actual_wire),
            "baseline_tokens": None,
            "final_tokens": None,
            "saved_tokens": None,
            "tokenizer_status": "unavailable",
        }
    except (KeyError, TypeError, ValueError, RecursionError, UnicodeError):
        return None


def summarize(
    config: OptimizationConfig, entries: list[dict[str, Any]], *, complete: bool
) -> dict[str, Any]:
    role_entries = [entry for entry in entries if entry["role"] in ("investigator", "skeptic")]
    measured = [
        entry["context_optimization"] for entry in role_entries
        if isinstance(entry.get("context_optimization"), dict)
    ]
    baseline = sum(item["baseline_context_bytes"] for item in measured)
    final = sum(item["final_context_bytes"] for item in measured)
    return {
        "version": 1,
        "config": config.snapshot(),
        "scope": "investigator_skeptic_confirmed_receipts",
        "identified_role_attempts": len(role_entries),
        "measured_attempts": len(measured),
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
        "saved_tokens": None,
        "tokenizer_status": "unavailable",
    }
