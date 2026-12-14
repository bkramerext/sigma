"""Optional administrative inference orchestration, separate from research roles.

The session's frozen account and provider remain authoritative. A bounded
administrative proposal can only change attention, never scientific status.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from hashlib import sha256
from typing import Any

from sigma import cloud_research, cloud_workspaces
from sigma.model_catalog import validate_pair
from sigma.openai_connection import models
from sigma.projects import ProjectError
from sigma.research_budget import INPUT_TOKEN_OVERHEAD_PER_CALL, BudgetExceeded
from sigma.research_curation_funding import (
    FundingHeadroom,
    check_headroom,
    release_not_dispatched,
    reserve_local,
    retain_unknown,
    settle,
)
from sigma.research_curation_port import CurationPort, bounded_arm_cap, bounded_wire_cap
from sigma.research_curation_requests import RequestPolicy, prepare_request, validate_result
from sigma.research_curation_transport import dispatch, liability, same_binding
from sigma.research_evidence_catalog import EvidenceContext
from sigma.research_obligation_attention import ATTENTION_V2, ATTENTION_VERSION


def recover_interrupted_curation(record: dict[str, Any], *, now: Callable[[], str]) -> None:
    """Worker recovery never repeats a saved auxiliary request."""
    for attempt in record.get("obligation_curation_attempts", []):
        if not isinstance(attempt, dict):
            continue
        if attempt.get("attempt_status") == "preparing":
            # The provider fence is written only after all reservations.
            # A crash before that fence proves no provider transport began.
            try:
                if attempt.get("hosted"):
                    cloud_research.mark_call_not_dispatched(record["id"], attempt["request_id"])
                release_not_dispatched(record, attempt)
                attempt["reason"] = "restart_before_dispatch"
            except (BudgetExceeded, cloud_research.CloudResearchUnavailable):
                retain_unknown(record, attempt, now=now)
        elif attempt.get("attempt_status") == "dispatched_unknown":
            retain_unknown(record, attempt, now=now)


def _current_slot(record: dict[str, Any], strategy_id: str, cycle: int) -> dict[str, Any] | None:
    if record.get("status") not in {"queued", "running"}:
        return None
    return next(
        (
            branch
            for branch in record.get("strategy_runs", [])
            if branch.get("strategy_id") == strategy_id
            and branch.get("status") in {"queued", "running"}
            and branch.get("cycle") == cycle - 1
            and branch.get("pending_investigation") is None
            and branch.get("pending_skeptic") is None
        ),
        None,
    )


def _decision(record: dict[str, Any], strategy_id: str, cycle: int, reason: str) -> None:
    """Persist bounded operational reasons, without duplicating scientific data."""
    rows = record.setdefault("obligation_curation_decisions", [])
    entry = {"strategy_id": strategy_id, "cycle": cycle, "reason": reason}
    if entry not in rows:
        rows.append(entry)
        del rows[:-256]


def _prepare(
    record: dict[str, Any], strategy_id: str, cycle: int, port: CurationPort
) -> tuple[list[dict[str, Any]], dict[str, Any]]:

    config = record["obligation_attention"]
    branch = _current_slot(record, strategy_id, cycle)
    if branch is None:
        return [], {"status": "fallback", "reason": "slot_unavailable"}
    attempts = record.get("obligation_curation_attempts", [])
    if any(
        item.get("strategy_id") == strategy_id and item.get("cycle") == cycle for item in attempts
    ):
        return [], {"status": "fallback", "reason": "already_attempted"}
    policy = RequestPolicy(**config.get("request_policy", {"enabled": True}))
    arm_cap = bounded_arm_cap(record)
    if arm_cap is not None and (
        config.get("model") != record.get("model")
        or config.get("effort") != record.get("reasoning_effort")
        or policy.output_token_bound > arm_cap
    ):
        return [], {"status": "fallback", "reason": "bounded_arm_curation_policy_unavailable"}
    context = port.context(record, branch, "investigator", cycle)
    if not isinstance(context, EvidenceContext):
        return [], {"status": "fallback", "reason": "context_unavailable"}
    ledger = context.obligation_curation_ledger
    return ledger, prepare_request(
        ledger,
        policy=policy,
        strategy_id=strategy_id,
        cycle=cycle,
        objective=str(record.get("problem", "")),
        question=str(branch.get("current_question", "")),
        active_limit=config["active_limit"],
        model=config["model"],
        effort=config["effort"],
        mode=record["mode"],
        attempts=[item["plan"] for item in attempts if "plan" in item],
        session_id=record["id"],
        policy_version=config.get("version", ATTENTION_VERSION),
    )


def _own_saved_reservation(
    record: dict[str, Any], attempt: dict[str, Any], encoded: bytes, cap: int
) -> bool:
    """Reconcile the unique persisted attempt and reservation before transport."""
    identifier = attempt["request_id"]
    rows = record.get("obligation_curation_attempts", [])
    hard = record.get("hard_budget_ledger")
    if not isinstance(rows, list) or not isinstance(hard, dict):
        return False
    attempts = [
        row for row in rows if isinstance(row, dict) and row.get("request_id") == identifier
    ]
    calls = hard.get("calls")
    if not isinstance(calls, list):
        return False
    reservations = [
        row for row in calls if isinstance(row, dict) and row.get("call_id") == identifier
    ]
    if len(attempts) != 1 or len(reservations) != 1:
        return False
    saved, reserved = attempts[0], reservations[0]
    return (
        saved == attempt
        and saved.get("attempt_status") == "dispatched_unknown"
        and saved.get("request_body_sha256") == sha256(encoded).hexdigest()
        and saved.get("request_body_bytes") == len(encoded)
        and saved.get("request_output_cap") == cap
        and reserved.get("status") == "reserved"
        and reserved.get("purpose") == "obligation_curation"
        and reserved.get("request_body_sha256") == sha256(encoded).hexdigest()
        and reserved.get("request_body_bytes") == len(encoded)
        and reserved.get("input_token_bound") == len(encoded) + INPUT_TOKEN_OVERHEAD_PER_CALL
        and reserved.get("output_token_reservation") == cap
    )


async def service_optional_curation(
    path: str,
    session_id: str,
    strategy_id: str,
    cycle: int,
    state_lock: asyncio.Lock,
    *,
    port: CurationPort,
) -> None:
    """Bounded optional inference before the next Investigator slot."""

    initial = port.read(path, session_id)
    config = initial.get("obligation_attention")
    if not isinstance(config, dict) or cycle < 2:
        return

    policy_version = config.get("version", ATTENTION_VERSION)
    strict = policy_version == ATTENTION_V2

    async def skip(reason: str) -> None:
        async with state_lock:
            latest = port.read(path, session_id)
            _decision(latest, strategy_id, cycle, reason)
            port.save(path, latest)

    if config.get("model_curation_enabled") is not True:
        if strict:
            await skip("disabled")
        return

    hosted = cloud_research.billing_enabled()
    try:
        arm_cap = bounded_arm_cap(initial)
        arm_marker = port.validated_arm(initial, path)
    except (BudgetExceeded, ProjectError):
        await skip("bounded_arm_curation_enforcement_unavailable")
        return
    if arm_cap is not None and (hosted or cloud_workspaces.enabled()):
        await skip("bounded_arm_curation_transport_unavailable")
        return
    if cloud_workspaces.enabled() and not hosted:
        await skip("hosted_accounting_unavailable")
        return
    model, effort = config.get("model"), config.get("effort")
    if not isinstance(model, str) or not isinstance(effort, str):
        await skip("invalid_model_configuration")
        return
    prices = port.model_prices(model)
    ceiling = port.output_ceiling(model)
    if not prices or ceiling is None:
        await skip("unknown_model_liability")
        return
    try:
        validate_pair(model, effort)
        # A meaningful delta must exist before any model preflight.
        async with state_lock:
            record = port.read(path, session_id)
            if port.validated_arm(record, path) != arm_marker:
                raise BudgetExceeded("Bounded arm admission changed")
            _, prepared = _prepare(record, strategy_id, cycle, port)
            if prepared["status"] != "prepared":
                _decision(record, strategy_id, cycle, prepared["reason"])
                port.save(path, record)
                return
        credential = await asyncio.wait_for(port.auth(), timeout=20)
        if arm_marker is not None:
            port.check_arm_credential(arm_marker, credential)
        else:
            discovery = await asyncio.wait_for(models(context=credential), timeout=20)
            if not any(
                item.get("id") == model and item.get("availability") == "available"
                for item in discovery.get("models", [])
            ):
                await skip("model_unavailable")
                return
    except asyncio.CancelledError:
        if not strict:
            raise
        # A cancelled optional discovery task is not a request to stop research.
        # Preserve genuine cancellation of the enclosing scheduler task.
        await skip("cancelled_preflight")
        task = asyncio.current_task()
        if task is not None and task.cancelling():
            raise
        return
    except Exception:  # noqa: BLE001 — optional preflight cannot fail research
        await skip("preflight_unavailable")
        return

    async with port.gate(session_id):
        async with state_lock:
            record = port.read(path, session_id)
            if (
                credential.get("mode") != record.get("mode")
                or not same_binding(credential, credential, identity_hash=record["identity_hash"])
                or port.funding_source(credential) != record.get("funding_source")
                or port.stop_requested(record, path)
                or port.timeout(record) < 2
            ):
                _decision(record, strategy_id, cycle, "connection_or_slot_unavailable")
                port.save(path, record)
                return
            hard = record.get("hard_budget_ledger")
            if isinstance(hard, dict) and (
                max(prices["input"], prices["cache_write"]) > hard["input_price_per_million"]
                or prices["output"] > hard["output_price_per_million"]
            ):
                _decision(record, strategy_id, cycle, "auxiliary_price_exceeds_frozen_rates")
                port.save(path, record)
                return
            try:
                if port.validated_arm(record, path) != arm_marker:
                    raise BudgetExceeded("Bounded arm admission changed")
                if arm_marker is not None:
                    port.check_arm_credential(arm_marker, credential)
                _, plan = _prepare(record, strategy_id, cycle, port)
                if plan["status"] != "prepared":
                    _decision(record, strategy_id, cycle, plan["reason"])
                    port.save(path, record)
                    return
                payload = plan["payload"]
                port.guard(payload, credential.get("token"))
                encoded = port.serialize(payload)
                policy = RequestPolicy(**config.get("request_policy", {"enabled": True}))
                if len(encoded) > policy.maximum_payload_bytes:
                    raise BudgetExceeded("Auxiliary payload limit")
                call_id = plan["request_id"]
                quote = liability(
                    len(encoded),
                    requested_output_bound=plan["requested_output_bound"],
                    provider_output_bound=ceiling,
                    mode=record["mode"],
                    prices=prices,
                )
                actual_cap = None
                if arm_cap is not None:
                    actual_cap = bounded_wire_cap(payload, encoded, ceiling=arm_cap)
                    if (
                        actual_cap != quote.output_bound
                        or actual_cap != plan["requested_output_bound"]
                    ):
                        raise BudgetExceeded("Bounded arm curation reservation differs from wire")
                active = [
                    branch
                    for branch in record["strategy_runs"]
                    if branch.get("status") in {"queued", "running"}
                ]
                check_headroom(
                    FundingHeadroom.capture(record, active_count=len(active)),
                    encoded=encoded,
                    call_id=call_id,
                    quote=quote,
                    hosted=hosted,
                    wave_quote=lambda index, estimated: port.quote_wave(
                        record, active[index], estimated=estimated
                    ),
                )
                attempt = {
                    "request_id": call_id,
                    "strategy_id": strategy_id,
                    "cycle": cycle,
                    "status": "running",
                    "attempt_status": "preparing",
                    "plan": plan,
                    **(
                        {"request_body_bytes": len(encoded)}
                        if strict or arm_cap is not None
                        else {}
                    ),
                    **(
                        {
                            "request_body_sha256": sha256(encoded).hexdigest(),
                            "request_output_cap": actual_cap,
                        }
                        if arm_cap is not None
                        else {}
                    ),
                    "started_at": port.now(),
                    "model": model,
                    "hosted": hosted,
                    "metered_cost": record.get("cost_status") == "available",
                    "funding_provenance": record.get("funding_source"),
                    "funding_identity_hash": record.get("identity_hash"),
                    "transport": credential.get("transport", "direct"),
                    "provider_mode": credential.get("mode"),
                }
                reserve_local(record, attempt, encoded, quote)
            except (
                BudgetExceeded,
                ProjectError,
                ValueError,
                TypeError,
                KeyError,
                AttributeError,
                cloud_research.CloudResearchUnavailable,
            ):
                _decision(record, strategy_id, cycle, "budget_or_context_unavailable")
                port.save(path, record)
                return
            port.save(path, record)
            if hosted:
                try:
                    cloud_research.reserve_call(
                        session_id,
                        call_id,
                        quote.cost_hold,
                        quote.token_hold,
                        maximum_liability_usd=quote.cost_hold,
                    )
                except cloud_research.CloudResearchUnavailable:
                    release_not_dispatched(record, attempt)
                    attempt["reason"] = "hosted_reservation_refused"
                    attempt["finished_at"] = port.now()
                    port.save(path, record)
                    return
            # The persisted fence precedes any provider I/O, including RPC.
            attempt["attempt_status"] = "dispatched_unknown"
            port.save(path, record)

        raw = None
        rejected = False
        transport_invoked = False
        transport_failure = None
        try:
            fresh = await asyncio.wait_for(port.auth(), timeout=20)
            if (
                not same_binding(credential, fresh, identity_hash=record["identity_hash"])
                or port.funding_source(fresh) != attempt["funding_provenance"]
            ):
                transport_failure = "connection_changed"
                return
            # Personal RPC is selected only by the existing dispatch binding;
            # a failed worker request cannot fall back to sponsored transport.
            async with state_lock:
                current = port.read(path, session_id)
                if arm_marker is not None:
                    if actual_cap is None or not _own_saved_reservation(
                        current, attempt, encoded, actual_cap
                    ):
                        transport_failure = "bounded_arm_reservation_changed"
                        return
                    if port.validated_arm(current, path) != arm_marker:
                        transport_failure = "bounded_arm_admission_changed"
                        return
                    port.check_arm_credential(arm_marker, fresh)
                    port.check_arm_wire(current, call_id, encoded, actual_cap)
                elif port.validated_arm(current, path) is not None:
                    transport_failure = "bounded_arm_admission_changed"
                    return
                if _current_slot(current, strategy_id, cycle) is None or port.stop_requested(
                    current, path
                ):
                    transport_failure = "slot_superseded_before_transport"
                    return
            from sigma.provider_managed_legacy import current_native_selection

            native = current_native_selection()
            if current.get("managed_native_execution") is True and native is None:
                transport_failure = "managed_native_authority_missing"
                return
            if native is not None:
                if (
                    native.path != path
                    or native.project_id != current.get("project_id")
                    or (payload.get("model"), payload.get("reasoning", {}).get("effort"))
                    != (native.selected.model, native.selected.effort)
                ):
                    transport_failure = "managed_native_selection_changed"
                    return
                await native.require_session_reservation(fresh, session_id, call_id)
            transport_invoked = True
            raw, rejected = await dispatch(
                fresh,
                payload,
                encoded,
                request_id=call_id,
                timeout=min(60.0, port.timeout(record)),
            )
        except asyncio.CancelledError:
            if not strict:
                raise
            transport_failure = "CancelledError"
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise
            # Optional transport can cancel itself independently of the scheduler.
            # The finally block retains unknown liability after possible dispatch.
        except Exception as exc:  # noqa: BLE001 — optional transport fallback
            transport_failure = type(exc).__name__
        finally:
            async with state_lock:
                latest = port.read(path, session_id)
                if (
                    arm_marker is not None
                    and not transport_invoked
                    and (
                        actual_cap is None
                        or not _own_saved_reservation(latest, attempt, encoded, actual_cap)
                    )
                ):
                    # Do not release an ambiguous or altered reservation. Keep
                    # all existing liabilities and fence new dispatch.
                    ledger = latest.get("hard_budget_ledger")
                    if isinstance(ledger, dict):
                        ledger.setdefault(
                            "strict_integrity_error", "Bounded curation receipt changed"
                        )
                        ledger["blocked_reason"] = ledger["strict_integrity_error"]
                    _decision(latest, strategy_id, cycle, "bounded_arm_reservation_changed")
                    port.save(path, latest)
                else:
                    saved = next(
                        row
                        for row in latest["obligation_curation_attempts"]
                        if row["request_id"] == call_id
                    )
                    usage = port.usage(raw)
                    saved["finished_at"] = port.now()
                    if transport_failure is not None:
                        saved["failure_type"] = transport_failure
                    if not transport_invoked:
                        try:
                            if saved.get("hosted"):
                                cloud_research.mark_call_not_dispatched(session_id, call_id)
                            release_not_dispatched(latest, saved)
                            saved["reason"] = "cancelled_before_transport"
                        except (BudgetExceeded, cloud_research.CloudResearchUnavailable):
                            retain_unknown(latest, saved, now=port.now)
                    elif settle(
                        latest,
                        saved,
                        usage=usage,
                        rejected=rejected,
                        prices=prices,
                        now=port.now,
                        estimate_cost=port.estimate_cost,
                    ):
                        try:
                            if raw is None or raw.get("status") != "completed":
                                raise ValueError("Incomplete administrative response")
                            texts = [
                                part["text"]
                                for item in raw.get("output", [])
                                for part in item.get("content", [])
                                if part.get("type") == "output_text"
                            ]
                            if len(texts) != 1:
                                raise ValueError("Expected a single administrative result")
                            response = json.loads(texts[0])
                            if not isinstance(response, dict):
                                raise TypeError("Expected an administrative object")
                            port.guard(response, credential.get("token"))
                            # Rebuild the actual current scientific ledger, not merely
                            # the captured preflight copy, before accepting the delta.
                            current_branch = _current_slot(latest, strategy_id, cycle)
                            if current_branch is None:
                                raise ValueError("Administrative research slot changed")
                            current = port.context(latest, current_branch, "investigator", cycle)
                            if not isinstance(current, EvidenceContext):
                                raise TypeError("Administrative context unavailable")
                            delta = validate_result(
                                current.obligation_curation_ledger,
                                plan,
                                response,
                                active_limit=config["active_limit"],
                                policy_version=policy_version,
                            )
                            saved.update(
                                {
                                    "status": "completed",
                                    "response": response,
                                    "delta": delta,
                                    "reason": "validated_administrative_result",
                                }
                            )
                        except Exception as exc:  # noqa: BLE001 — invalid proposals never apply
                            saved["validation_failure_type"] = type(exc).__name__
                    _decision(
                        latest,
                        strategy_id,
                        cycle,
                        "cancelled_transport"
                        if strict and transport_failure == "CancelledError"
                        else saved.get("reason", "fallback"),
                    )
                    port.refresh_accounting(latest)
                    port.save(path, latest)
