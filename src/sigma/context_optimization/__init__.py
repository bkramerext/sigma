"""Provider-free context optimization and candidate evaluation.

Metrics describe the context string, not provider billing or the entire
request envelope. The engine owns reservation and dispatch.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any
from time import perf_counter

from sigma.context_optimization import compact_json


@dataclass(frozen=True)
class OptimizationConfig:
    compact_json: bool = False

    def __post_init__(self) -> None:
        if type(self.compact_json) is not bool:
            raise ValueError("compact_json must be a boolean")

    @classmethod
    def from_preferences(cls, value: Any) -> OptimizationConfig:
        if not isinstance(value, dict) or set(value) - {"compact_json"}:
            raise ValueError("Invalid context optimization preferences")
        return cls(compact_json=value.get("compact_json", False))

    def preferences(self) -> dict[str, bool]:
        return {"compact_json": self.compact_json}

    def snapshot(self) -> dict[str, Any]:
        return {"version": 1, **self.preferences()}

    @classmethod
    def from_snapshot(cls, value: Any) -> OptimizationConfig:
        if (
            not isinstance(value, dict)
            or set(value) != {"version", "compact_json"}
            or type(value["version"]) is not int
            or value["version"] != 1
        ):
            raise ValueError("Invalid frozen context optimization configuration")
        return cls(compact_json=value["compact_json"])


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
