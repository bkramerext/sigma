"""Private, non-reusable campaign allocations layered over strict session ledgers.

Allocation ceilings are escrowed for the entire campaign, including review.
No unused or ambiguous liability is recycled. The caller must invoke the
dispatch gate at the actual transport boundary; this module does not dispatch.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import stat
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any

from sigma.research_budget import BudgetExceeded, _validate_strict_calls, new_ledger, totals
from sigma.rq_benchmarks import freeze

Record = dict[str, Any]
VERSION = "rq-campaign-budget-v1"
LIMITS = (
    "call_limit",
    "input_token_limit",
    "output_tokens_per_call",
    "total_output_token_limit",
    "cost_limit_usd",
    "input_price_per_million",
    "output_price_per_million",
)
KINDS = {"paired", "comparator", "review"}
MAX_FILE = 8 * 1024 * 1024


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise BudgetExceeded(message)


def _positive(value: Any) -> bool:
    return type(value) is int and 0 < value <= 10**15


def _digest(value: Any) -> bool:
    return (
        isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)
    )


def _nanos(value: Any) -> int:
    _require(type(value) in (int, float), "Invalid monetary ceiling")
    amount = Decimal(str(value)) * 10**9
    _require(
        amount.is_finite() and amount >= 0 and amount == amount.to_integral_value(),
        "Monetary ceiling must be nonnegative whole nanodollars",
    )
    return int(amount)


def freeze_campaign(
    slots: list[Record],
    *,
    total_cost_nanos: int,
    total_calls: int,
    total_input: int,
    total_output: int,
) -> Record:
    """Freeze every slot and its independent physical binding before dispatch."""
    _require(
        all(_positive(x) for x in (total_cost_nanos, total_calls, total_input, total_output)),
        "Invalid campaign limits",
    )
    _require(isinstance(slots, list) and 0 < len(slots) <= 512, "Invalid slot inventory")
    identifiers: set[str] = set()
    bindings: set[str] = set()
    allocated = [0, 0, 0, 0]
    clean = []
    for slot in slots:
        _require(
            isinstance(slot, dict) and set(slot) == {"slot_id", "kind", "binding_sha256", "limits"},
            "Invalid campaign slot",
        )
        identifier, binding, limits = slot["slot_id"], slot["binding_sha256"], slot["limits"]
        _require(
            isinstance(identifier, str)
            and 0 < len(identifier) <= 128
            and identifier not in identifiers
            and _digest(binding)
            and binding not in bindings
            and slot["kind"] in KINDS
            and isinstance(limits, dict)
            and set(limits) == set(LIMITS),
            "Duplicate or invalid campaign slot binding",
        )
        _require(
            all(_positive(limits[key]) for key in LIMITS[:4])
            and limits["output_tokens_per_call"] <= limits["total_output_token_limit"]
            and (slot["kind"] != "comparator" or limits["call_limit"] == 1),
            "Invalid slot token or call ceiling",
        )
        new_ledger(**limits, strict_output_cap=True)
        cost = _nanos(limits["cost_limit_usd"])
        _require(cost > 0, "Slot cost ceiling must be positive")
        _require(
            all(_nanos(limits[key]) > 0 for key in LIMITS[-2:]),
            "Explicit positive frozen rates required",
        )
        identifiers.add(identifier)
        bindings.add(binding)
        for i, value in enumerate(
            (
                cost,
                limits["call_limit"],
                limits["input_token_limit"],
                limits["total_output_token_limit"],
            )
        ):
            allocated[i] += value
        clean.append({**slot, "limits": dict(limits)})
    ceilings = (total_cost_nanos, total_calls, total_input, total_output)
    _require(
        all(used <= cap for used, cap in zip(allocated, ceilings, strict=True)),
        "Campaign allocation exceeds frozen ceiling",
    )
    body = {
        "version": VERSION,
        "total_cost_nanos": total_cost_nanos,
        "total_calls": total_calls,
        "total_input": total_input,
        "total_output": total_output,
        "slots": clean,  # Frozen protocol order; never sort or let a caller skip slots.
    }
    return {**body, "sha256": freeze(body)}


def _verify_plan(plan: Record, expected_sha256: str) -> None:
    _require(_digest(expected_sha256), "Missing independently retained campaign digest")
    rebuilt = freeze_campaign(
        plan["slots"],
        total_cost_nanos=plan["total_cost_nanos"],
        total_calls=plan["total_calls"],
        total_input=plan["total_input"],
        total_output=plan["total_output"],
    )
    _require(rebuilt == plan and plan["sha256"] == expected_sha256, "Campaign plan changed")


def _private_parent(path: Path) -> None:
    _require(path.is_absolute() and path.parent.resolve() == path.parent, "Unsafe campaign path")
    info = path.parent.stat()
    _require(
        stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077,
        "Campaign directory must be private",
    )


def _private_fd(fd: int) -> None:
    info = os.fstat(fd)
    _require(
        stat.S_ISREG(info.st_mode)
        and info.st_uid == os.getuid()
        and not info.st_mode & 0o077
        and info.st_nlink == 1
        and info.st_size <= MAX_FILE,
        "Unsafe campaign file",
    )


@contextmanager
def _locked(path: Path, *, create: bool = False) -> Iterator[None]:
    _private_parent(path)
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    if create:
        flags |= os.O_CREAT | os.O_EXCL
    fd = os.open(path.with_name(path.name + ".lock"), flags, 0o600)
    try:
        _private_fd(fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _unique(pairs: list[tuple[str, Any]]) -> Record:
    result: Record = {}
    for key, value in pairs:
        _require(key not in result, "Duplicate campaign JSON field")
        result[key] = value
    return result


def _read(path: Path, digest: str, plan: Record) -> Record:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        _private_fd(stream.fileno())
        raw = stream.read(MAX_FILE + 1)
    _require(len(raw) <= MAX_FILE, "Campaign journal too large")
    state = json.loads(raw, object_pairs_hook=_unique)
    _require(
        isinstance(state, dict)
        and set(state) == {"plan_sha256", "claims", "stopped"}
        and state["plan_sha256"] == digest
        and isinstance(state["claims"], dict)
        and type(state["stopped"]) is bool,
        "Campaign journal changed",
    )
    slots = {slot["slot_id"]: slot for slot in plan["slots"]}
    for identifier, claim in state["claims"].items():
        _require(
            identifier in slots
            and isinstance(claim, dict)
            and set(claim)
            == {"binding_sha256", "terminal", "receipt_ids", "accounting", "dispatched_call_ids"}
            and claim["binding_sha256"] == slots[identifier]["binding_sha256"]
            and type(claim["terminal"]) is bool
            and isinstance(claim["dispatched_call_ids"], list)
            and all(isinstance(x, str) and 0 < len(x) <= 256 for x in claim["dispatched_call_ids"])
            and len(set(claim["dispatched_call_ids"])) == len(claim["dispatched_call_ids"])
            and len(claim["dispatched_call_ids"]) <= slots[identifier]["limits"]["call_limit"]
            and isinstance(claim["receipt_ids"], list)
            and all(_digest(x) for x in claim["receipt_ids"])
            and len(set(claim["receipt_ids"])) == len(claim["receipt_ids"])
            and (claim["accounting"] is None or isinstance(claim["accounting"], dict))
            and claim["terminal"] == (claim["accounting"] is not None),
            "Invalid campaign claim",
        )
    # Every claim is a prefix of the independently frozen order, with at
    # most one active slot. Refuse corrupt or reordered recovery journals.
    order = [slot["slot_id"] for slot in plan["slots"]]
    claimed = state["claims"]
    _require(
        set(claimed) == set(order[: len(claimed)])
        and all(claimed[key]["terminal"] for key in order[: max(0, len(claimed) - 1)]),
        "Campaign claim order changed",
    )
    return state


def _write(path: Path, state: Record, *, create: bool = False) -> None:
    data = json.dumps(state, sort_keys=True, allow_nan=False).encode()
    _require(len(data) <= MAX_FILE, "Campaign journal too large")
    fd, name = tempfile.mkstemp(dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if create:
            os.link(temporary, path, follow_symlinks=False)
        else:
            os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def initialize(path: Path, plan: Record, expected_sha256: str) -> None:
    """Exclusive initialization; existing journals are never reset."""
    _verify_plan(plan, expected_sha256)
    with _locked(path, create=True):
        _write(
            path,
            {"plan_sha256": expected_sha256, "claims": {}, "stopped": False},
            create=True,
        )


def _slot(plan: Record, slot_id: str, binding_sha256: str, ledger: Record) -> Record:
    matches = [slot for slot in plan["slots"] if slot["slot_id"] == slot_id]
    _require(len(matches) == 1, "Unknown campaign slot")
    slot = matches[0]
    _require(
        binding_sha256 == slot["binding_sha256"]
        and ledger.get("strict_output_cap") is True
        and ledger.get("version") == 1
        and all(
            type(ledger.get(key)) is type(value) and ledger.get(key) == value
            for key, value in slot["limits"].items()
        ),
        "Campaign slot or authoritative ledger changed",
    )
    return slot


def claim_slot(
    path: Path,
    plan: Record,
    expected_sha256: str,
    slot_id: str,
    binding_sha256: str,
    ledger: Record,
) -> None:
    """Consume a slot once, before real admission or comparator/reviewer work."""
    _verify_plan(plan, expected_sha256)
    _slot(plan, slot_id, binding_sha256, ledger)
    _require(ledger.get("calls") == [] and not ledger.get("blocked_reason"), "Slot is not unused")
    with _locked(path):
        state = _read(path, expected_sha256, plan)
        _require(not state["stopped"] and slot_id not in state["claims"], "Campaign claim denied")
        order = [slot["slot_id"] for slot in plan["slots"]]
        claimed = state["claims"]
        _require(
            len(claimed) < len(order)
            and order[len(claimed)] == slot_id
            and all(claim["terminal"] for claim in claimed.values()),
            "Campaign slots must be claimed in frozen order after prior settlement",
        )
        state["claims"][slot_id] = {
            "binding_sha256": binding_sha256,
            "terminal": False,
            "dispatched_call_ids": [],
            "receipt_ids": [],
            "accounting": None,
        }
        _write(path, state)


def _exceeded(ledger: Record) -> bool:
    limits = ledger
    bound = totals(ledger)
    return bool(
        ledger.get("strict_integrity_error")
        or bound["calls_including_unknown"] > limits["call_limit"]
        or bound["input_tokens_used_or_reserved"] > limits["input_token_limit"]
        or bound["output_tokens_used_or_reserved"] > limits["total_output_token_limit"]
        or not math.isfinite(bound["cost_usd_used_or_reserved"])
        or bound["cost_usd_used_or_reserved"] > limits["cost_limit_usd"]
        or any(
            row["status"] == "settled"
            and (
                row["output_tokens"] > row["output_token_reservation"]
                or row["input_tokens"] > row["input_token_bound"]
            )
            for row in ledger["calls"]
        )
    )


def check_slot_dispatch(
    path: Path,
    plan: Record,
    expected_sha256: str,
    slot_id: str,
    binding_sha256: str,
    ledger: Record,
    *,
    call_id: str,
) -> None:
    """Consume an exact call ID once, immediately before the real transport.

    The existing session ledger must independently reserve and validate the
    exact request. A consumed ID is never reusable, including after a crash.
    In-flight requests cannot be recalled after an overrun.
    """
    _verify_plan(plan, expected_sha256)
    _slot(plan, slot_id, binding_sha256, ledger)
    with _locked(path):
        state = _read(path, expected_sha256, plan)
        claim = state["claims"].get(slot_id)
        if claim is None or claim["terminal"]:
            raise BudgetExceeded("Campaign slot is not active")
        _require(not state["stopped"], "Campaign dispatch fenced")
        try:
            _require(not _exceeded(ledger) and not ledger.get("blocked_reason"), "Ledger fenced")
            _validate_strict_calls(ledger)
            dispatched = set(claim["dispatched_call_ids"])
            rows = {row["call_id"]: row for row in ledger["calls"]}
            _require(
                isinstance(call_id, str)
                and 0 < len(call_id) <= 256
                and call_id not in dispatched
                and call_id in rows
                and rows[call_id]["status"] == "reserved"
                and dispatched <= rows.keys()
                and all(
                    row["status"] == "reserved" or identifier in dispatched
                    for identifier, row in rows.items()
                )
                and len(dispatched) < ledger["call_limit"],
                "Dispatch requires a new exact reservation and intact prior history",
            )
        except Exception:
            state["stopped"] = True
            _write(path, state)
            raise
        claim["dispatched_call_ids"].append(call_id)
        _write(path, state)


def stop_campaign(
    path: Path,
    plan: Record,
    expected_sha256: str,
    slot_id: str,
    binding_sha256: str,
    ledger: Record,
) -> None:
    """Permanently fence later claims/dispatches after a transport uncertainty.

    This is a stop-only operation, not a read-only dispatch check. The original
    authoritative ledger must still be retained and reconciled.
    """
    _verify_plan(plan, expected_sha256)
    _slot(plan, slot_id, binding_sha256, ledger)
    with _locked(path):
        state = _read(path, expected_sha256, plan)
        _require(slot_id in state["claims"], "Campaign slot has not been claimed")
        state["stopped"] = True
        _write(path, state)


def _receipt_accounting(ledger: Record, receipts: list[Record]) -> tuple[Record, list[str]]:
    """Reconcile independent raw-response custody; never infer missing usage."""
    rows = {row["call_id"]: row for row in ledger["calls"]}
    _require(len(rows) == len(ledger["calls"]), "Duplicate ledger call")
    captured: set[str] = set()
    identities: set[str] = set()
    for evidence in receipts:
        _require(
            isinstance(evidence, dict)
            and set(evidence) == {"call_id", "raw", "sha256"}
            and type(evidence["raw"]) is bytes
            and len(evidence["raw"]) <= MAX_FILE,
            "Invalid receipt evidence",
        )
        call_id, raw = evidence["call_id"], evidence["raw"]
        _require(
            call_id in rows
            and call_id not in captured
            and rows[call_id]["status"] == "settled"
            and hashlib.sha256(raw).hexdigest() == evidence["sha256"],
            "Receipt does not match a unique settled call",
        )
        response = json.loads(raw, object_pairs_hook=_unique)
        identity = response.get("id")
        _require(isinstance(identity, str) and bool(identity), "Missing provider response identity")
        digest = freeze({"provider_receipt_id": identity})
        _require(digest not in identities, "Duplicate provider response identity")
        identities.add(digest)
        usage = response["usage"]
        for key in ("input_tokens", "output_tokens"):
            _require(
                type(usage[key]) is int and usage[key] >= 0 and usage[key] == rows[call_id][key],
                "Receipt usage differs from authoritative settlement",
            )
        captured.add(call_id)
    settled = [row for row in rows.values() if row["status"] == "settled"]
    held = [row for row in rows.values() if row["status"] not in {"settled", "rejected"}]
    known = sum(row["input_tokens"] + row["output_tokens"] for row in settled)
    known_cost = sum(row["cost_bound_usd"] for row in settled)
    held_cost = sum(row["cost_bound_usd"] for row in held)
    complete = bool(rows) and len(captured) == len(settled) == len(rows)
    return {
        "calls": len(rows),
        "known_tokens": known,
        "known_equivalent_cost_usd": round(known_cost, 9),
        "held_tokens": sum(
            row["input_token_bound"] + row["output_token_reservation"] for row in held
        ),
        "held_equivalent_cost_usd": round(held_cost, 9),
        "settled_receipts": len(captured),
        "missing_settled_receipts": len(settled) - len(captured),
        "unknown_or_reserved_calls": len(held),
        "rejected_calls": len(rows) - len(settled) - len(held),
        "reported_tokens": known if complete else None,
        "equivalent_cost_usd": round(known_cost, 9) if complete else None,
        "receipt_custody_authenticated": False,
        "budget_exceeded": _exceeded(ledger),
    }, sorted(identities)


def reconcile_slot(
    path: Path,
    plan: Record,
    expected_sha256: str,
    slot_id: str,
    binding_sha256: str,
    ledger: Record,
    receipts: list[Record],
) -> Record:
    """Close a claimed slot once, retaining full allocation even on crash/unknown."""
    _verify_plan(plan, expected_sha256)
    _slot(plan, slot_id, binding_sha256, ledger)
    with _locked(path):
        state = _read(path, expected_sha256, plan)
        claim = state["claims"].get(slot_id)
        if claim is None or claim["terminal"]:
            raise BudgetExceeded("Campaign slot is not active")
        try:
            if not _exceeded(ledger):
                _validate_strict_calls(ledger)
            _require(
                set(claim["dispatched_call_ids"]) == {row["call_id"] for row in ledger["calls"]},
                "Terminal ledger does not match consumed campaign dispatch IDs",
            )
            accounting, identities = _receipt_accounting(ledger, receipts)
            previous = {
                identity for other in state["claims"].values() for identity in other["receipt_ids"]
            }
            _require(not previous.intersection(identities), "Receipt reused across campaign slots")
        except Exception:
            state["stopped"] = True
            _write(path, state)
            raise
        if (
            accounting["budget_exceeded"]
            or accounting["unknown_or_reserved_calls"]
            or accounting["missing_settled_receipts"]
            or ledger.get("blocked_reason")
        ):
            state["stopped"] = True
        claim.update(terminal=True, receipt_ids=identities, accounting=accounting)
        _write(path, state)
        return accounting


def campaign_report(path: Path, plan: Record, expected_sha256: str) -> Record:
    """Separate treatment/reviewer results; do not normalize incomplete denominators."""
    _verify_plan(plan, expected_sha256)
    with _locked(path):
        state = _read(path, expected_sha256, plan)
    groups: Record = {}
    for group, kinds in (("treatment", {"paired", "comparator"}), ("review", {"review"})):
        slots = [slot for slot in plan["slots"] if slot["kind"] in kinds]
        claims = [state["claims"].get(slot["slot_id"]) for slot in slots]
        results = [claim["accounting"] for claim in claims if claim and claim["terminal"]]
        complete = len(results) == len(slots) and all(
            result["reported_tokens"] is not None for result in results
        )
        groups[group] = {
            "allocated_cost_nanos": sum(_nanos(slot["limits"]["cost_limit_usd"]) for slot in slots),
            "slots": len(slots),
            "closed_slots": len(results),
            "active_slots": sum(bool(claim and not claim["terminal"]) for claim in claims),
            "unclosed_allocated_cost_nanos": sum(
                _nanos(slot["limits"]["cost_limit_usd"])
                for slot, claim in zip(slots, claims, strict=True)
                if not claim or not claim["terminal"]
            ),
            "known_tokens": sum(result["known_tokens"] for result in results),
            "held_tokens": sum(result["held_tokens"] for result in results),
            "known_equivalent_cost_usd": round(
                sum(result["known_equivalent_cost_usd"] for result in results), 9
            ),
            "held_equivalent_cost_usd": round(
                sum(result["held_equivalent_cost_usd"] for result in results), 9
            ),
            "reported_tokens": sum(result["reported_tokens"] for result in results)
            if complete
            else None,
            "equivalent_cost_usd": round(
                sum(result["equivalent_cost_usd"] for result in results), 9
            )
            if complete
            else None,
        }
    return {
        "plan_sha256": expected_sha256,
        "stopped": state["stopped"],
        "groups": groups,
        "unclaimed_slots": len(plan["slots"]) - len(state["claims"]),
        "receipt_custody_authenticated": False,
        "provider_invoice_verified": False,
    }
