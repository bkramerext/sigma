"""Content-free diagnostics for the admitted research role lifecycle.

Observe stages and matched receipts; never infer dispatch, cost or settlement
from a missing observation. No provider exception text or response body is
logged or retained. A schema error exposes only schema-defined field names
and validated structural error codes.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import ValidationError

Phase = Literal[
    "preparation",
    "context_optimization",
    "provider_preparation",
    "credential_resolution",
    "admission",
    "provider_dispatch",
    "settlement",
    "provider_response",
    "receipt_validation",
    "checkpoint_validation",
    "json_decode",
    "domain_validation",
    "guidance_validation",
    "complete",
]


def _schema_fields(node: Any) -> set[str]:
    result: set[str] = set()
    if isinstance(node, dict):
        properties = node.get("properties")
        if isinstance(properties, dict):
            result.update(key for key in properties if isinstance(key, str))
        for child in node.values():
            result.update(_schema_fields(child))
    elif isinstance(node, list):
        for child in node:
            result.update(_schema_fields(child))
    return result


@dataclass
class RoleAttemptDiagnostics:
    phase: Phase = "preparation"
    validation_issues: tuple[str, ...] = ()
    adapter_failure: (
        Literal["deadline", "provider_rejected", "connection_failed", "response_not_accepted"]
        | None
    ) = None
    on_phase: Callable[[Phase], None] | None = field(default=None, repr=False)

    def mark(self, phase: Phase) -> None:
        self.phase = phase
        if self.on_phase is not None:
            try:
                self.on_phase(phase)
            except Exception:  # noqa: BLE001 - tracing cannot alter research
                return

    def domain_failure(self, exc: Exception, schema: Mapping[str, Any]) -> None:
        """Use Pydantic structural metadata, not the error's display message."""
        original = exc if isinstance(exc, ValidationError) else exc.__cause__
        if not isinstance(original, ValidationError):
            return
        fields = _schema_fields(dict(schema))
        issues = []
        for error in original.errors(include_input=False, include_context=False, include_url=False)[
            :4
        ]:
            loc = []
            for part in error.get("loc", ())[:8]:
                if type(part) is int and 0 <= part < 10000:
                    loc.append(str(part))
                elif (
                    isinstance(part, str)
                    and part in fields
                    and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", part)
                ):
                    loc.append(part)
                else:
                    loc.append("unknown_field")
            code = error.get("type")
            if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,60}", code):
                code = "invalid"
            issues.append(".".join(loc or ["response"]) + ":" + code)
        self.validation_issues = tuple(issues)

    def summary(self, http_status: int | None, receipt_state: str | None) -> str:
        phase = self.phase.replace("_", " ")
        details = [f"Research role not accepted during {phase}."]
        if type(http_status) is int and 100 <= http_status <= 599:
            details.append(f"HTTP {http_status}.")
        if receipt_state in ("terminal", "unknown", "not_dispatched"):
            details.append(f"Provider receipt: {receipt_state}.")
        else:
            details.append("Provider receipt not established.")
        if self.adapter_failure is not None:
            details.append(f"Provider adapter failure category: {self.adapter_failure}.")
        if self.validation_issues:
            details.append("Schema validation: " + "; ".join(self.validation_issues) + ".")
        return " ".join(details)
