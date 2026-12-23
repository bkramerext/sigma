"""TEMPORARY private research trace (#1605); never dispatches or retries.

Enabled by default ONLY in this temporary branch; SIGMA_RESEARCH_TRACE=0
disables it. Delete this module and instrumentation after the field incident.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re

from sigma import project_diagnostics

_LOG = logging.getLogger("sigma.lifecycle.research.trace")
_ROLES = frozenset({"investigator", "skeptic", "supervisor", "reference_compiler"})
_FAMILIES = frozenset({"vertex", "openai"})
_RECEIPTS = frozenset({"terminal", "unknown", "not_dispatched"})
_STATES = frozenset(
    {
        "queued",
        "running",
        "paused",
        "stopped",
        "ended",
        "completed",
        "failed",
        "interrupted",
        "cancelled",
        "accepted",
        "rejected",
        "unknown",
        "settled",
        "not_accepted",
        "invalid_guidance",
        "response_not_accepted",
        "provider_rate_limited",
        "provider_rejected",
        "settlement_unknown",
        "deadline",
        "pending",
        "no_send",
        "skipped",
        "stop",
        "resume",
        "pause",
        "connection_failed",
    }
)
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
_CODE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def enabled() -> bool:
    return os.environ.get("SIGMA_RESEARCH_TRACE", "1").lower() not in {
        "0",
        "false",
        "off",
        "no",
    }


def emit(
    path: str,
    session_id: str | None,
    code: str,
    *,
    attempt_id: str | None = None,
    role: str | None = None,
    cycle: int | None = None,
    phase: str | None = None,
    family: str | None = None,
    model: str | None = None,
    receipt_state: str | None = None,
    http_status: int | None = None,
    status: str | None = None,
    failure: str | None = None,
    error: BaseException | None = None,
) -> None:
    """Best-effort allowlisted event; never record prompts, secrets or error text.

    Only a caller's original matched receipt may supply HTTP/receipt evidence.
    Entering a phase does not establish a physical send or financial settlement.
    """
    if not enabled() or not isinstance(code, str) or not _CODE.fullmatch(code):
        return
    parts = ["trace=v1", f"event={code}"]
    if isinstance(role, str) and role in _ROLES:
        parts.append(f"role={role}")
    if type(cycle) is int and 0 <= cycle <= 100000:
        parts.append(f"cycle={cycle}")
    if isinstance(phase, str) and _CODE.fullmatch(phase):
        parts.append(f"phase={phase}")
    if isinstance(family, str) and family in _FAMILIES:
        parts.append(f"provider={family}")
    if isinstance(model, str) and model:
        parts.append("model_fp=" + hashlib.sha256(model.encode("utf-8")).hexdigest()[:12])
    if isinstance(receipt_state, str) and receipt_state in _RECEIPTS:
        parts.append(f"receipt={receipt_state}")
    if isinstance(status, str) and status in _STATES:
        parts.append(f"status={status}")
    if isinstance(failure, str) and failure in _STATES:
        parts.append(f"failure={failure}")
    if error is not None and _NAME.fullmatch(type(error).__name__):
        parts.append(f"exception_class={type(error).__name__}")
    http = http_status if type(http_status) is int and 100 <= http_status <= 599 else None
    try:
        project_diagnostics.append(
            path,
            stage="research_trace",
            code=code,
            message="; ".join(parts),
            session_id=session_id,
            correlation_id=attempt_id,
            http_status=http,
        )
    except Exception as exc:  # noqa: BLE001 - trace must never change research
        _LOG.warning(
            "research.trace_write_failed event=%s error_class=%s",
            code,
            type(exc).__name__,
        )
