"""Fail-closed cumulative call, token and cost reservations for research arms."""

from __future__ import annotations

import math
from typing import Any

LEDGER_VERSION = 1
INPUT_TOKEN_OVERHEAD_PER_CALL = 8192


class BudgetExceeded(ValueError):
    """A provider request would exceed a research arm's frozen budget."""


def _strict_budget(ledger: dict[str, Any]) -> bool:
    """Validate opt-in immutable limits; old ledgers have no strict marker."""
    if "strict_output_cap" not in ledger:
        if "total_output_token_limit" in ledger or "strict_integrity_error" in ledger:
            raise BudgetExceeded("Strict budget fields require strict output enforcement")
        return False
    if ledger["strict_output_cap"] is not True:
        raise BudgetExceeded("Invalid strict budget marker")
    limits = ["call_limit", "input_token_limit", "output_tokens_per_call"]
    if "total_output_token_limit" in ledger:
        limits.append("total_output_token_limit")
    if any(type(ledger.get(key)) is not int or ledger[key] <= 0 for key in limits):
        raise BudgetExceeded("Strict budget limits must be positive whole numbers")
    if not _finite_amount(ledger.get("cost_limit_usd")) or ledger["cost_limit_usd"] <= 0:
        raise BudgetExceeded("Strict budget cost ceiling must be finite and positive")
    if not all(
        _finite_amount(ledger.get(key))
        for key in ("input_price_per_million", "output_price_per_million")
    ):
        raise BudgetExceeded("Strict budget rates must be finite and nonnegative")
    return True


def _finite_amount(value: Any) -> bool:
    try:
        return type(value) in (int, float) and value >= 0 and math.isfinite(value)
    except OverflowError:
        return False


def _strict_integrity_failure(ledger: dict[str, Any], reason: str) -> None:
    """A later unknown sibling must never erase an earlier integrity failure."""
    ledger.setdefault("strict_integrity_error", reason)
    ledger["blocked_reason"] = ledger["strict_integrity_error"]


def _assert_integrity_recoverable(ledger: dict[str, Any]) -> None:
    if "strict_integrity_error" in ledger:
        raise BudgetExceeded("Strict budget integrity failure cannot authorize further dispatch")


def increase_call_limit(ledger: dict[str, Any], new_limit: int) -> tuple[int, int]:
    """Audibly extend only the call ceiling; token and cost ceilings stay fixed."""
    if ledger.get("version") != LEDGER_VERSION:
        raise BudgetExceeded("Research budget ledger version is invalid")
    if type(new_limit) is not int or new_limit < int(ledger.get("call_limit", 0)):
        raise BudgetExceeded("Research call limit can only be increased by an integer")
    old_limit = int(ledger["call_limit"])
    if _strict_budget(ledger) and new_limit != old_limit:
        raise BudgetExceeded("Strict research budget call ceiling is frozen")
    ledger["call_limit"] = new_limit
    return old_limit, new_limit


def authorize_independent_review_after_unknown(
    ledger: dict[str, Any], *, uncertain_call_ids: set[str]
) -> None:
    """Lift only the unknown-dispatch gate after explicit, audited recovery.

    Unknown requests retain their full input/output/cost reservations. Only a
    separate Skeptic review can proceed when the caller has validated *all*
    unknown IDs against saved interrupted review attempts. Usage-bound errors
    and other blocked states must remain fail-closed.
    """
    if ledger.get("version") != LEDGER_VERSION:
        raise BudgetExceeded("Research budget ledger version is invalid")
    _assert_integrity_recoverable(ledger)
    if ledger.get("blocked_reason") != "Provider call outcome or usage is unknown":
        raise BudgetExceeded("The blocked research ledger is not eligible for review recovery")
    calls = ledger.get("calls")
    if not isinstance(calls, list):
        raise BudgetExceeded("The saved research budget calls are invalid")
    unknown_ids = {item.get("call_id") for item in calls if item.get("status") == "unknown"}
    if (
        not uncertain_call_ids
        or unknown_ids != uncertain_call_ids
        or len(unknown_ids) != sum(item.get("status") == "unknown" for item in calls)
        or any(item.get("status") == "reserved" for item in calls)
    ):
        raise BudgetExceeded(
            "Unknown provider reservations do not match the independently reviewable saved calls"
        )
    # Do not modify usage, any prior call, or the frozen input/cost ceilings.
    ledger["blocked_reason"] = None


def authorize_supervisor_recovery_after_unknown(ledger: dict[str, Any], *, call_id: str) -> None:
    """Resume research after one uncertain optional supervisor, retaining its full liability.

    Unlike an Investigator/Skeptic attempt, an abandoned process observation
    does not require a replacement. This narrow transition never modifies
    token, cost, or call reservations and cannot clear an unknown role request.
    """
    if ledger.get("version") != LEDGER_VERSION:
        raise BudgetExceeded("Research budget ledger version is invalid")
    _assert_integrity_recoverable(ledger)
    calls = ledger.get("calls")
    if not isinstance(calls, list):
        raise BudgetExceeded("Saved supervisor reservations are invalid")
    matches = [item for item in calls if item.get("call_id") == call_id]
    if len(matches) != 1:
        raise BudgetExceeded("Saved supervisor reservation is not unique")
    target = matches[0]
    if target.get("status") == "unknown_supervisor_abandoned":
        if ledger.get("blocked_reason"):
            raise BudgetExceeded("Another uncertain request blocks research")
        return
    if (
        target.get("purpose") != "supervisor"
        or target.get("status") != "unknown"
        or ledger.get("blocked_reason") != "Provider call outcome or usage is unknown"
        or any(
            item is not target and item.get("status") in {"reserved", "unknown"} for item in calls
        )
    ):
        raise BudgetExceeded("Supervisor recovery cannot clear another unsettled provider call")
    target["status"] = "unknown_supervisor_abandoned"
    ledger["blocked_reason"] = None


def authorize_reference_compiler_recovery_after_unknown(
    ledger: dict[str, Any], *, call_id: str
) -> None:
    """Explicitly abandon an uncertain optional compiler call without replay.

    Keep its full token and cost reservation. Other unknown role attempts and
    budget integrity violations are not eligible for this narrow recovery.
    """
    if ledger.get("version") != LEDGER_VERSION or not isinstance(call_id, str) or not call_id:
        raise BudgetExceeded("Saved compiler recovery identity or ledger version is invalid")
    _assert_integrity_recoverable(ledger)
    calls = ledger.get("calls")
    if not isinstance(calls, list):
        raise BudgetExceeded("Saved compiler budget calls are invalid")
    matches = [item for item in calls if item.get("call_id") == call_id]
    if len(matches) != 1:
        raise BudgetExceeded("Saved compiler reservation cannot be identified uniquely")
    target = matches[0]
    if target.get("status") in {"settled", "rejected"}:
        if ledger.get("blocked_reason") or any(
            item.get("status") in {"reserved", "unknown"} for item in calls
        ):
            raise BudgetExceeded("Other unsettled provider requests block compiler recovery")
        return
    if target.get("status") == "unknown_compiler_abandoned":
        if ledger.get("blocked_reason"):
            raise BudgetExceeded("Another uncertain provider call blocks research")
        return
    if target.get("status") == "reserved":
        mark_unknown(ledger, call_id=call_id)
    elif target.get("status") != "unknown":
        raise BudgetExceeded("Saved compiler attempt is not an uncertain provider call")
    if ledger.get("blocked_reason") != "Provider call outcome or usage is unknown" or any(
        item is not target and item.get("status") in {"reserved", "unknown"} for item in calls
    ):
        raise BudgetExceeded("Unknown compiler usage cannot bypass another budget failure")
    # Keep the exact original liability; distinguish this explicitly abandoned
    # compiler from uncertain role calls in independent Skeptic recovery.
    target["status"] = "unknown_compiler_abandoned"
    ledger["blocked_reason"] = None


def new_ledger(
    *,
    call_limit: int,
    input_token_limit: int,
    output_tokens_per_call: int,
    cost_limit_usd: float,
    input_price_per_million: float,
    output_price_per_million: float,
    strict_output_cap: bool = False,
    total_output_token_limit: int | None = None,
) -> dict[str, Any]:
    if type(strict_output_cap) is not bool or (
        not strict_output_cap and total_output_token_limit is not None
    ):
        raise BudgetExceeded("Invalid strict budget configuration")
    if not strict_output_cap and min(call_limit, input_token_limit, output_tokens_per_call) < 1:
        raise ValueError("Research budget limits must be positive")
    if (
        not strict_output_cap
        and min(cost_limit_usd, input_price_per_million, output_price_per_million) < 0
    ):
        raise ValueError("Research budget prices and cost limit cannot be negative")
    ledger: dict[str, Any] = {
        "version": LEDGER_VERSION,
        "call_limit": call_limit,
        "input_token_limit": input_token_limit,
        "output_tokens_per_call": output_tokens_per_call,
        "cost_limit_usd": cost_limit_usd if strict_output_cap else round(cost_limit_usd, 9),
        "input_price_per_million": input_price_per_million,
        "output_price_per_million": output_price_per_million,
        "calls": [],
        "blocked_reason": None,
    }
    if strict_output_cap:
        ledger["strict_output_cap"] = True
        if total_output_token_limit is not None:
            ledger["total_output_token_limit"] = total_output_token_limit
        _strict_budget(ledger)
    return ledger


def _call_bounds(ledger: dict[str, Any]) -> tuple[int, int, float, int]:
    input_bound = output_bound = calls = 0
    cost_bound = 0.0
    for item in ledger["calls"]:
        calls += 1
        if item["status"] in {"settled", "rejected"}:
            input_bound += item["input_tokens"]
            output_bound += item["output_tokens"]
        else:
            # A dispatched request with unknown outcome keeps the entire
            # reservation. It is never silently treated as zero usage.
            input_bound += item["input_token_bound"]
            output_bound += item["output_token_reservation"]
        cost_bound += item["cost_bound_usd"]
    return input_bound, output_bound, cost_bound, calls


def _validate_strict_calls(ledger: dict[str, Any]) -> None:
    """Refuse malformed or underheld saved liabilities before any new claim."""
    rows = ledger.get("calls")
    if not isinstance(rows, list):
        raise BudgetExceeded("Invalid strict budget call history")
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            raise BudgetExceeded("Invalid strict budget call row")
        identifier = row.get("call_id")
        status = row.get("status")
        if (
            not isinstance(identifier, str)
            or not identifier
            or identifier in seen
            or status
            not in (
                "reserved",
                "settled",
                "rejected",
                "unknown",
                "unknown_supervisor_abandoned",
                "unknown_compiler_abandoned",
                "unknown_curation_abandoned",
            )
            or any(
                type(row.get(key)) is not int or row[key] < 0
                for key in ("request_body_bytes", "input_token_bound", "output_token_reservation")
            )
            or row["input_token_bound"] != row["request_body_bytes"] + INPUT_TOKEN_OVERHEAD_PER_CALL
            or not 1 <= row["output_token_reservation"] <= ledger["output_tokens_per_call"]
            or not _finite_amount(row.get("cost_bound_usd"))
        ):
            raise BudgetExceeded("Invalid strict budget call liability")
        seen.add(identifier)
        if status in ("settled", "rejected"):
            if any(
                type(row.get(key)) is not int or row[key] < 0
                for key in ("input_tokens", "output_tokens")
            ):
                raise BudgetExceeded("Invalid strict budget settled usage")
            inp, out = row["input_tokens"], row["output_tokens"]
            if (
                inp > row["input_token_bound"]
                or out > row["output_token_reservation"]
                or (status == "rejected" and (inp or out))
            ):
                raise BudgetExceeded("Invalid strict budget settled liability")
        else:
            inp, out = row["input_token_bound"], row["output_token_reservation"]
        try:
            minimum_cost = _cost_bound(ledger, inp, out)
        except OverflowError as exc:
            raise BudgetExceeded("Invalid strict budget call cost") from exc
        if not _finite_amount(minimum_cost) or row["cost_bound_usd"] < minimum_cost:
            raise BudgetExceeded("Underheld strict budget call cost")


def reserve_before_dispatch(
    ledger: dict[str, Any],
    *,
    call_id: str,
    request_body: bytes,
    output_token_reservation: int | None = None,
    allow_concurrent: bool = False,
) -> dict[str, Any]:
    """Reserve usage/cost before dispatch; request bytes bound input tokens.

    Portfolio dispatch may permit multiple distinct reservations when the caller
    serializes ledger mutations under its session state lock. Every new claim
    still checks aggregate call, input-token and cost ceilings atomically.
    Standalone/legacy callers retain the one-outstanding-call default.
    """
    if ledger.get("version") != LEDGER_VERSION:
        raise BudgetExceeded("Research budget ledger version is invalid")
    strict = _strict_budget(ledger)
    _assert_integrity_recoverable(ledger)
    if ledger.get("blocked_reason"):
        raise BudgetExceeded("Research arm is blocked by an unknown or invalid provider call")
    if strict:
        if not isinstance(call_id, str) or not call_id or type(request_body) is not bytes:
            raise BudgetExceeded("Invalid strict budget request identity")
        _validate_strict_calls(ledger)
    if not allow_concurrent and any(item.get("status") == "reserved" for item in ledger["calls"]):
        raise BudgetExceeded("A prior provider call is still in flight or unsettled")
    if any(item.get("call_id") == call_id for item in ledger["calls"]):
        raise BudgetExceeded("Research call ID has already been reserved")
    input_token_bound = len(request_body) + INPUT_TOKEN_OVERHEAD_PER_CALL
    output_reservation = (
        int(ledger["output_tokens_per_call"])
        if output_token_reservation is None
        else output_token_reservation
    )
    if type(output_reservation) is not int or output_reservation < 1:
        raise BudgetExceeded("Research output reservation must be a positive whole number")
    used_input, used_output, used_cost, calls = _call_bounds(ledger)
    if strict:
        if output_reservation > ledger["output_tokens_per_call"]:
            raise BudgetExceeded("Strict research per-call output ceiling would be exceeded")
        if (
            "total_output_token_limit" in ledger
            and used_output + output_reservation > ledger["total_output_token_limit"]
        ):
            raise BudgetExceeded("Strict research cumulative output ceiling would be exceeded")
        if not _finite_amount(used_cost) or any(
            type(value) is not int or value < 0 for value in (used_input, used_output)
        ):
            raise BudgetExceeded("Invalid strict budget liability")
    if calls + 1 > int(ledger["call_limit"]):
        raise BudgetExceeded("Research arm call limit would be exceeded")
    if used_input + input_token_bound > int(ledger["input_token_limit"]):
        raise BudgetExceeded("Research arm cumulative input-token limit would be exceeded")
    try:
        call_cost_bound = _cost_bound(ledger, input_token_bound, output_reservation)
    except OverflowError as exc:
        if not strict:
            raise
        raise BudgetExceeded("Invalid strict budget reservation cost") from exc
    if strict and not _finite_amount(call_cost_bound):
        raise BudgetExceeded("Invalid strict budget reservation cost")
    if used_cost + call_cost_bound > float(ledger["cost_limit_usd"]):
        remaining = max(0.0, float(ledger["cost_limit_usd"]) - used_cost)
        raise BudgetExceeded(
            "Research arm reserved cost limit would be exceeded: "
            f"the next call needs a conservative ${call_cost_bound:.4f} reservation, "
            f"but only ${remaining:.4f} remains of the project session cap. "
            "No provider call was dispatched. Increase the session cost allowance "
            "or wait until more account allowance is available."
        )
    cost = call_cost_bound
    reservation = {
        "call_id": call_id,
        "status": "reserved",
        "request_body_bytes": len(request_body),
        # Advisory estimate only; hard dispatch authorization uses the unchanged bound.
        "estimated_input_tokens": (len(request_body) + 3) // 4,
        "estimate_basis": "serialized_utf8_bytes_divided_by_four_uncalibrated",
        "estimate_price_basis": "session_frozen_budget_rates_uncached",
        "estimate_input_price_per_million": ledger["input_price_per_million"],
        "estimate_output_price_per_million": ledger["output_price_per_million"],
        "estimated_cost_usd_uncached_output_reservation": _cost_bound(
            ledger, (len(request_body) + 3) // 4, output_reservation
        ),
        "input_token_bound": input_token_bound,
        "output_token_reservation": output_reservation,
        "cost_bound_usd": cost,
    }
    ledger["calls"].append(reservation)
    return reservation


def settle_after_response(
    ledger: dict[str, Any],
    *,
    call_id: str,
    input_tokens: int,
    output_tokens: int,
    input_price_per_million: float | None = None,
    output_price_per_million: float | None = None,
) -> None:
    """Replace a reservation with verified provider usage or block on inconsistency."""
    item = next((entry for entry in ledger["calls"] if entry["call_id"] == call_id), None)
    if item is None or item["status"] != "reserved":
        raise BudgetExceeded("Research call has no unsettled pre-dispatch reservation")
    if _strict_budget(ledger):
        _settle_strict_response(
            ledger,
            item,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            input_price_per_million=input_price_per_million,
            output_price_per_million=output_price_per_million,
        )
        return
    if (
        type(input_tokens) is not int
        or type(output_tokens) is not int
        or input_tokens < 0
        or output_tokens < 0
        or input_tokens > item["input_token_bound"]
    ):
        item["status"] = "unknown"
        ledger["blocked_reason"] = "Provider input usage exceeded or failed its reserved bound"
        raise BudgetExceeded(ledger["blocked_reason"])
    # Output reservation is a pre-dispatch estimate for affordability, not a
    # response validity ceiling. A completed response is chargeable and must
    # be recorded even when actual output exceeds the estimate; its exact cost
    # then prevents subsequent calls from exceeding the session budget.
    item.update(
        {
            "status": "settled",
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cost_bound_usd": _cost_bound(
                {
                    **ledger,
                    "input_price_per_million": (
                        input_price_per_million
                        if input_price_per_million is not None
                        else ledger["input_price_per_million"]
                    ),
                    "output_price_per_million": (
                        output_price_per_million
                        if output_price_per_million is not None
                        else ledger["output_price_per_million"]
                    ),
                },
                input_tokens,
                output_tokens,
            ),
        }
    )


def _settle_strict_response(
    ledger: dict[str, Any],
    item: dict[str, Any],
    *,
    input_tokens: int,
    output_tokens: int,
    input_price_per_million: float | None,
    output_price_per_million: float | None,
) -> None:
    """Retain known usage even on overrun; fence admission, not accounting."""
    if any(type(value) is not int or value < 0 for value in (input_tokens, output_tokens)):
        item["status"] = "unknown"
        reason = "Strict budget provider usage is invalid"
        _strict_integrity_failure(ledger, reason)
        raise BudgetExceeded(reason)
    prices = dict(ledger)
    rate_mismatch = False
    for key, reported in (
        ("input_price_per_million", input_price_per_million),
        ("output_price_per_million", output_price_per_million),
    ):
        if reported is not None and (not _finite_amount(reported) or reported != ledger[key]):
            rate_mismatch = True
            if _finite_amount(reported):
                prices[key] = max(ledger[key], reported)
    try:
        cost = _cost_bound(prices, input_tokens, output_tokens)
    except OverflowError:
        cost = math.inf
    if not _finite_amount(cost):
        item.update(
            status="unknown",
            reported_input_tokens=input_tokens,
            reported_output_tokens=output_tokens,
        )
        reason = "Strict budget provider charge cannot be represented"
        _strict_integrity_failure(ledger, reason)
        raise BudgetExceeded(reason)
    item.update(
        status="settled",
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_bound_usd=cost,
    )
    if (
        input_tokens > item["input_token_bound"]
        or output_tokens > item["output_token_reservation"]
        or output_tokens > ledger["output_tokens_per_call"]
        or rate_mismatch
    ):
        reason = "Strict budget provider usage or rates exceeded the frozen reservation"
        _strict_integrity_failure(ledger, reason)
        raise BudgetExceeded(reason)


def cancel_before_dispatch(ledger: dict[str, Any], *, call_id: str) -> None:
    """Release a reservation only when the transport definitely was not invoked."""
    index = next((i for i, item in enumerate(ledger["calls"]) if item["call_id"] == call_id), None)
    if index is None or ledger["calls"][index]["status"] != "reserved":
        raise BudgetExceeded("Only an undispatched reservation can be cancelled")
    del ledger["calls"][index]


def mark_unknown(ledger: dict[str, Any], *, call_id: str) -> None:
    """Keep the full reservation and prevent further dispatch after ambiguity."""
    item = next((entry for entry in ledger["calls"] if entry["call_id"] == call_id), None)
    if item is None:
        raise BudgetExceeded("Unknown research call has no pre-dispatch reservation")
    if item["status"] == "reserved":
        item["status"] = "unknown"
        if "strict_integrity_error" in ledger:
            ledger["blocked_reason"] = ledger["strict_integrity_error"]
        else:
            ledger["blocked_reason"] = "Provider call outcome or usage is unknown"


def settle_rejected(ledger: dict[str, Any], *, call_id: str) -> None:
    """Record an explicit provider rejection as a zero-usage attempt."""
    item = next((entry for entry in ledger["calls"] if entry["call_id"] == call_id), None)
    if item is None or item["status"] != "reserved":
        raise BudgetExceeded("Rejected research call has no unsettled reservation")
    item.update(
        {"status": "rejected", "input_tokens": 0, "output_tokens": 0, "cost_bound_usd": 0.0}
    )


def _cost_bound(ledger: dict[str, Any], input_tokens: int, output_tokens: int) -> float:
    return (
        input_tokens * float(ledger["input_price_per_million"])
        + output_tokens * float(ledger["output_price_per_million"])
    ) / 1_000_000


def totals(ledger: dict[str, Any]) -> dict[str, Any]:
    input_bound, output_bound, cost_bound, calls = _call_bounds(ledger)
    return {
        "calls_including_unknown": calls,
        "input_tokens_used_or_reserved": input_bound,
        "output_tokens_used_or_reserved": output_bound,
        "cost_usd_used_or_reserved": round(cost_bound, 9),
        "blocked_reason": ledger.get("blocked_reason"),
    }


def budget_diagnostics(ledger: dict[str, Any]) -> dict[str, Any]:
    """Partition authoritative ledger liability without interpreting unknown as zero.

    All values are accounting bounds, not a quote or permission to dispatch.
    The normal reservation guard remains authoritative.
    """
    used = totals(ledger)
    entries = ledger["calls"]
    groups = {
        "settled": [],
        "rejected": [],
        "reserved": [],
        "unknown": [],
    }
    for entry in entries:
        status = entry["status"]
        group = status if status in ("settled", "rejected", "reserved") else "unknown"
        groups[group].append(entry)
    liability = {}
    for group, rows in groups.items():
        input_bound, output_bound, cost_bound, count = _call_bounds({"calls": rows})
        liability[group] = {
            "calls": count,
            "input_tokens_used_or_reserved": input_bound,
            "output_tokens_used_or_reserved": output_bound,
            "cost_usd_used_or_reserved": round(cost_bound, 9),
        }
    return {
        **used,
        "settled_calls": liability["settled"]["calls"],
        "rejected_calls": liability["rejected"]["calls"],
        "reserved_calls": liability["reserved"]["calls"],
        "unknown_calls": liability["unknown"]["calls"],
        "call_ceiling": ledger["call_limit"],
        "input_token_ceiling": ledger["input_token_limit"],
        "cost_ceiling_usd": ledger["cost_limit_usd"],
        "remaining_call_slots": max(0, ledger["call_limit"] - used["calls_including_unknown"]),
        "remaining_input_tokens": max(
            0, ledger["input_token_limit"] - used["input_tokens_used_or_reserved"]
        ),
        "remaining_cost_bound_usd": max(
            0.0, round(ledger["cost_limit_usd"] - used["cost_usd_used_or_reserved"], 9)
        ),
        "liability_by_status": liability,
    }


def abandon_unknown_curation(ledger: dict[str, Any], *, call_id: str) -> None:
    """Retain full auxiliary liability without clearing another unknown call."""
    _assert_integrity_recoverable(ledger)
    calls = ledger.get("calls", [])
    matches = [item for item in calls if item.get("call_id") == call_id]
    if (
        ledger.get("version") != LEDGER_VERSION
        or len(matches) != 1
        or matches[0].get("purpose") != "obligation_curation"
        or matches[0].get("status") != "unknown"
        or ledger.get("blocked_reason") != "Provider call outcome or usage is unknown"
    ):
        raise BudgetExceeded("Unknown curation reservation is not eligible for abandonment")
    matches[0]["status"] = "unknown_curation_abandoned"
    if not any(item.get("status") == "unknown" for item in calls):
        ledger["blocked_reason"] = None
