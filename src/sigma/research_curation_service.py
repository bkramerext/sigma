"""Optional administrative inference, isolated from scientific role execution.

Initial opt-in transport is explicitly local API-key with a hard session
ledger. Hosted and personal modes retain deterministic attention until their
auxiliary accounting and recovery contracts have separate acceptance tests.
"""

from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from typing import Any

import httpx

from sigma import cloud_research, cloud_workspaces
from sigma.model_catalog import validate_pair
from sigma.openai_connection import models
from sigma.projects import ProjectError
from sigma.research_budget import (
    BudgetExceeded,
    abandon_unknown_curation,
    mark_unknown,
    reserve_before_dispatch,
    settle_after_response,
    settle_rejected,
)
from sigma.research_curation_requests import RequestPolicy, prepare_request, validate_result
from sigma.research_evidence_catalog import EvidenceContext


def _mark_unknown(record: dict[str, Any], attempt: dict[str, Any]) -> None:
    from sigma import research_sessions as sessions

    attempt["status"] = "fallback"
    attempt["attempt_status"] = "unknown"
    attempt["reason"] = "uncertain_delivery_or_usage"
    attempt["finished_at"] = sessions._now()
    ledger = record.get("hard_budget_ledger")
    if isinstance(ledger, dict):
        try:
            prior_blocker = ledger.get("blocked_reason")
            mark_unknown(ledger, call_id=attempt["request_id"])
            if prior_blocker not in {None, "Provider call outcome or usage is unknown"}:
                # mark_unknown records delivery uncertainty; it must not
                # replace an earlier, stronger integrity or usage-bound error.
                ledger["blocked_reason"] = prior_blocker
            else:
                abandon_unknown_curation(ledger, call_id=attempt["request_id"])
        except BudgetExceeded:
            # Never clear unrelated role or integrity blockers.
            if not ledger.get("blocked_reason"):
                ledger["blocked_reason"] = "Saved auxiliary reservation is inconsistent"


def recover_interrupted_curation(record: dict[str, Any]) -> None:
    """Worker recovery never repeats a saved auxiliary request."""
    for attempt in record.get("obligation_curation_attempts", []):
        if isinstance(attempt, dict) and attempt.get("attempt_status") == "dispatched_unknown":
            _mark_unknown(record, attempt)


async def _request(
    encoded: bytes, token: str, timeout: float
) -> tuple[dict[str, Any] | None, bool]:
    """Use the same authenticated Responses endpoint, no transport fallback."""
    async with (
        asyncio.timeout(timeout),
        httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False) as client,
        client.stream(
            "POST",
            "https://api.openai.com/v1/responses",
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
            content=encoded,
        ) as response,
    ):
        if response.status_code in {400, 401, 403, 404, 422, 429}:
            return None, True
        if response.status_code != 200:
            return None, False
        data = bytearray()
        async for chunk in response.aiter_bytes():
            data.extend(chunk)
            if len(data) > 128_000:
                return None, False
        raw = json.loads(data)
        return (raw if isinstance(raw, dict) else None), False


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


async def service_optional_curation(
    path: str, session_id: str, strategy_id: str, cycle: int, state_lock: asyncio.Lock
) -> None:
    """One bounded optional auxiliary call before the next Investigator slot."""
    from sigma import research_sessions as sessions

    initial = sessions._read(path, session_id)
    config = initial.get("obligation_attention")
    if (
        not isinstance(config, dict)
        or config.get("model_curation_enabled") is not True
        or cycle < 2
        or initial.get("mode") != "api_key"
        or not isinstance(initial.get("hard_budget_ledger"), dict)
        or cloud_research.billing_enabled()
        or cloud_workspaces.enabled()
    ):
        return
    model, effort = config.get("model"), config.get("effort")
    if not isinstance(model, str) or not isinstance(effort, str):
        return
    prices = sessions.TOKEN_PRICES_PER_MILLION.get(model)
    if not prices:
        return
    try:
        validate_pair(model, effort)
        credential = await asyncio.wait_for(sessions.auth_context(), timeout=20)
        discovery = await asyncio.wait_for(models(context=credential), timeout=20)
        if not any(
            item.get("id") == model and item.get("availability") == "available"
            for item in discovery.get("models", [])
        ):
            return
    except Exception:  # noqa: BLE001 — optional preflight never blocks research
        return

    async with sessions._portfolio_global_gate(session_id):
        async with state_lock:
            record = sessions._read(path, session_id)
            branch = _current_slot(record, strategy_id, cycle)
            hard = record.get("hard_budget_ledger")
            if (
                branch is None
                or not isinstance(hard, dict)
                or credential.get("mode") != "api_key"
                or credential.get("status") != "connected"
                or not credential.get("token")
                or sessions._digest(credential["identity"]) != record.get("identity_hash")
                or sessions._stop_advisory_requested(record, path)
                or sessions._call_timeout_seconds(record) < 2
            ):
                return
            attempts = record.setdefault("obligation_curation_attempts", [])
            if any(
                item.get("strategy_id") == strategy_id and item.get("cycle") == cycle
                for item in attempts
            ):
                return
            # Preserve at least the next complete research pair per runnable
            # branch. The hard budget still admits every actual role request.
            active = sum(
                item.get("status") in {"queued", "running"} for item in record["strategy_runs"]
            )
            if record["calls_used"] + 1 + 2 * active > record["call_limit"]:
                return
            if (
                max(prices["input"], prices["cache_write"]) > hard["input_price_per_million"]
                or prices["output"] > hard["output_price_per_million"]
            ):
                return
            try:
                context = sessions._portfolio_context(record, branch, "investigator", cycle)
                if not isinstance(context, EvidenceContext):
                    return
                ledger = context.obligation_curation_ledger
                plan = prepare_request(
                    ledger,
                    policy=RequestPolicy(enabled=True),
                    strategy_id=strategy_id,
                    cycle=cycle,
                    objective=str(record.get("problem", "")),
                    question=str(branch.get("current_question", "")),
                    active_limit=config["active_limit"],
                    model=model,
                    effort=effort,
                    mode="api_key",
                    attempts=[item["plan"] for item in attempts if "plan" in item],
                )
                if plan["status"] != "prepared":
                    return
                payload = plan["payload"]
                sessions._assert_safe_role_request(payload, credential["token"])
                encoded = sessions._serialized_role_request(payload)
                if len(encoded) > RequestPolicy().maximum_payload_bytes:
                    return
                hold = len(encoded) + 8192 + plan["requested_output_bound"]
                if int(record.get("tokens_used") or 0) + int(
                    record.get("tokens_reserved") or 0
                ) + hold > int(record.get("total_token_limit") or 0):
                    return
                call_id = plan["request_id"]
                # Preview the auxiliary reservation AND next role request.
                preview = deepcopy(hard)
                reserve_before_dispatch(
                    preview,
                    call_id=call_id,
                    request_body=encoded,
                    output_token_reservation=plan["requested_output_bound"],
                    allow_concurrent=True,
                )
                for index, candidate in enumerate(record["strategy_runs"]):
                    if candidate.get("status") not in {"queued", "running"}:
                        continue
                    next_role = (
                        "skeptic" if candidate.get("pending_investigation") else "investigator"
                    )
                    next_cycle = candidate["cycle"] + int(next_role == "investigator")
                    next_context = sessions._portfolio_context(
                        record, candidate, next_role, next_cycle
                    )
                    next_payload = sessions._role_request_payload(record, next_role, next_context)
                    reserve_before_dispatch(
                        preview,
                        call_id=f"curation-preview-{index}",
                        request_body=sessions._serialized_role_request(next_payload),
                        output_token_reservation=sessions.MODEL_OUTPUT_LIMITS[record["model"]],
                        allow_concurrent=True,
                    )
                reservation = reserve_before_dispatch(
                    hard,
                    call_id=call_id,
                    request_body=encoded,
                    output_token_reservation=plan["requested_output_bound"],
                    allow_concurrent=True,
                )
            except (BudgetExceeded, ProjectError, ValueError, TypeError, KeyError, AttributeError):
                return
            reservation["purpose"] = "obligation_curation"
            attempt = {
                "request_id": call_id,
                "strategy_id": strategy_id,
                "cycle": cycle,
                "status": "running",
                "attempt_status": "dispatched_unknown",
                "plan": plan,
                "started_at": sessions._now(),
                "model": model,
            }
            attempts.append(attempt)
            token_hold = reservation["input_token_bound"] + reservation["output_token_reservation"]
            cost_hold = reservation["cost_bound_usd"]
            record["calls_used"] += 1
            record["tokens_reserved"] = int(record.get("tokens_reserved") or 0) + token_hold
            record["estimated_cost_reserved_usd"] = (
                float(record.get("estimated_cost_reserved_usd") or 0) + cost_hold
            )
            sessions._save(path, record)

        raw = None
        rejected = False
        transport_failure = None
        try:
            fresh = await sessions.auth_context()
            if (
                fresh.get("mode") != credential["mode"]
                or fresh.get("identity") != credential["identity"]
                or fresh.get("token") != credential["token"]
            ):
                # Conservative unknown fence: no replay even after connection change.
                return
            raw, rejected = await _request(
                encoded, credential["token"], min(60.0, sessions._call_timeout_seconds(record))
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — optional transport fallback
            transport_failure = type(exc).__name__
        finally:
            async with state_lock:
                latest = sessions._read(path, session_id)
                saved = next(
                    row
                    for row in latest["obligation_curation_attempts"]
                    if row["request_id"] == call_id
                )
                hard = latest["hard_budget_ledger"]
                usage = sessions._usage(raw)
                saved["finished_at"] = sessions._now()
                if transport_failure is not None:
                    saved["failure_type"] = transport_failure
                if rejected:
                    settle_rejected(hard, call_id=call_id)
                    saved.update(
                        {
                            "status": "fallback",
                            "attempt_status": "rejected",
                            "reason": "provider_rejected",
                        }
                    )
                elif usage is not None:
                    try:
                        settle_after_response(
                            hard,
                            call_id=call_id,
                            input_tokens=int(usage["input_tokens"] or 0),
                            output_tokens=int(usage["output_tokens"] or 0),
                            input_price_per_million=max(prices["input"], prices["cache_write"]),
                            output_price_per_million=prices["output"],
                        )
                    except BudgetExceeded:
                        _mark_unknown(latest, saved)
                    else:
                        saved.update(
                            {
                                "status": "fallback",
                                "attempt_status": "settled",
                                "token_usage": usage,
                                "reason": "invalid_or_stale_response",
                            }
                        )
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
                            sessions._assert_safe_role_request(response, credential["token"])
                            delta = validate_result(
                                ledger, plan, response, active_limit=config["active_limit"]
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
                else:
                    _mark_unknown(latest, saved)
                if saved["attempt_status"] in {"settled", "rejected"}:
                    latest["tokens_reserved"] = max(
                        0, int(latest.get("tokens_reserved") or 0) - token_hold
                    )
                    latest["estimated_cost_reserved_usd"] = max(
                        0.0, float(latest.get("estimated_cost_reserved_usd") or 0) - cost_hold
                    )
                    estimate = sessions._estimate_cost(model, usage) if usage else None
                    if estimate is not None and latest.get("cost_status") == "available":
                        latest["estimated_cost_usd"] = (
                            float(latest.get("estimated_cost_usd") or 0) + estimate
                        )
                sessions._refresh_token_accounting(latest)
                sessions._save(path, latest)
