"""Funded administrative curation, with no legacy transport or replay authority."""

from __future__ import annotations

import asyncio
import hashlib
import json
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import asdict
from typing import Any, Protocol, runtime_checkable
from uuid import uuid4

from sigma import research_sessions as rs
from sigma.inference_adapter import InferenceObservation
from sigma.projects import ProjectError, project_write_lock
from sigma.provider_research_auxiliary import ResearchAuxiliaryIntent
from sigma.research_admitted_compiler import (
    RegisteredAuxiliaryJobs,
    registered_auxiliary_settled,
)
from sigma.research_auxiliary_ingress import dispatch_auxiliary
from sigma.research_curation_requests import (
    REGISTERED_TRANSPORT,
    RequestPolicy,
    prepare_registered_request,
    validate_result,
)
from sigma.research_evidence_catalog import EvidenceContext
from sigma.research_obligation_attention import ATTENTION_V2, ATTENTION_VERSION
from sigma.research_role_ingress import VERSION


@runtime_checkable
class RegisteredCurationJobs(RegisteredAuxiliaryJobs, Protocol):
    def auxiliary_headroom(
        self, path: str, record: dict[str, Any], *, required_calls: int
    ) -> bool: ...


def validate_registered_curation(record: dict[str, Any]) -> None:
    """Reject unsupported or legacy auxiliary history before a funded role."""
    config = record.get("obligation_attention")
    if (
        record.get("research_context_version") != 3
        or not isinstance(config, dict)
        or config.get("version") not in {ATTENTION_VERSION, ATTENTION_V2}
        or type(config.get("active_limit")) is not int
        or config["active_limit"] <= 0
        or not isinstance(config.get("request_policy"), dict)
    ):
        raise ProjectError("Invalid registered curation policy.")
    try:
        if not RequestPolicy(**config["request_policy"]).enabled:
            raise ValueError("Curation policy is disabled.")
    except (ValueError, TypeError) as exc:
        raise ProjectError("Invalid registered curation policy.") from exc
    rows = record.get("obligation_curation_attempts", [])
    if not isinstance(rows, list):
        raise ProjectError("Invalid registered curation history.")
    slots = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ProjectError("Invalid registered curation history.")
        intent = _intent(record, row)
        slot = (row.get("strategy_id"), row.get("cycle"))
        if (
            slot in slots
            or row.get("attempt_status")
            not in {"registered_pending", "registered_unknown", "settled"}
            or intent.context_sha256 != row["plan"]["request_id"]
        ):
            raise ProjectError("Invalid registered curation history.")
        slots.add(slot)


# A saved proposal cannot steer a funded role by itself. The role task must
# carry a process-local proof of this exact closed attempt. Never serialize it.
_verified: ContextVar[tuple[str, str, int, str] | None] = ContextVar(
    "registered_curation_proof", default=None
)


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _matching(record: dict[str, Any], strategy_id: str, cycle: int) -> list[dict[str, Any]]:
    return [
        item
        for item in record.get("obligation_curation_attempts", [])
        if isinstance(item, dict)
        and item.get("strategy_id") == strategy_id
        and item.get("cycle") == cycle
    ]


def verified_for_role(record: dict[str, Any], attempt: dict[str, Any]) -> bool:
    proof = _verified.get()
    return proof is not None and proof == (
        record.get("id"),
        attempt.get("strategy_id"),
        attempt.get("cycle"),
        _digest(attempt),
    )


def _prepare(
    record: dict[str, Any], strategy_id: str, cycle: int, *, own_attempt: str | None = None
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    config = record.get("obligation_attention")
    branch = next(
        (row for row in record.get("strategy_runs", []) if row.get("strategy_id") == strategy_id),
        None,
    )
    if (
        record.get("inference_admission_version") != VERSION
        or record.get("status") not in {"queued", "running"}
        or not isinstance(config, dict)
        or config.get("model_curation_enabled") is not True
        or branch is None
        or branch.get("status") not in {"queued", "running"}
        or branch.get("cycle") != cycle - 1
        or branch.get("pending_investigation") is not None
        or branch.get("pending_skeptic") is not None
        or branch.get("protocol_repair_isolation")
        or record.get("turn_limit_stop_requested")
        or cycle > record.get("cycle_limit", 0)
        or (
            rs.adaptive_schedule_enabled(record)
            and rs.adaptive_reopening_pending(branch, "investigator", cycle)
        )
    ):
        return [], {"status": "fallback", "reason": "slot_unavailable"}
    attempts = [
        row
        for row in record.get("obligation_curation_attempts", [])
        if row.get("admitted_attempt_id") != own_attempt or own_attempt is None
    ]
    if any(row.get("strategy_id") == strategy_id and row.get("cycle") == cycle for row in attempts):
        return [], {"status": "fallback", "reason": "already_attempted"}
    context = rs._portfolio_context(record, branch, "investigator", cycle, finalize=False)
    if not isinstance(context, EvidenceContext):
        return [], {"status": "fallback", "reason": "context_unavailable"}
    ledger = context.obligation_curation_ledger
    policy = RequestPolicy(**config.get("request_policy", {}))
    plan = prepare_registered_request(
        ledger,
        policy=policy,
        strategy_id=strategy_id,
        cycle=cycle,
        objective=str(record.get("problem", "")),
        question=str(branch.get("current_question", "")),
        active_limit=config["active_limit"],
        attempts=[row["plan"] for row in attempts if isinstance(row.get("plan"), dict)],
        session_id=record["id"],
        policy_version=config.get("version", ATTENTION_VERSION),
    )
    return ledger, plan


def _intent(record: dict[str, Any], attempt: dict[str, Any]) -> ResearchAuxiliaryIntent:
    request_id = attempt.get("request_id")
    attempt_id = attempt.get("admitted_attempt_id")
    plan = attempt.get("plan")
    if (
        not isinstance(request_id, str)
        or not isinstance(attempt_id, str)
        or not isinstance(plan, dict)
        or plan.get("transport_contract") != REGISTERED_TRANSPORT
        or plan.get("request_id") != request_id
        or plan.get("session_id") != record.get("id")
        or plan.get("strategy_id") != attempt.get("strategy_id")
        or plan.get("cycle") != attempt.get("cycle")
    ):
        raise ProjectError("Registered curation task identity changed.")
    return ResearchAuxiliaryIntent(
        record["project_path"],
        record["project_id"],
        record["id"],
        request_id,
        attempt_id,
        "obligation_curation",
        request_id,
    )


def _observation(event: InferenceObservation) -> dict[str, Any]:
    return {
        "attempt_id": event.binding.attempt_id,
        "claim_id": event.claim_id,
        "provider": event.binding.family,
        "model": event.binding.model,
        "funding": event.binding.funding,
        "connection_id": event.binding.connection_id,
        "reasoning_effort": event.binding.effort,
        "wire_sha256": event.request_sha256,
        "request_bytes": event.request_bytes,
        "receipt_state": event.receipt.state,
        "usage": asdict(event.receipt.usage),
    }


async def service_registered_curation(
    path: str,
    session_id: str,
    strategy_id: str,
    cycle: int,
    state_lock: asyncio.Lock,
    *,
    jobs: RegisteredCurationJobs,
) -> None:
    """One optional investigator task, under the already-owned funded worker.

    The headroom port must be server-owned and account for the next full
    research wave. Actual native admission still owns all physical liability.
    """
    if cycle < 2:
        return
    async with state_lock:
        with project_write_lock(path):
            record = rs._read(path, session_id)
            if rs._stop_advisory_requested(record, path) or rs._call_timeout_seconds(record) < 2:
                return
            if any(
                row.get("status") == "running"
                for collection in ("steps", "supervisor_reviews", "obligation_curation_attempts")
                for row in record.get(collection, [])
            ):
                return
            required_calls = 1 + 2 * sum(
                row.get("status") in {"queued", "running"}
                for row in record.get("strategy_runs", [])
            )
            if record["calls_used"] + required_calls > record["call_limit"]:
                return
        # Adaptive context can read historical settled evidence. Assemble it
        # outside the collaboration writer, then compare the whole snapshot.
        try:
            _, plan = _prepare(record, strategy_id, cycle)
            if plan["status"] != "prepared" or not jobs.auxiliary_headroom(
                path, record, required_calls=required_calls
            ):
                return
        except (ProjectError, ValueError, KeyError, TypeError):
            return
        with project_write_lock(path):
            current = rs._read(path, session_id)
            if current != record:
                return
            attempt = {
                "request_id": plan["request_id"],
                "admitted_attempt_id": uuid4().hex,
                "strategy_id": strategy_id,
                "cycle": cycle,
                "status": "running",
                "attempt_status": "registered_pending",
                "plan": plan,
                "started_at": rs._now(),
            }
            intent = _intent(current, attempt)
            current.setdefault("obligation_curation_attempts", []).append(attempt)
            current["calls_used"] += 1
            rs._save(path, current)
            claim_snapshot = rs._read(path, session_id)

    def verify_checkpoint() -> None:
        # The physical admission fence owns the project lock. No historical
        # settlement/ACL/budget reads may be nested here.
        saved = rs._read(path, session_id)
        matches = _matching(saved, strategy_id, cycle)
        if (
            saved != claim_snapshot
            or matches != [attempt]
            or _intent(saved, attempt) != intent
            or rs._stop_advisory_requested(saved, path)
            or rs._call_timeout_seconds(saved) < 2
        ):
            raise ProjectError("Registered curation checkpoint changed before claim.")

    observations: list[InferenceObservation] = []
    raw = None
    proved = False
    cancelled = False
    try:
        async with jobs.auxiliary_route(intent, verify_checkpoint=verify_checkpoint) as route:
            binding = route.binding
            if (binding.project, binding.operation_id, binding.attempt_id) != (
                intent.project_id,
                intent.session_id,
                intent.attempt_id,
            ):
                raise ProjectError("Registered curation route identity changed.")
            payload = plan["payload"]
            raw = await dispatch_auxiliary(
                route,
                instructions=payload["instructions"],
                input_text=payload["input"],
                schema=payload["schema"],
                schema_name=payload["schema_name"],
                timeout=min(60.0, rs._call_timeout_seconds(record)),
                output_tokens=plan["requested_output_bound"],
                on_observation=observations.append,
            )
        proved = (
            len(observations) == 1
            and observations[0].binding == binding
            and registered_auxiliary_settled(jobs, intent, _observation(observations[0]))
        )
    except asyncio.CancelledError:
        cancelled = True
        raw = None
    except Exception:  # noqa: BLE001 - do not store arbitrary provider errors
        raw = None

    async with state_lock:
        with project_write_lock(path):
            snapshot = rs._read(path, session_id)
        delta = None
        if proved and raw is not None and not cancelled:
            try:
                ledger, current_plan = _prepare(
                    snapshot, strategy_id, cycle, own_attempt=intent.attempt_id
                )
                config = snapshot["obligation_attention"]
                if current_plan == plan:
                    delta = validate_result(
                        ledger,
                        plan,
                        raw,
                        active_limit=config["active_limit"],
                        policy_version=config.get("version", ATTENTION_VERSION),
                    )
            except (ProjectError, ValueError, KeyError, TypeError):
                delta = None
        with project_write_lock(path):
            latest = rs._read(path, session_id)
            rows = _matching(latest, strategy_id, cycle)
            if rows != [attempt] or _intent(latest, attempt) != intent:
                raise ProjectError("Registered curation checkpoint changed after dispatch.")
            if latest != snapshot or rs._stop_advisory_requested(latest, path):
                delta = None
            saved = rows[0]
            saved.update(
                status="completed" if delta is not None else "fallback",
                attempt_status="settled" if proved else "registered_unknown",
                finished_at=rs._now(),
            )
            if len(observations) == 1:
                saved["inference_observation"] = _observation(observations[0])
                if proved:
                    usage = observations[0].receipt.usage
                    saved["token_usage"] = {
                        "input_tokens": usage.input_tokens,
                        "output_tokens": usage.output_tokens,
                        "cached_input_tokens": usage.cached_input_tokens,
                        "reasoning_tokens": usage.reasoning_output_tokens,
                    }
            if delta is not None:
                saved.update(response=raw, delta=delta, result_sha256=_digest([raw, delta]))
            rs._refresh_token_accounting(latest)
            rs._save(path, latest)
    if cancelled:
        raise asyncio.CancelledError


async def verify_saved_curation(
    path: str,
    session_id: str,
    strategy_id: str,
    cycle: int,
    state_lock: asyncio.Lock,
    *,
    jobs: RegisteredAuxiliaryJobs,
) -> tuple[str, str, int, str] | None:
    """Snapshot, read the exact closed proof, and recheck before role projection."""
    async with state_lock:
        with project_write_lock(path):
            record = rs._read(path, session_id)
            rows = _matching(record, strategy_id, cycle)
            if len(rows) != 1 or rows[0].get("status") != "completed":
                return None
            attempt = rows[0]
            intent = _intent(record, attempt)
            observation = attempt.get("inference_observation")
            if (
                attempt.get("attempt_status") != "settled"
                or not isinstance(observation, dict)
                or attempt.get("result_sha256")
                != _digest([attempt.get("response"), attempt.get("delta")])
            ):
                return None
            usage = observation.get("usage")
            if not isinstance(usage, dict) or attempt.get("token_usage") != {
                "input_tokens": usage.get("input_tokens"),
                "output_tokens": usage.get("output_tokens"),
                "cached_input_tokens": usage.get("cached_input_tokens"),
                "reasoning_tokens": usage.get("reasoning_output_tokens"),
            }:
                return None
        if not registered_auxiliary_settled(jobs, intent, observation):
            return None
        with project_write_lock(path):
            latest = rs._read(path, session_id)
            if latest != record or _matching(latest, strategy_id, cycle) != [attempt]:
                return None
            # Restore_delta independently checks the exact current scientific
            # revision and supplied rows at the actual role projection.
            return session_id, strategy_id, cycle, _digest(attempt)


@asynccontextmanager
async def registered_curation_scope(
    path: str,
    session_id: str,
    strategy_id: str,
    role: str,
    cycle: int,
    state_lock: asyncio.Lock,
    *,
    jobs: RegisteredCurationJobs,
):
    """Per-role proof scope; never propagate a result from another branch or cycle."""
    token = _verified.set(None)
    try:
        if role == "investigator":
            await service_registered_curation(
                path, session_id, strategy_id, cycle, state_lock, jobs=jobs
            )
        if role in {"investigator", "skeptic"}:
            proof = await verify_saved_curation(
                path, session_id, strategy_id, cycle, state_lock, jobs=jobs
            )
            _verified.set(proof)
        yield
    finally:
        _verified.reset(token)


def require_current_curation_proof(record: dict[str, Any]) -> None:
    """Pure digest recheck at the existing physical role claim fence."""
    proof = _verified.get()
    if proof is None:
        return
    session_id, strategy_id, cycle, _ = proof
    rows = _matching(record, strategy_id, cycle)
    if record.get("id") != session_id or len(rows) != 1 or not verified_for_role(record, rows[0]):
        raise ProjectError("Registered curation checkpoint changed before role claim.")


def recover_registered_curation(record: dict[str, Any]) -> bool:
    """Close an abandoned domain intent; the registered ledger owns liability."""
    interrupted = False
    for attempt in record.get("obligation_curation_attempts", []):
        if isinstance(attempt, dict) and attempt.get("attempt_status") == "registered_pending":
            attempt.update(
                status="fallback",
                attempt_status="registered_unknown",
                reason="interrupted_registered_curation",
                finished_at=rs._now(),
            )
            interrupted = True
    return interrupted
