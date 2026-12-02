"""Provider-free context optimization and candidate evaluation.

Metrics describe the context string, not provider billing or the entire
request envelope. The engine owns reservation and dispatch.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from time import perf_counter
from typing import Any

from sigma.context_optimization import compact_json


@dataclass(frozen=True)
class OptimizationConfig:
    compact_json: bool = False
    toon: bool = False
    version: int = 2
    compression: bool = False

    def __post_init__(self) -> None:
        if any(type(flag) is not bool for flag in (self.compact_json, self.toon, self.compression)):
            raise ValueError("Optimization flags must be booleans")
        if type(self.version) is not int or self.version not in (1, 2, 3):
            raise ValueError("Invalid optimization version")
        if self.version == 1 and self.toon:
            raise ValueError("Legacy optimization configuration cannot enable TOON")
        if self.version == 3 and (self.compact_json or self.toon):
            raise ValueError("Version 3 uses only the compression preference")
        if self.version != 3 and self.compression:
            raise ValueError("Legacy configuration cannot enable version 3 compression")

    @property
    def enabled(self) -> bool:
        return self.compression if self.version == 3 else self.compact_json or self.toon

    @classmethod
    def from_preferences(cls, value: Any) -> OptimizationConfig:
        if not isinstance(value, dict):
            raise ValueError("Invalid context optimization preferences")
        if set(value) == {"compression"} or not value:
            return cls(version=3, compression=value.get("compression", False))
        # Legacy experimental settings are accepted on read and migrated to the
        # single preference. Frozen sessions retain their original version.
        if set(value) - {"compact_json", "toon"}:
            raise ValueError("Invalid context optimization preferences")
        if any(type(flag) is not bool for flag in value.values()):
            raise ValueError("Invalid legacy optimization preferences")
        return cls(version=3, compression=any(value.values()))

    def preferences(self) -> dict[str, bool]:
        return {"compression": self.enabled}

    def snapshot(self) -> dict[str, Any]:
        if self.version == 1:
            return {"version": 1, "compact_json": self.compact_json}
        if self.version == 2:
            return {"version": 2, "compact_json": self.compact_json, "toon": self.toon}
        return {"version": 3, "compression": self.compression}

    @classmethod
    def from_snapshot(cls, value: Any) -> OptimizationConfig:
        if not isinstance(value, dict) or type(value.get("version")) is not int:
            raise ValueError("Invalid frozen context optimization configuration")
        if value["version"] == 1 and set(value) == {"version", "compact_json"}:
            return cls(compact_json=value["compact_json"], version=1)
        if value["version"] == 2 and set(value) == {"version", "compact_json", "toon"}:
            return cls(compact_json=value["compact_json"], toon=value["toon"])
        if value["version"] == 3 and set(value) == {"version", "compression"}:
            return cls(version=3, compression=value["compression"])
        raise ValueError("Invalid frozen context optimization configuration")


@dataclass(frozen=True)
class TokenCounter:
    identity: str
    count: Callable[[str], int]


@dataclass(frozen=True)
class Measurement:
    baseline_bytes: int
    final_bytes: int
    baseline_tokens: int | None
    final_tokens: int | None
    tokenizer: str | None
    elapsed_seconds: float
    status: str

    def as_metadata(self) -> dict[str, Any]:
        return {**asdict(self), "saved_tokens": self.saved_tokens}

    @property
    def saved_tokens(self) -> int | None:
        if self.baseline_tokens is None or self.final_tokens is None:
            return None
        return self.baseline_tokens - self.final_tokens


@dataclass(frozen=True)
class PreparedContext:
    text: str
    measurement: Measurement


def _measure_tokens(counter: TokenCounter | None, value: str) -> int | None:
    if counter is None:
        return None
    try:
        count = counter.count(value)
        return count if type(count) is int and count >= 0 else None
    except Exception:
        # Tokenizer failure is not an encoding failure. Unknown is not zero.
        return None


def prepare_context(
    original: str,
    config: OptimizationConfig,
    *,
    tokenizer: TokenCounter | None = None,
) -> PreparedContext:
    """Apply only selected encoders and measure a single comparable context."""
    text = original
    status = "disabled"
    elapsed = 0.0
    if config.compact_json:
        start = perf_counter()
        try:
            text = compact_json.encode(original)
            status = "applied" if text != original else "unchanged"
        except Exception:
            status = "fallback"
        elapsed = perf_counter() - start
    baseline = _measure_tokens(tokenizer, original)
    final = baseline if text == original else _measure_tokens(tokenizer, text)
    return PreparedContext(
        text,
        Measurement(
            baseline_bytes=len(original.encode("utf-8")),
            final_bytes=len(text.encode("utf-8")),
            baseline_tokens=baseline,
            final_tokens=final,
            tokenizer=tokenizer.identity if tokenizer is not None else None,
            elapsed_seconds=elapsed,
            status=status,
        ),
    )
