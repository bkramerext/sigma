"""Optional lossless role input preparation for registered provider attempts."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from sigma.context_optimization import OptimizationConfig, wire_context
from sigma.context_optimization.background import prepare_bounded
from sigma.projects import ProjectError


def frozen_config(record: dict[str, Any]) -> OptimizationConfig:
    if "context_optimization_config" not in record:
        return OptimizationConfig()
    try:
        return OptimizationConfig.from_snapshot(record["context_optimization_config"])
    except ValueError as exc:
        raise ProjectError("Invalid frozen context optimization configuration.") from exc


@dataclass(frozen=True)
class AdmittedInput:
    text: str
    config: OptimizationConfig
    status: str

    def proof(self, original: str) -> dict[str, Any]:
        """Independently verify the exact prepared input before the wire claim."""
        try:
            wire_context.verify_context(original, self.text, self.config)
        except ValueError as exc:
            raise ProjectError("Registered context representation changed.") from exc
        before = original.encode("utf-8")
        after = self.text.encode("utf-8")
        if (
            len(after) > len(before)
            or len(json.dumps(self.text, ensure_ascii=False).encode("utf-8"))
            > len(json.dumps(original, ensure_ascii=False).encode("utf-8"))
            or self.status not in ("applied", "unchanged", "fallback", "disabled")
            or (self.status == "applied") != (original != self.text)
            or (self.status == "disabled") != (not self.config.enabled)
        ):
            raise ProjectError("Registered context representation violates frozen policy.")
        return {
            "version": 1,
            "config": self.config.snapshot(),
            "status": self.status,
            "baseline_context_sha256": hashlib.sha256(before).hexdigest(),
            "actual_context_sha256": hashlib.sha256(after).hexdigest(),
            "baseline_context_bytes": len(before),
            "final_context_bytes": len(after),
        }


async def prepare(original: str, config: OptimizationConfig, model: str) -> AdmittedInput:
    if not config.enabled:
        return AdmittedInput(original, config, "disabled")
    fallback = AdmittedInput(original, config, "fallback")

    def work() -> AdmittedInput:
        try:
            text, metadata = wire_context.prepare_input(
                original, config, model=model, measure=True
            )
            status = (
                "applied"
                if text != original
                else "fallback"
                if metadata.get("status") == "fallback"
                else "unchanged"
            )
            result = AdmittedInput(text, config, status)
            result.proof(original)
            return result
        except (ValueError, ProjectError):
            return fallback

    # Optional CPU work is bounded globally; a timeout or saturated executor
    # leaves the canonical input intact. No provider request occurs here.
    result = await prepare_bounded(work)
    return result if result is not None else fallback
