"""Write-ahead resource accounting for optional obligation curation.

Use existing hard and cloud ledgers, never an independent wallet. Headroom
preview is advisory; atomic reservations remain the final admission authority.
All mutation helpers run under the session state lock.
"""

from __future__ import annotations

import os
from copy import deepcopy
from typing import Any

from sigma import cloud_research
from sigma.research_budget import (
    BudgetExceeded,
    abandon_unknown_curation,
    cancel_before_dispatch,
    mark_unknown,
    reserve_before_dispatch,
    settle_after_response,
    settle_rejected,
)
from sigma.research_curation_transport import Liability


def check_headroom(
    record: dict[str, Any],
    *,
    encoded: bytes,
    call_id: str,
    quote: Liability,
    hosted: bool,
) -> None:
    """Reserve room for the next runnable research wave before auxiliary work."""
    from sigma import research_sessions as sessions

    hard = record.get("hard_budget_ledger")
    preview = deepcopy(hard) if isinstance(hard, dict) else None
    if preview is not None:
        reserve_before_dispatch(
            preview,
            call_id=call_id,
            request_body=encoded,
            output_token_reservation=quote.output_bound,
            allow_concurrent=True,
        )
    active = [
        branch
        for branch in record["strategy_runs"]
        if branch.get("status") in {"queued", "running"}
    ]
    if record["calls_used"] + 1 + 2 * len(active) > record["call_limit"]:
        raise BudgetExceeded("Auxiliary call would consume next research pair capacity")
    next_cost = 0.0
    next_liability = 0.0
    next_tokens = 0
    for index, branch in enumerate(active):
        role = "skeptic" if branch.get("pending_investigation") else "investigator"
        cycle = branch["cycle"] + int(role == "investigator")
        context = sessions._portfolio_context(record, branch, role, cycle)
        payload = sessions._role_request_payload(record, role, context)
        wire = sessions._serialized_role_request(payload)
        ceiling = sessions.MODEL_OUTPUT_LIMITS[record["model"]]
        estimate = (
            ceiling
            if preview is not None
            else min(ceiling, max(1, int(record.get("output_token_limit") or 4000)))
        )
        next_tokens += len(wire) + 8192 + estimate
        if preview is not None:
            reserve_before_dispatch(
                preview,
                call_id=f"curation-preview-{index}",
                request_body=wire,
                output_token_reservation=ceiling,
                allow_concurrent=True,
            )
        cost = sessions._reserve_cost(record, context, role, estimate=preview is None)
        liability = sessions._reserve_cost(record, context, role, estimate=False)
        if cost is None or liability is None:
            raise BudgetExceeded("Research wave cannot be priced")
        next_cost += cost
        next_liability += liability
    token_limit = record.get("total_token_limit")
    # The local hard ledger separately enforces cumulative input and cost.
    # The hosted aggregate guard includes both input and output.
    if hosted and (
        type(token_limit) is not int
        or int(record.get("tokens_used") or 0)
        + int(record.get("tokens_reserved") or 0)
        + quote.token_hold
        + next_tokens
        > token_limit
    ):
        raise BudgetExceeded("Auxiliary and next research wave exceed token capacity")
    cost_limit = record.get("maximum_estimated_cost_usd")
    if cost_limit is not None and (
        record.get("cost_status") != "available"
        or not isinstance(record.get("estimated_cost_usd"), (int, float))
        or float(record["estimated_cost_usd"])
        + float(record.get("estimated_cost_reserved_usd") or 0)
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
                int(snapshot["user_reserved_or_observed_tokens"])
                + quote.token_hold
                + next_tokens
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


def retain_unknown(record: dict[str, Any], attempt: dict[str, Any]) -> None:
    """Retain the full liability; abandon only the auxiliary dispatch gate."""
    from sigma import research_sessions as sessions

    attempt.update(
        {
            "status": "fallback",
            "attempt_status": "unknown",
            "reason": "uncertain_delivery_or_usage",
            "finished_at": sessions._now(),
        }
    )
    hard = record.get("hard_budget_ledger")
    if isinstance(hard, dict):
        prior_blocker = hard.get("blocked_reason")
        try:
            mark_unknown(hard, call_id=attempt["request_id"])
            if prior_blocker not in {None, "Provider call outcome or usage is unknown"}:
                hard["blocked_reason"] = prior_blocker
            else:
                abandon_unknown_curation(hard, call_id=attempt["request_id"])
        except BudgetExceeded:
            if not hard.get("blocked_reason"):
                hard["blocked_reason"] = "Saved auxiliary reservation is inconsistent"


def settle(
    record: dict[str, Any],
    attempt: dict[str, Any],
    *,
    usage: dict[str, int | None] | None,
    rejected: bool,
    prices: dict[str, float],
) -> bool:
    """Settle reported usage or known rejection; return whether result may apply."""
    from sigma import research_sessions as sessions

    identifier = attempt["request_id"]
    estimate = sessions._estimate_cost(attempt["model"], usage) if usage is not None else None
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
            retain_unknown(record, attempt)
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
        retain_unknown(record, attempt)
        return False
    if isinstance(hard, dict):
        try:
            settle_after_response(
                hard,
                call_id=identifier,
                input_tokens=int(usage["input_tokens"] or 0),
                output_tokens=int(usage["output_tokens"] or 0),
                input_price_per_million=max(prices["input"], prices["cache_write"]),
                output_price_per_million=prices["output"],
            )
        except BudgetExceeded:
            retain_unknown(record, attempt)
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
            "reason": "invalid_or_stale_response",
        }
    )
    return True
