"""Write-ahead resource accounting for optional obligation curation.

Use existing hard and cloud ledgers, never an independent wallet. Headroom
preview is advisory; atomic reservations remain the final admission authority.
All mutation helpers run under the session state lock.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from sigma import cloud_research
from sigma.research_budget import (
    INPUT_TOKEN_OVERHEAD_PER_CALL,
    BudgetExceeded,
    abandon_unknown_curation,
    cancel_before_dispatch,
    mark_unknown,
    reserve_before_dispatch,
    settle_after_response,
    settle_rejected,
)
from sigma.research_curation_port import Usage, WaveQuote
from sigma.research_curation_transport import Liability


@dataclass(frozen=True, slots=True)
class FundingHeadroom:
    """Detached preview inputs, not a second ledger or reservation authority."""

    hard_budget_snapshot: bytes | None
    active_count: int
    calls_used: int
    call_limit: int
    total_token_limit: int | None
    tokens_used: int | None
    tokens_reserved: int | None
    maximum_estimated_cost_usd: float | None
    cost_status: str | None
    estimated_cost_usd: float | None
    estimated_cost_reserved_usd: float | None

    def __post_init__(self) -> None:
        if any(
            type(value) is not int or value < 0
            for value in (self.active_count, self.calls_used, self.call_limit)
        ) or (
            self.hard_budget_snapshot is not None and type(self.hard_budget_snapshot) is not bytes
        ):
            raise ValueError("Invalid curation headroom snapshot")

    @classmethod
    def capture(cls, record: Mapping[str, Any], *, active_count: int) -> FundingHeadroom:
        hard = record.get("hard_budget_ledger")
        return cls(
            json.dumps(hard).encode("utf-8") if isinstance(hard, dict) else None,
            active_count,
            record["calls_used"],
            record["call_limit"],
            record.get("total_token_limit"),
            record.get("tokens_used"),
            record.get("tokens_reserved"),
            record.get("maximum_estimated_cost_usd"),
            record.get("cost_status"),
            record.get("estimated_cost_usd"),
            record.get("estimated_cost_reserved_usd"),
        )


def check_headroom(
    headroom: FundingHeadroom,
    *,
    encoded: bytes,
    call_id: str,
    quote: Liability,
    hosted: bool,
    wave_quote: Callable[[int, bool], WaveQuote],
) -> None:
    """Reserve preview room without mutating the authoritative session."""
    preview = (
        json.loads(headroom.hard_budget_snapshot)
        if headroom.hard_budget_snapshot is not None
        else None
    )
    if preview is not None:
        reserve_before_dispatch(
            preview,
            call_id=call_id,
            request_body=encoded,
            output_token_reservation=quote.output_bound,
            allow_concurrent=True,
        )
    if headroom.calls_used + 1 + 2 * headroom.active_count > headroom.call_limit:
        raise BudgetExceeded("Auxiliary call would consume next research pair capacity")
    next_cost = 0.0
    next_liability = 0.0
    next_tokens = 0
    for index in range(headroom.active_count):
        wave = wave_quote(index, preview is None)
        if not isinstance(wave, WaveQuote):
            raise TypeError("Expected a typed research wave quote")
        if preview is not None and wave.token_bound != (
            len(wave.wire) + INPUT_TOKEN_OVERHEAD_PER_CALL + wave.output_ceiling
        ):
            raise ValueError("Hard-budget preview requires full output liability")
        next_tokens += wave.token_bound
        if preview is not None:
            reserve_before_dispatch(
                preview,
                call_id=f"curation-preview-{index}",
                request_body=wave.wire,
                output_token_reservation=wave.output_ceiling,
                allow_concurrent=True,
            )
        next_cost += wave.cost
        next_liability += wave.liability
    token_limit = headroom.total_token_limit
    # The local hard ledger separately enforces cumulative input and cost.
    # The hosted aggregate guard includes both input and output.
    if hosted and (
        type(token_limit) is not int
        or int(headroom.tokens_used or 0)
        + int(headroom.tokens_reserved or 0)
        + quote.token_hold
        + next_tokens
        > token_limit
    ):
        raise BudgetExceeded("Auxiliary and next research wave exceed token capacity")
    cost_limit = headroom.maximum_estimated_cost_usd
    if cost_limit is not None and (
        headroom.cost_status != "available"
        or not isinstance(headroom.estimated_cost_usd, (int, float))
        or float(headroom.estimated_cost_usd)
        + float(headroom.estimated_cost_reserved_usd or 0)
        + quote.cost_hold
        + next_cost
        > float(cost_limit)
    ):
        raise BudgetExceeded("Auxiliary and next research wave exceed cost capacity")
    if hosted:
        snapshot = cloud_research.snapshot()
        remaining = snapshot.get("remaining_usd")
        if remaining is not None and float(remaining) + 1e-9 < quote.cost_hold + next_cost:
            raise BudgetExceeded("Insufficient hosted user allowance for next research wave")
        if (
            not snapshot.get("global_cap_exempt")
            and float(snapshot["global_remaining_usd"]) + 1e-9 < quote.cost_hold + next_liability
        ):
            raise BudgetExceeded("Insufficient global liability capacity for next research wave")
        if not cloud_research._admin_has_unlimited_spend():
            ceiling = int(os.environ.get("SIGMA_CLOUD_USER_TOKEN_BUDGET", "2000000"))
            if (
                int(snapshot["user_reserved_or_observed_tokens"]) + quote.token_hold + next_tokens
                > ceiling
            ):
                raise BudgetExceeded("Insufficient hosted token allowance for next research wave")


def reserve_local(
    record: dict[str, Any],
    attempt: dict[str, Any],
    encoded: bytes,
    quote: Liability,
) -> None:
    """Install the local reservation before any cloud reservation or provider I/O."""
    hard = record.get("hard_budget_ledger")
    cost_hold = quote.cost_hold
    if isinstance(hard, dict):
        reservation = reserve_before_dispatch(
            hard,
            call_id=attempt["request_id"],
            request_body=encoded,
            output_token_reservation=quote.output_bound,
            allow_concurrent=True,
        )
        reservation["purpose"] = "obligation_curation"
        if hard.get("strict_output_cap") is True:
            reservation["request_body_sha256"] = sha256(encoded).hexdigest()
        cost_hold = max(cost_hold, float(reservation["cost_bound_usd"]))
    attempt["token_reservation"] = quote.token_hold
    attempt["cost_reserve"] = cost_hold
    attempt["output_token_bound"] = quote.output_bound
    record.setdefault("obligation_curation_attempts", []).append(attempt)
    record["calls_used"] += 1
    record["tokens_reserved"] = int(record.get("tokens_reserved") or 0) + quote.token_hold
    if attempt["metered_cost"]:
        record["estimated_cost_reserved_usd"] = (
            float(record.get("estimated_cost_reserved_usd") or 0) + cost_hold
        )


def _release_local_hold(record: dict[str, Any], attempt: dict[str, Any]) -> None:
    record["tokens_reserved"] = max(
        0, int(record.get("tokens_reserved") or 0) - attempt["token_reservation"]
    )
    if attempt["metered_cost"]:
        record["estimated_cost_reserved_usd"] = max(
            0.0,
            float(record.get("estimated_cost_reserved_usd") or 0) - attempt["cost_reserve"],
        )


def release_not_dispatched(record: dict[str, Any], attempt: dict[str, Any]) -> None:
    """Only call when no provider I/O could have begun."""
    hard = record.get("hard_budget_ledger")
    if isinstance(hard, dict):
        cancel_before_dispatch(hard, call_id=attempt["request_id"])
    _release_local_hold(record, attempt)
    record["calls_used"] = max(0, record["calls_used"] - 1)
    attempt.update({"status": "fallback", "attempt_status": "not_dispatched"})


def retain_unknown(
    record: dict[str, Any], attempt: dict[str, Any], *, now: Callable[[], str]
) -> None:
    """Retain the full liability; abandon only the auxiliary dispatch gate."""

    attempt.update(
        {
            "status": "fallback",
            "attempt_status": "unknown",
            "reason": "uncertain_delivery_or_usage",
            "finished_at": now(),
        }
    )
    hard = record.get("hard_budget_ledger")
    if isinstance(hard, dict):
        prior_blocker = hard.get("blocked_reason")
        try:
            mark_unknown(hard, call_id=attempt["request_id"])
            if prior_blocker not in {None, "Provider call outcome or usage is unknown"}:
                hard["blocked_reason"] = prior_blocker
            elif hard.get("strict_output_cap") is not True:
                abandon_unknown_curation(hard, call_id=attempt["request_id"])
        except BudgetExceeded:
            if not hard.get("blocked_reason"):
                hard["blocked_reason"] = "Saved auxiliary reservation is inconsistent"


def settle(
    record: dict[str, Any],
    attempt: dict[str, Any],
    *,
    usage: Usage | None,
    rejected: bool,
    prices: dict[str, float],
    now: Callable[[], str],
    estimate_cost: Callable[[str, Usage], float | None],
) -> bool:
    """Settle reported usage or known rejection; return whether result may apply."""

    identifier = attempt["request_id"]
    strict_ledger = record.get("hard_budget_ledger")
    if isinstance(strict_ledger, dict) and strict_ledger.get("strict_output_cap") is True:
        if attempt.get("attempt_status") in {"settled", "rejected", "not_dispatched", "unknown"}:
            return False
        rows = [row for row in strict_ledger["calls"] if row.get("call_id") == identifier]
        if len(rows) != 1 or rows[0].get("status") != "reserved":
            strict_ledger.setdefault(
                "strict_integrity_error", "Bounded curation settlement changed"
            )
            strict_ledger["blocked_reason"] = strict_ledger["strict_integrity_error"]
            return False
    estimate = estimate_cost(attempt["model"], usage) if usage is not None else None
    if attempt.get("hosted"):
        try:
            if rejected:
                cloud_research.mark_call_provider_rejected(record["id"], identifier)
            elif estimate is not None and usage is not None:
                cloud_research.settle_call(
                    record["id"],
                    identifier,
                    input_tokens=usage["input_tokens"],
                    output_tokens=usage["output_tokens"],
                    estimated_cost_usd=estimate,
                )
            else:
                cloud_research.mark_call_unknown(record["id"], identifier)
        except cloud_research.CloudResearchUnavailable:
            attempt["cloud_settlement_status"] = "unknown"
            retain_unknown(record, attempt, now=now)
            return False
    hard = record.get("hard_budget_ledger")
    if rejected:
        if isinstance(hard, dict):
            settle_rejected(hard, call_id=identifier)
        _release_local_hold(record, attempt)
        attempt.update(
            {"status": "fallback", "attempt_status": "rejected", "reason": "provider_rejected"}
        )
        return False
    if usage is None or estimate is None:
        retain_unknown(record, attempt, now=now)
        return False
    integrity_failure = False
    if isinstance(hard, dict):
        try:
            settle_after_response(
                hard,
                call_id=identifier,
                input_tokens=int(usage["input_tokens"] or 0),
                output_tokens=int(usage["output_tokens"] or 0),
                input_price_per_million=(
                    hard["input_price_per_million"]
                    if hard.get("strict_output_cap") is True
                    else max(prices["input"], prices["cache_write"])
                ),
                output_price_per_million=(
                    hard["output_price_per_million"]
                    if hard.get("strict_output_cap") is True
                    else prices["output"]
                ),
            )
        except BudgetExceeded:
            # Strict settlement can retain the actual charged usage and then
            # raise to fence further admission. Never turn that charge into
            # an unknown hold or apply its scientific proposal.
            integrity_failure = hard.get("strict_output_cap") is True and any(
                item.get("call_id") == identifier and item.get("status") == "settled"
                for item in hard["calls"]
            )
            if not integrity_failure:
                retain_unknown(record, attempt, now=now)
                return False
    _release_local_hold(record, attempt)
    if attempt["metered_cost"] and record.get("cost_status") == "available":
        record["estimated_cost_usd"] = float(record.get("estimated_cost_usd") or 0) + estimate
    attempt.update(
        {
            "status": "fallback",
            "attempt_status": "settled",
            "token_usage": usage,
            "estimated_cost_usd": estimate if attempt["metered_cost"] else None,
            "reason": (
                "bounded_arm_integrity_violation"
                if integrity_failure
                else "invalid_or_stale_response"
            ),
        }
    )
    return not integrity_failure
