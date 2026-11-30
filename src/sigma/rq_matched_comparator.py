"""Offline recorded independent sampling, never a product agent or provider client.

The local evaluator supplies a preregistered shared scientific input and
recorded samples. Receipt identifiers and usage are attestations from that
evaluator, not authentication or actual live trial evidence.
"""

from __future__ import annotations

import fcntl
import json
import os
import time
from collections.abc import Callable
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from typing import Any

from sigma import rq_benchmarks as rq
from sigma.increment22_baseline import dispatch_turn
from sigma.research_budget import (
    BudgetExceeded,
    mark_unknown,
    new_ledger,
    reserve_before_dispatch,
    settle_after_response,
    totals,
)
from sigma.rq_matched_runs import _controls, _require_queued, freeze_protocol

VERSION = "rq-offline-comparator-v1"
PERSISTENT_VERSION = "rq-persistent-single-role-fixture-v1"
_MAX_JOURNAL_BYTES = 32 * 1024 * 1024


def scientific_starting_input(admission: dict[str, Any]) -> dict[str, Any]:
    """Canonical full frozen scientific input, excluding treatment and answer history."""
    _require_queued(admission)
    _controls(admission)
    return deepcopy(
        {
            "objective": admission["problem"],
            "desired_outcomes": admission.get("desired_outcomes"),
            "research_method_sources": admission["research_method_sources"],
            "uploaded_project_evidence": admission.get("uploaded_project_evidence", []),
            "prior_findings": admission["prior_session_findings"],
            "prior_obligations": admission["prior_session_obligations"],
            "prior_failures": admission["prior_session_failures"],
            "strategies": [
                {
                    "id": row["strategy_id"],
                    "title": row["strategy_title"],
                    "approach": row["strategy_text"],
                    "initial_question": row["current_question"],
                }
                for row in admission["strategy_runs"]
            ],
        }
    )


def freeze_comparator(
    protocol: dict[str, Any],
    expected_protocol_sha256: str,
    admission: dict[str, Any],
    *,
    kind: str,
    sample_count: int,
    starting_input: dict[str, Any],
    session_turns: list[int] | None = None,
    seed: int | None = None,
) -> dict[str, Any]:
    """Predeclare a comparator sharing product-run controls, without dispatch."""
    controls = _controls(admission)
    rebuilt = freeze_protocol(
        admission,
        case_sha256=protocol["case_sha256"],
        starting_state_sha256=protocol["starting_state_sha256"],
        access_sha256=protocol["access_sha256"],
        arms=list(protocol["arms"]),
        seeds=protocol["seeds"],
        reviewer_seed=protocol["reviewer_seed"],
        version=protocol["version"],
    )
    if (
        protocol.get("sha256") != expected_protocol_sha256
        or rebuilt != protocol
        or kind not in ("unaided_single_model", "independent_sampling", "persistent_single_role")
        or type(sample_count) is not int
        or not 1 <= sample_count <= controls["hard_budget"]["call_limit"]
        or (kind == "unaided_single_model" and sample_count != 1)
        or (kind == "independent_sampling" and sample_count < 2)
        or not isinstance(starting_input, dict)
        or starting_input != scientific_starting_input(admission)
    ):
        raise ValueError("Invalid or unmatched offline comparator")
    if kind == "persistent_single_role":
        if (
            not isinstance(session_turns, list)
            or len(session_turns) < 2
            or any(type(count) is not int or count < 1 for count in session_turns)
            or sum(session_turns) != sample_count
            or type(seed) is not int
            or seed not in protocol["seeds"]
        ):
            raise ValueError("Persistent baseline requires a registered multi-session schedule")
    elif session_turns is not None or seed is not None:
        raise ValueError("Replay comparators cannot carry persistent session settings")
    body = {
        "version": VERSION,
        "protocol_sha256": expected_protocol_sha256,
        "kind": kind,
        "sample_count": sample_count,
        "input_sha256": rq.freeze(starting_input),
        "model": admission["model"],
        "effort": admission["reasoning_effort"],
        "hard_budget": deepcopy(controls["hard_budget"]),
        "external_access_verified": False,
        "confirmatory_eligible": False,
    }
    if kind == "persistent_single_role":
        body.update(
            version=PERSISTENT_VERSION,
            session_turns=deepcopy(session_turns),
            seed=seed,
            wall_seconds=admission["duration_limit_minutes"] * 60,
            access_sha256=protocol["access_sha256"],
            starting_state_sha256=protocol["starting_state_sha256"],
            tool_dispatch_enabled=False,
            offline_fixture_only=True,
        )
    return {**body, "sha256": rq.freeze(body)}


def replay_comparator(
    plan: dict[str, Any],
    expected_plan_sha256: str,
    starting_input: dict[str, Any],
    samples: list[dict[str, Any]],
) -> dict[str, Any]:
    """Replay recorded samples under the same hard budget, no cross-sample feedback."""
    if (
        plan.get("sha256") != expected_plan_sha256
        or rq.freeze({key: value for key, value in plan.items() if key != "sha256"})
        != expected_plan_sha256
        or plan["version"] != VERSION
        or plan["input_sha256"] != rq.freeze(starting_input)
        or not isinstance(samples, list)
        or len(samples) != plan["sample_count"]
    ):
        raise ValueError("Changed comparator or missing sample")
    budget = plan["hard_budget"]
    ledger = new_ledger(
        call_limit=budget["call_limit"],
        input_token_limit=budget["input_token_limit"],
        output_tokens_per_call=budget["output_tokens_per_call"],
        cost_limit_usd=budget["cost_limit_usd"],
        input_price_per_million=budget["input_price_per_million"],
        output_price_per_million=budget["output_price_per_million"],
    )
    request_body = json.dumps(
        {
            "input": starting_input,
            "model": plan["model"],
            "effort": plan["effort"],
            "output_limit": budget["output_tokens_per_call"],
        },
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()
    seen: set[str] = set()
    outputs = []
    for sample in samples:
        identifier = sample.get("receipt_id")
        inp, out = sample.get("input_tokens"), sample.get("output_tokens")
        if (
            not isinstance(identifier, str)
            or not identifier
            or identifier in seen
            or sample.get("input_sha256") != plan["input_sha256"]
            or sample.get("model") != plan["model"]
            or sample.get("effort") != plan["effort"]
            or type(inp) is not int
            or type(out) is not int
            or inp < 0
            or not 0 <= out <= budget["output_tokens_per_call"]
            or not isinstance(sample.get("output"), str)
        ):
            raise ValueError("Unmatched, duplicate or unmetered recorded sample")
        seen.add(identifier)
        reserve_before_dispatch(ledger, call_id=identifier, request_body=request_body)
        settle_after_response(ledger, call_id=identifier, input_tokens=inp, output_tokens=out)
        outputs.append({"receipt_id": identifier, "output": sample["output"]})
    return {
        "plan_sha256": expected_plan_sha256,
        "outputs": outputs,
        "accounted_bounds": totals(ledger),
        "ledger": ledger,
        "confirmatory_eligible": False,
        "qualification": "Recorded samples only; no synthesis, provider dispatch or live RQ result.",
    }


def _journal_bytes(value: dict[str, Any]) -> bytes:
    raw = json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode()
    if len(raw) > _MAX_JOURNAL_BYTES:
        raise ValueError("Private baseline journal record exceeds size bound")
    return raw


def _sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _journal_write(path: Path, value: dict[str, Any]) -> None:
    """Exclusive immutable records; a partial write stops recovery, never replay."""
    raw = _journal_bytes(value)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    _sync_directory(path.parent)


def _journal_read(path: Path) -> dict[str, Any]:
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        if os.fstat(stream.fileno()).st_mode & 0o077:
            raise ValueError("Baseline journal must be private")
        raw = stream.read(_MAX_JOURNAL_BYTES + 1)
    if len(raw) > _MAX_JOURNAL_BYTES:
        raise ValueError("Private baseline journal record exceeds size bound")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise TypeError("Invalid baseline journal record")
    return value


def _baseline_wire(
    plan: dict[str, Any], starting_input: dict[str, Any], history: list[dict[str, Any]], index: int
) -> bytes:
    end = 0
    session = 0
    for session, count in enumerate(plan["session_turns"], start=1):
        end += count
        if index < end:
            break
    return _journal_bytes(
        {
            "model": plan["model"],
            "reasoning_effort": plan["effort"],
            "max_output_tokens": plan["hard_budget"]["output_tokens_per_call"],
            "input": starting_input,
            "history": history,
            "session": session,
            "turn": index + 1,
            "instructions": (
                "Continue the single-role researcher's investigation using its own prior work. "
                "Self-critique and revise, retain useful negative results and unresolved evidence. "
                "Use only the supplied sources; no external tool dispatch in this fixture."
            ),
        }
    )


def _baseline_reservation(
    plan: dict[str, Any], ledger: dict[str, Any], body: bytes, index: int
) -> dict[str, Any]:
    identifier = f"{plan['sha256']}:{index + 1}"
    reserve_before_dispatch(ledger, call_id=identifier, request_body=body)
    return {
        "plan_sha256": plan["sha256"],
        "turn_id": identifier,
        "request_body": body.decode("utf-8"),
        "request_sha256": sha256(body).hexdigest(),
        "ledger": deepcopy(ledger),
    }


def _baseline_finish(
    reservation: dict[str, Any],
    ledger: dict[str, Any],
    response: dict[str, Any] | None,
    *,
    elapsed: float,
) -> dict[str, Any]:
    """Reconstruct exactly what was accepted; unknown outcomes keep the reservation."""
    identifier = reservation["turn_id"]
    usage = response.get("usage") if isinstance(response, dict) else None
    if (
        isinstance(usage, dict)
        and type(usage.get("input_tokens")) is int
        and type(usage.get("output_tokens")) is int
    ):
        try:
            settle_after_response(
                ledger,
                call_id=identifier,
                input_tokens=usage["input_tokens"],
                output_tokens=usage["output_tokens"],
            )
        except BudgetExceeded:
            pass
    else:
        mark_unknown(ledger, call_id=identifier)
    status = ledger["calls"][-1]["status"]
    return {
        "reservation_sha256": rq.freeze(reservation),
        "response": response,
        "response_sha256": rq.freeze(response) if response is not None else None,
        "elapsed_seconds": elapsed,
        "ledger": deepcopy(ledger),
        "status": status,
    }


def advance_persistent_fixture(
    plan: dict[str, Any],
    expected_plan_sha256: str,
    starting_input: dict[str, Any],
    journal: Path,
    transport: Callable[[bytes], dict[str, Any]] | None = None,
    *,
    expected_request_sha256: str | None = None,
) -> dict[str, Any]:
    """Advance at most one recorded fixture turn, or inspect/recover without transport.

    Existing T146 dispatch_turn reserves in memory. Its wrapped transport makes
    that exact reservation durable before invoking the injected fixture.
    Exclusive immutable turn files and a local process lock prevent retries
    after ambiguous crashes. No provider client or tool dispatch is supplied.
    """
    if (
        plan.get("sha256") != expected_plan_sha256
        or rq.freeze({key: value for key, value in plan.items() if key != "sha256"})
        != expected_plan_sha256
        or plan.get("version") != PERSISTENT_VERSION
        or plan.get("kind") != "persistent_single_role"
        or plan.get("offline_fixture_only") is not True
        or plan.get("tool_dispatch_enabled") is not False
        or plan.get("input_sha256") != rq.freeze(starting_input)
    ):
        raise ValueError("Changed or nonpersistent baseline plan")
    budget = plan["hard_budget"]
    ledger = new_ledger(
        call_limit=budget["call_limit"],
        input_token_limit=budget["input_token_limit"],
        output_tokens_per_call=budget["output_tokens_per_call"],
        cost_limit_usd=budget["cost_limit_usd"],
        input_price_per_million=budget["input_price_per_million"],
        output_price_per_million=budget["output_price_per_million"],
    )
    schedule = plan["session_turns"]
    if (
        not isinstance(schedule, list)
        or len(schedule) < 2
        or any(type(count) is not int or count < 1 for count in schedule)
        or sum(schedule) != plan["sample_count"]
        or not 1 <= plan["sample_count"] <= budget["call_limit"]
        or type(plan["wall_seconds"]) is not int
        or plan["wall_seconds"] < 1
    ):
        raise ValueError("Invalid persistent baseline schedule")
    if not journal.exists():
        journal.mkdir(mode=0o700)
        _sync_directory(journal.parent)
    if journal.is_symlink() or not journal.is_dir() or journal.stat().st_mode & 0o077:
        raise ValueError("Private baseline journal directory required")
    lock_fd = os.open(journal / "lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _advance_locked(
            plan, starting_input, journal, ledger, transport, expected_request_sha256
        )
    finally:
        os.close(lock_fd)


def _advance_locked(
    plan: dict[str, Any],
    starting_input: dict[str, Any],
    journal: Path,
    ledger: dict[str, Any],
    transport: Callable[[bytes], dict[str, Any]] | None,
    expected_request_sha256: str | None,
) -> dict[str, Any]:
    header_path = journal / "header.json"
    if not header_path.exists():
        if {path.name for path in journal.iterdir()} != {"lock"}:
            raise ValueError("Incomplete baseline journal header")
        _journal_write(header_path, {"plan_sha256": plan["sha256"], "started_at": time.time()})
    header = _journal_read(header_path)
    if header.get("plan_sha256") != plan["sha256"]:
        raise ValueError("Journal belongs to a different baseline plan")
    started = header["started_at"]
    if type(started) not in (int, float) or not 0 < started <= time.time():
        raise ValueError("Invalid baseline clock")
    history: list[dict[str, Any]] = []
    receipt_ids: set[str] = set()
    last_elapsed = 0.0
    stopped = None
    seen_files = {"header.json", "lock"}

    def accept(finished: dict[str, Any]) -> str | None:
        response = finished["response"]
        if finished["status"] != "settled":
            return "unknown_usage_or_transport"
        if not isinstance(response, dict):
            return "missing_response"
        identifier = response.get("id")
        if not isinstance(identifier, str) or not identifier or identifier in receipt_ids:
            return "missing_or_duplicate_response_identity"
        receipt_ids.add(identifier)
        if (
            response.get("model") != plan["model"]
            or response.get("status") != "completed"
            or not isinstance(response.get("output"), str)
            or not response["output"].strip()
        ):
            return "incomplete_or_mismatched_response"
        bounds = totals(ledger)
        if (
            ledger["calls"][-1]["output_tokens"] > ledger["output_tokens_per_call"]
            or bounds["cost_usd_used_or_reserved"] > ledger["cost_limit_usd"]
            or finished["elapsed_seconds"] > plan["wall_seconds"]
        ):
            return "cap_exceeded"
        history.append({"id": identifier, "output": response["output"]})
        return None

    for index in range(plan["sample_count"]):
        reserved_path = journal / f"{index + 1:04d}-reservation.json"
        finished_path = journal / f"{index + 1:04d}-result.json"
        if not reserved_path.exists():
            break
        if stopped:
            raise ValueError("Baseline journal contains a turn after stop")
        body = _baseline_wire(plan, starting_input, history, index)
        reservation = _baseline_reservation(plan, ledger, body, index)
        if _journal_read(reserved_path) != reservation:
            raise ValueError("Changed baseline request or reservation")
        seen_files.add(reserved_path.name)
        if not finished_path.exists():
            # Prior invocation could have reached the provider. Full liability
            # survives even if the process died before transport actually began.
            elapsed = max(last_elapsed, time.time() - started)
            unknown = _baseline_finish(reservation, ledger, None, elapsed=elapsed)
            _journal_write(finished_path, unknown)
            # Rebuild once below instead of settling an already changed ledger.
            ledger = deepcopy(reservation["ledger"])
        finished = _journal_read(finished_path)
        elapsed = finished["elapsed_seconds"]
        if (
            type(elapsed) not in (int, float)
            or not last_elapsed <= elapsed <= time.time() - started
            or finished
            != _baseline_finish(reservation, ledger, finished["response"], elapsed=elapsed)
        ):
            raise ValueError("Changed baseline result or settlement")
        seen_files.add(finished_path.name)
        last_elapsed = elapsed
        stopped = accept(finished)
    if {path.name for path in journal.iterdir()} != seen_files:
        raise ValueError("Unexpected or out-of-order baseline journal records")

    count = len(ledger["calls"])
    if not stopped and count == plan["sample_count"]:
        stopped = "completed_schedule"
    if not stopped and time.time() - started >= plan["wall_seconds"]:
        stopped = "wall_cap"
    if not stopped:
        body = _baseline_wire(plan, starting_input, history, count)
        try:
            _baseline_reservation(plan, deepcopy(ledger), body, count)
        except BudgetExceeded:
            stopped = "budget_cap"
    if not stopped and transport is not None:
        fixture_transport = transport
        body = _baseline_wire(plan, starting_input, history, count)
        if (
            expected_request_sha256 is not None
            and sha256(body).hexdigest() != expected_request_sha256
        ):
            raise ValueError("Fixture request digest does not match next reserved turn")
        reserved_path = journal / f"{count + 1:04d}-reservation.json"
        finished_path = journal / f"{count + 1:04d}-result.json"
        # Build an independent expected reservation, then verify actual T146
        # dispatch did exactly that before its wrapped transport runs.
        expected_ledger = deepcopy(ledger)
        reservation = _baseline_reservation(plan, expected_ledger, body, count)
        response: dict[str, Any] | None = None

        def durable_transport(raw: bytes) -> dict[str, Any]:
            nonlocal response
            if raw != body or ledger != reservation["ledger"]:
                raise ValueError("Actual baseline guard differs from frozen reservation")
            _journal_write(reserved_path, reservation)
            value = fixture_transport(raw)
            if not isinstance(value, dict):
                raise TypeError("Fixture response must be a JSON object")
            response = deepcopy(value)
            return value

        try:
            dispatch_turn(ledger, reservation["turn_id"], body, durable_transport)
        except Exception:
            if not reserved_path.exists():
                raise
            # Existing adapter retains unknown liability. Preserve any
            # returned malformed receipt, without pretending it was accepted.
            if ledger["calls"][-1]["status"] == "reserved":
                mark_unknown(ledger, call_id=reservation["turn_id"])
        elapsed = max(last_elapsed, time.time() - started)
        replayed_ledger = deepcopy(reservation["ledger"])
        finished = _baseline_finish(reservation, replayed_ledger, response, elapsed=elapsed)
        if replayed_ledger != ledger:
            raise ValueError("Baseline settlement differs from actual dispatch guard")
        _journal_write(finished_path, finished)
        stopped = accept(finished)
        if not stopped and len(ledger["calls"]) == plan["sample_count"]:
            stopped = "completed_schedule"
    return {
        "plan_sha256": plan["sha256"],
        "turns_retained": len(ledger["calls"]),
        "accepted_turns": len(history),
        "bounds": totals(ledger),
        "stop_reason": stopped,
        "next_request_sha256": (
            sha256(_baseline_wire(plan, starting_input, history, len(ledger["calls"]))).hexdigest()
            if not stopped
            else None
        ),
        "offline_fixture_only": True,
        "confirmatory_eligible": False,
        "tool_source_parity_verified": False,
        "qualification": "Private fixture journal; no live execution or actual tool parity.",
    }
