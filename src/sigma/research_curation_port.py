"""Explicit session-owned I/O capabilities for optional curation.

The port is constructed by the session orchestrator. It neither owns a ledger
nor imports session orchestration. Funding preview receives detached values.
"""

from __future__ import annotations

import json
import math
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, fields
from typing import Any

from sigma.research_budget import INPUT_TOKEN_OVERHEAD_PER_CALL, BudgetExceeded

Record = dict[str, Any]
Usage = dict[str, int | None]
BOUNDED_ARM_VERSION = "rq-bounded-arm-v1"


def bounded_arm_cap(record: Mapping[str, Any]) -> int | None:
    """Consume the validated, frozen session admission; never grant admission."""
    hard = record.get("hard_budget_ledger")
    if "matched_arm_admission" not in record:
        if isinstance(hard, dict) and hard.get("strict_output_cap") is True:
            raise BudgetExceeded("Strict curation budget has no bounded arm admission")
        return None
    marker = record["matched_arm_admission"]
    if (
        not isinstance(marker, dict)
        or marker.get("version") != BOUNDED_ARM_VERSION
        or record.get("mode") != "api_key"
        or record.get("funding_source") != "api_key"
        or record.get("cloud_sponsored")
        or not isinstance(hard, dict)
        or hard.get("strict_output_cap") is not True
        or type(hard.get("output_tokens_per_call")) is not int
        or hard["output_tokens_per_call"] < 1
        or hard.get("blocked_reason")
        or "strict_integrity_error" in hard
        or any(
            type(hard.get(key)) not in (int, float)
            or not math.isfinite(hard[key])
            or hard[key] < 0
            for key in ("input_price_per_million", "output_price_per_million")
        )
    ):
        raise BudgetExceeded("Bounded arm curation enforcement unavailable")
    return hard["output_tokens_per_call"]


def bounded_wire_cap(payload: Record, encoded: bytes, *, ceiling: int) -> int:
    """Require the actual direct request to enforce the reserved output cap."""
    cap = payload.get("max_output_tokens")
    if (
        type(cap) is not int
        or not 1 <= cap <= ceiling
        or payload.get("stream") is True
        or json.loads(encoded) != payload
    ):
        raise BudgetExceeded("Bounded arm request cap cannot be enforced")
    return cap


@dataclass(frozen=True, slots=True)
class WaveQuote:
    wire: bytes
    output_ceiling: int
    token_bound: int
    cost: float
    liability: float

    def __post_init__(self) -> None:
        if (
            type(self.wire) is not bytes
            or not self.wire
            or type(self.output_ceiling) is not int
            or self.output_ceiling < 1
            or type(self.token_bound) is not int
            or not (
                len(self.wire) + INPUT_TOKEN_OVERHEAD_PER_CALL + 1
                <= self.token_bound
                <= len(self.wire) + INPUT_TOKEN_OVERHEAD_PER_CALL + self.output_ceiling
            )
            or any(
                type(value) not in (int, float) or not math.isfinite(value) or value < 0
                for value in (self.cost, self.liability)
            )
        ):
            raise ValueError("Invalid curation wave liability")


@dataclass(frozen=True, slots=True)
class CurationPort:
    """Effectful operations, supplied explicitly by the owner of session state."""

    read: Callable[[str, str], Record]
    save: Callable[[str, Record], None]
    auth: Callable[[], Awaitable[Mapping[str, Any]]]
    gate: Callable[[str], AbstractAsyncContextManager[None]]
    context: Callable[[Record, Record, str, int], Record]
    request_payload: Callable[[Record, str, Record], Record]
    serialize: Callable[[Record], bytes]
    guard: Callable[[Record, str | None], None]
    funding_source: Callable[[Mapping[str, Any]], str]
    stop_requested: Callable[[Record, str], bool]
    timeout: Callable[[Record], float]
    model_prices: Callable[[str], dict[str, float] | None]
    output_ceiling: Callable[[str], int | None]
    now: Callable[[], str]
    usage: Callable[[Any], Usage | None]
    estimate_cost: Callable[[str, Usage], float | None]
    reserve_cost: Callable[[Record, Record, str, bool], float | None]
    refresh_accounting: Callable[[Record], None]

    def __post_init__(self) -> None:
        if any(not callable(getattr(self, field.name)) for field in fields(self)):
            raise TypeError("Curation port requires callable session capabilities")

    def quote_wave(self, record: Record, branch: Record, *, estimated: bool) -> WaveQuote:
        """Project an exact next-role request without lending state to funding policy."""
        role = "skeptic" if branch.get("pending_investigation") else "investigator"
        cycle = branch["cycle"] + int(role == "investigator")
        context = self.context(record, branch, role, cycle)
        payload = self.request_payload(record, role, context)
        wire = self.serialize(payload)
        ceiling = self.output_ceiling(record["model"])
        if ceiling is None:
            raise BudgetExceeded("Research wave cannot be priced")
        arm_cap = bounded_arm_cap(record)
        if arm_cap is not None:
            output = bounded_wire_cap(payload, wire, ceiling=min(ceiling, arm_cap))
            hard = record["hard_budget_ledger"]
            tokens = len(wire) + INPUT_TOKEN_OVERHEAD_PER_CALL
            cost = (
                tokens * hard["input_price_per_million"] + output * hard["output_price_per_million"]
            ) / 1_000_000
            return WaveQuote(wire, output, tokens + output, cost, cost)
        output = (
            min(ceiling, max(1, int(record.get("output_token_limit") or 4000)))
            if estimated
            else ceiling
        )
        cost = self.reserve_cost(record, context, role, estimated)
        liability = self.reserve_cost(record, context, role, False)
        if cost is None or liability is None:
            raise BudgetExceeded("Research wave cannot be priced")
        return WaveQuote(
            wire, ceiling, len(wire) + INPUT_TOKEN_OVERHEAD_PER_CALL + output, cost, liability
        )
