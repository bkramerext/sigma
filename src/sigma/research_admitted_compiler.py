"""Durable admitted reference compilation, with no legacy transport or replay."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import asdict
from typing import Any, Protocol, runtime_checkable
from uuid import uuid4

import httpx

from sigma import research_reference_compiler as compiler
from sigma import research_sessions as rs
from sigma.inference_adapter import InferenceObservation, ProviderRateLimitError
from sigma.projects import ProjectError, project_write_lock
from sigma.provider_research_auxiliary import ResearchAuxiliaryIntent
from sigma.provider_settlement_proof import ResearchSettlementProof
from sigma.research_auxiliary_ingress import dispatch_auxiliary
from sigma.research_debug_trace import emit as _trace
from sigma.research_role_ingress import VERSION, ResearchRoleRoute

_TERMINAL = {"paused", "stopped", "ended", "completed", "failed"}


class AuxiliaryRoute(Protocol):
    def __call__(
        self, intent: ResearchAuxiliaryIntent, *, verify_checkpoint: Callable[[], None]
    ) -> AbstractAsyncContextManager[ResearchRoleRoute]: ...


SettlementReader = Callable[[ResearchAuxiliaryIntent, dict[str, Any]], bool]


@runtime_checkable
class RegisteredAuxiliaryJobs(Protocol):
    def auxiliary_route(
        self, intent: ResearchAuxiliaryIntent, *, verify_checkpoint: Callable[[], None]
    ) -> AbstractAsyncContextManager[ResearchRoleRoute]: ...

    def auxiliary_settlement(
        self,
        intent: ResearchAuxiliaryIntent,
        *,
        claim_id: str,
        wire_sha256: str,
        family: str,
        model: str,
        effort: str,
    ) -> ResearchSettlementProof | None: ...


def registered_auxiliary_settled(
    jobs: RegisteredAuxiliaryJobs, intent: ResearchAuxiliaryIntent, observation: dict[str, Any]
) -> bool:
    """Join actual closed-task proof to the exact persisted normalized observation."""
    claim_id = observation.get("claim_id")
    wire_sha256 = observation.get("wire_sha256")
    family = observation.get("provider")
    model = observation.get("model")
    effort = observation.get("reasoning_effort")
    if (
        observation.get("attempt_id") != intent.attempt_id
        or observation.get("receipt_state") != "terminal"
        or not isinstance(claim_id, str)
        or not claim_id
        or not isinstance(wire_sha256, str)
        or not wire_sha256
        or not isinstance(family, str)
        or not family
        or not isinstance(model, str)
        or not model
        or not isinstance(effort, str)
        or not effort
    ):
        return False
    proof = jobs.auxiliary_settlement(
        intent,
        claim_id=claim_id,
        wire_sha256=wire_sha256,
        family=family,
        model=model,
        effort=effort,
    )
    usage = observation.get("usage")
    return (
        proof is not None
        and isinstance(usage, dict)
        and (proof.attempt_id, proof.claim_id, proof.wire_sha256)
        == (intent.attempt_id, claim_id, wire_sha256)
        and (proof.family, proof.model, proof.effort) == (family, model, effort)
        and _result_digest(asdict(proof.usage)) == _result_digest(usage)
    )


async def ensure_registered_compilation(
    path: str, session_id: str, *, jobs: RegisteredAuxiliaryJobs
) -> str | None:
    verified: list[str] = []
    accepted = await ensure_admitted_compilation(
        path,
        session_id,
        route=jobs.auxiliary_route,
        settled=lambda intent, observation: registered_auxiliary_settled(jobs, intent, observation),
        on_verified=verified.append,
    )
    return verified[0] if accepted and len(verified) == 1 else None


def _result_digest(result: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _semantic(record: dict[str, Any]) -> tuple[str, str]:
    frozen = record.get("research_method_sources")
    stage = record.get("reference_compilation")
    if (
        not isinstance(frozen, dict)
        or not isinstance(stage, dict)
        or stage.get("version") != compiler.VERSION
        or stage.get("source_sha256") != frozen.get("sha256")
        or rs.methodology_digest(frozen) != frozen.get("sha256")
        or rs.retrieval_readiness_errors(frozen)
    ):
        raise ProjectError("Frozen reference compilation checkpoint changed.")
    text = compiler.compile_input(record)
    digest = hashlib.sha256(
        json.dumps(
            [compiler.VERSION, compiler.INSTRUCTIONS, compiler.SCHEMA, text],
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    return text, digest


def _checkpoint(record: dict[str, Any], intent: ResearchAuxiliaryIntent) -> bool:
    stage = record.get("reference_compilation", {})
    return (
        record.get("inference_admission_version") == VERSION
        and record.get("id") == intent.session_id
        and record.get("project_id") == intent.project_id
        and record.get("project_path") == intent.path
        and stage.get("admitted_attempt_id") == intent.attempt_id
        and stage.get("admitted_task_id") == intent.task_id
        and stage.get("admitted_context_sha256") == intent.context_sha256
        and _semantic(record)[1] == intent.context_sha256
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


def _usage_matches(entry: dict[str, Any], observation: dict[str, Any]) -> bool:
    usage = observation.get("usage")
    return isinstance(usage, dict) and entry.get("token_usage") == {
        "input_tokens": usage.get("input_tokens"),
        "output_tokens": usage.get("output_tokens"),
        "cached_input_tokens": usage.get("cached_input_tokens"),
        "reasoning_tokens": usage.get("reasoning_output_tokens"),
    }


def _failure_message(failure: str, *, proved: bool, http_status: int | None = None) -> str:
    if failure == "provider_rate_limited":
        reason = "The selected provider rate-limited reference compilation (HTTP 429)."
    elif failure == "provider_rejected":
        reason = (
            f"The selected provider rejected reference compilation (HTTP {http_status})."
            if type(http_status) is int and 400 <= http_status <= 599
            else "The selected provider rejected reference compilation."
        )
    elif failure == "deadline":
        reason = "Reference compilation exceeded its request deadline."
    elif failure == "invalid_guidance":
        reason = "Reference compilation returned guidance that failed validation."
    elif failure == "response_not_accepted":
        reason = "Reference compilation returned no acceptable structured response."
    elif failure == "cancelled":
        reason = "Reference compilation was cancelled before acceptance."
    elif failure == "settlement_unknown":
        reason = "Reference compilation did not produce independently verified settlement."
    else:
        reason = (
            "Reference compilation failed before guidance was accepted; the cause is unverified."
        )
    if proved:
        action = (
            "The original attempt is settled, but no guidance was accepted. "
            "This attempt cannot be replayed. Correct the reported issue, then start a new "
            "session with a separately admitted budget."
        )
    else:
        action = (
            "Original delivery or billing is not proved settled. Do not retry or switch providers "
            "to replay this attempt. Ask the administrator to reconcile the original attempt "
            "and its held allowance."
        )
    return f"{reason} {action}"


def _pause(record: dict[str, Any], message: str) -> None:
    record["status"] = "paused"
    record["current_action"] = "Paused · reference compilation"
    record["message"] = message


async def closed_compiler_resume_blocker(
    path: str, session_id: str, *, jobs: RegisteredAuxiliaryJobs
) -> str | None:
    """Read-only refusal for a closed compiler attempt, never launch a worker."""
    from sigma import project_collaboration

    async with rs._session_state_lock(session_id):
        project_collaboration.require_execution_operator(
            path, "session", session_id, "Research session"
        )
        record = rs._read(path, session_id)
        stage = record.get("reference_compilation")
        if not isinstance(stage, dict) or stage.get("status") != "interrupted":
            return None
        if record["status"] not in ("paused", "stopped"):
            raise ProjectError("Reference compilation requires explicit attempt reconciliation.")
        task = rs._tasks.get(session_id)
        if task is not None and not task.done():
            raise ProjectError("Research worker is still releasing resources.")
        entries = stage.get("attempts")
        entry = (
            entries[0]
            if isinstance(entries, list) and len(entries) == 1 and isinstance(entries[0], dict)
            else {}
        )
        observation = entry.get("inference_observation")
        task_id = stage.get("admitted_task_id")
        attempt_id = stage.get("admitted_attempt_id")
        proved = False
        if (
            isinstance(task_id, str)
            and task_id
            and isinstance(attempt_id, str)
            and attempt_id
            and entry.get("attempt_id") == attempt_id
            and entry.get("status") == "interrupted"
            and entry.get("usage_status") == "known"
            and isinstance(observation, dict)
            and _usage_matches(entry, observation)
        ):
            try:
                intent = ResearchAuxiliaryIntent(
                    path,
                    record["project_id"],
                    session_id,
                    task_id,
                    attempt_id,
                    "reference_compiler",
                    _semantic(record)[1],
                )
                proved = _checkpoint(record, intent) and registered_auxiliary_settled(
                    jobs, intent, observation
                )
            except Exception:  # noqa: BLE001 - missing evidence cannot authorize a retry
                proved = False
        latest = rs._read(path, session_id)
        if latest != record:
            raise ProjectError("Saved reference compilation checkpoint changed.")
        return _failure_message(
            entry.get("failure_type", "settlement_unknown"),
            proved=proved,
            http_status=entry.get("provider_http_status"),
        )


async def ensure_admitted_compilation(
    path: str,
    session_id: str,
    *,
    route: AuxiliaryRoute,
    settled: SettlementReader,
    on_verified: Callable[[str], None] | None = None,
) -> bool:
    """One registered compiler slot; uncertain delivery never retries automatically.

    The caller owns the funded worker. Both callbacks are trusted server ports,
    not saved/session/browser settings. Settlement is read only after the
    auxiliary route closes, never inferred from a terminal response alone.
    """
    _trace(path, session_id, "compiler_checked", role="reference_compiler")
    lock = rs._session_state_lock(session_id)
    async with lock:
        replay_observation = None
        closed_attempt = False
        intent: ResearchAuxiliaryIntent | None = None
        with project_write_lock(path):
            record = rs._read(path, session_id)
            if record.get("inference_admission_version") != VERSION:
                raise ProjectError("Reference compilation requires admitted research.")
            if record["status"] in _TERMINAL:
                return False
            stage = record.get("reference_compilation")
            if not isinstance(stage, dict):
                raise ProjectError("Reference compilation checkpoint missing.")
            state = stage.get("status")
            if state in {"disabled", "not_needed"}:
                return True
            text, digest = _semantic(record)
            if state == "completed":
                valid = compiler.validate_result(
                    stage, record["research_method_sources"]["sources"]
                )
                task_id = stage.get("admitted_task_id")
                attempt_id = stage.get("admitted_attempt_id")
                if (
                    not isinstance(task_id, str)
                    or not task_id
                    or not isinstance(attempt_id, str)
                    or not attempt_id
                ):
                    raise ProjectError("Saved reference compilation identity changed.")
                intent = ResearchAuxiliaryIntent(
                    path,
                    record["project_id"],
                    session_id,
                    task_id,
                    attempt_id,
                    "reference_compiler",
                    digest,
                )
                entries = stage.get("attempts")
                if (
                    not _checkpoint(record, intent)
                    or not isinstance(entries, list)
                    or len(entries) != 1
                    or not isinstance(entries[0], dict)
                ):
                    raise ProjectError("Saved reference compilation identity changed.")
                entry = entries[0]
                observation = entry.get("inference_observation")
                # validate_result may normalize a previously compacted guide.
                # Bind all original accepted fields, not the re-normalized copy.
                accepted_fields = {key: stage.get(key) for key in valid}
                if (
                    valid["guidance_sha256"] != stage.get("guidance_sha256")
                    or entry.get("attempt_id") != intent.attempt_id
                    or entry.get("status") != "completed"
                    or entry.get("usage_status") != "known"
                    or entry.get("result_sha256") != _result_digest(accepted_fields)
                    or not isinstance(observation, dict)
                    or observation.get("attempt_id") != intent.attempt_id
                    or observation.get("receipt_state") != "terminal"
                    or not _usage_matches(entry, observation)
                ):
                    raise ProjectError("Saved reference compilation proof changed.")
                replay_observation = observation
            else:
                if state in {"running", "interrupted"} or stage.get("admitted_attempt_id"):
                    # A Resume must not erase the closed attempt or silently dispatch again.
                    entries = stage.get("attempts")
                    entry = (
                        entries[0]
                        if isinstance(entries, list)
                        and len(entries) == 1
                        and isinstance(entries[0], dict)
                        and entries[0].get("attempt_id") == stage.get("admitted_attempt_id")
                        else {}
                    )
                    task_id = stage.get("admitted_task_id")
                    attempt_id = stage.get("admitted_attempt_id")
                    observation = entry.get("inference_observation")
                    if (
                        state == "interrupted"
                        and isinstance(task_id, str)
                        and task_id
                        and isinstance(attempt_id, str)
                        and attempt_id
                        and entry.get("status") == "interrupted"
                        and entry.get("usage_status") == "known"
                        and isinstance(observation, dict)
                        and observation.get("attempt_id") == attempt_id
                        and observation.get("receipt_state") == "terminal"
                        and _usage_matches(entry, observation)
                    ):
                        intent = ResearchAuxiliaryIntent(
                            path,
                            record["project_id"],
                            session_id,
                            task_id,
                            attempt_id,
                            "reference_compiler",
                            digest,
                        )
                        if _checkpoint(record, intent):
                            replay_observation = observation
                            closed_attempt = True
                    if not closed_attempt:
                        _pause(
                            record,
                            _failure_message(
                                entry.get("failure_type", "settlement_unknown"),
                                proved=False,
                                http_status=entry.get("provider_http_status"),
                            ),
                        )
                        rs._save(path, record)
                        return False
                if not closed_attempt:
                    if state != "pending" or stage.get("attempts"):
                        raise ProjectError(
                            "Reference compilation state is not a fresh pending task."
                        )
                    if rs._stop_advisory_requested(record, path):
                        return False
                    if rs._call_timeout_seconds(record) <= 0:
                        _pause(
                            record,
                            "Session deadline expired before reference compilation. "
                            "No compiler attempt was started. Start a new session with "
                            "a new deadline and separately admitted budget.",
                        )
                        rs._save(path, record)
                        return False
                    intent = ResearchAuxiliaryIntent(
                        path,
                        record["project_id"],
                        session_id,
                        "reference-compiler-1",
                        uuid4().hex,
                        "reference_compiler",
                        digest,
                    )
                    stage.update(
                        status="running",
                        admitted_attempt_id=intent.attempt_id,
                        admitted_task_id=intent.task_id,
                        admitted_context_sha256=digest,
                        attempt_number=1,
                        attempt_started_at=rs._now(),
                    )
                    rs._save(path, record)
        assert intent is not None
        _trace(
            path,
            session_id,
            "compiler_intent_ready",
            attempt_id=intent.attempt_id,
            role="reference_compiler",
            status=(
                "interrupted"
                if closed_attempt
                else "completed"
                if replay_observation is not None
                else "pending"
            ),
        )
        if replay_observation is not None:
            # Historical settlement enters the authorization fence. Never read
            # it inside the collaboration write transaction; the proof reader owns its locks.
            try:
                replay_proved = settled(intent, replay_observation)
            except Exception:  # noqa: BLE001 - unavailable proof remains unknown
                replay_proved = False
            if not replay_proved and not closed_attempt:
                raise ProjectError("Saved reference compilation proof changed.")
            with project_write_lock(path):
                latest = rs._read(path, session_id)
                if (
                    latest["status"] != record["status"]
                    or latest.get("reference_compilation") != stage
                    or not _checkpoint(latest, intent)
                    or rs._stop_advisory_requested(latest, path)
                ):
                    raise ProjectError("Saved reference compilation proof changed.")
                if closed_attempt:
                    original_entry = stage["attempts"][0]
                    _pause(
                        latest,
                        _failure_message(
                            original_entry.get("failure_type", "settlement_unknown"),
                            proved=replay_proved,
                            http_status=original_entry.get("provider_http_status"),
                        ),
                    )
                    rs._save(path, latest)
                    return False
                if on_verified is not None:
                    on_verified(_result_digest(latest["reference_compilation"]))
            return True

    def verify_checkpoint() -> None:
        # Registration and each durable claim invoke this inside the project fence.
        saved = rs._read(path, session_id)
        if (
            not _checkpoint(saved, intent)
            or saved["status"] in _TERMINAL
            or saved["reference_compilation"]["status"] != "running"
            or rs._stop_advisory_requested(saved, path)
            or rs._call_timeout_seconds(saved) <= 0
        ):
            raise ProjectError("Reference compilation intent changed before durable claim.")

    observations: list[InferenceObservation] = []
    result = None
    proved = False
    cancelled = False
    failure = None
    binding = None
    output = None
    dispatch_error: BaseException | None = None
    try:
        async with route(intent, verify_checkpoint=verify_checkpoint) as selected:
            binding = selected.binding
            if (binding.project, binding.operation_id, binding.attempt_id) != (
                intent.project_id,
                intent.session_id,
                intent.attempt_id,
            ):
                raise ProjectError("Reference compilation route identity changed.")
            _trace(
                path,
                session_id,
                "compiler_route_ready",
                attempt_id=intent.attempt_id,
                role="reference_compiler",
                family=binding.family,
                model=binding.model,
            )
            output = await dispatch_auxiliary(
                selected,
                instructions=compiler.INSTRUCTIONS,
                input_text=text,
                schema=compiler.SCHEMA,
                schema_name="research_reference_compilation",
                timeout=min(120.0, rs._call_timeout_seconds(record)),
                output_tokens=compiler.OUTPUT_TOKEN_BOUND,
                on_observation=observations.append,
            )
            _trace(
                path,
                session_id,
                "compiler_dispatch_returned",
                attempt_id=intent.attempt_id,
                role="reference_compiler",
                family=binding.family,
                model=binding.model,
            )
    except asyncio.CancelledError as exc:
        dispatch_error = exc
        cancelled = True
        failure = "cancelled"
    except (TimeoutError, httpx.TimeoutException) as exc:
        dispatch_error = exc
        failure = "deadline"
    except ProviderRateLimitError as exc:
        dispatch_error = exc
        failure = "provider_rate_limited"
    except Exception as exc:  # noqa: BLE001 - never expose provider exception text
        dispatch_error = exc
        failure = "not_accepted"

    # Structured parsing can fail *after* the adapter has settled its receipt.
    # Read the independent durable proof after route closure even on that path.
    # Never treat HTTP status or a terminal response alone as settlement.
    event = (
        observations[0] if len(observations) == 1 and observations[0].binding == binding else None
    )
    http_status = event.receipt.http_status if event is not None else None
    if event is not None:
        try:
            proved = settled(intent, _observation(event))
        except Exception:  # noqa: BLE001 - unavailable proof remains unknown
            proved = False
        if not cancelled and type(http_status) is int and 400 <= http_status <= 599:
            failure = "provider_rate_limited" if http_status == 429 else "provider_rejected"
        elif failure == "not_accepted" and proved:
            failure = "response_not_accepted"

    _trace(
        path,
        session_id,
        "compiler_receipt_checked",
        attempt_id=intent.attempt_id,
        role="reference_compiler",
        family=binding.family if binding else None,
        model=binding.model if binding else None,
        receipt_state=event.receipt.state if event else None,
        http_status=http_status,
        status="settled" if proved else "unknown",
        failure=failure,
        error=dispatch_error,
    )
    if failure is None:
        if not proved:
            failure = "settlement_unknown"
        else:
            try:
                sources = record["research_method_sources"]["sources"]
                eligible = compiler.compilation_eligible_sources(sources)
                candidate = compiler.validate_result(output, eligible)
                eligible_ids = {item["id"] for item in eligible}
                candidate["omitted_source_ids"] += [
                    item["id"] for item in sources if item["id"] not in eligible_ids
                ]
                compiler.validate_result(candidate, sources)
                result = candidate
            except ProjectError:
                failure = "invalid_guidance"
            except Exception:  # noqa: BLE001 - fail closed on unexpected validation errors
                failure = "not_accepted"

    async with lock:
        with project_write_lock(path):
            saved = rs._read(path, session_id)
            if not _checkpoint(saved, intent):
                raise ProjectError("Reference compilation checkpoint changed after dispatch.")
            stage = saved["reference_compilation"]
            if stage.get("status") != "running":
                raise ProjectError("Reference compilation attempt already closed.")
            stopped = saved["status"] in _TERMINAL or rs._stop_advisory_requested(saved, path)
            accepted = result is not None and proved and failure is None and not stopped
            entry: dict[str, Any] = {
                "number": 1,
                "attempt_id": intent.attempt_id,
                "started_at": stage["attempt_started_at"],
                "finished_at": rs._now(),
                "status": "completed" if accepted else "interrupted",
                "usage_status": "known" if proved else "unknown",
                "failure_type": None if accepted else failure or "not_accepted",
                "retry_decision": "not_retryable",
            }
            if event is not None:
                entry["inference_observation"] = _observation(event)
                if type(http_status) is int and 100 <= http_status <= 599:
                    entry["provider_http_status"] = http_status
                if proved:
                    usage = event.receipt.usage
                    entry["token_usage"] = {
                        "input_tokens": usage.input_tokens,
                        "output_tokens": usage.output_tokens,
                        "cached_input_tokens": usage.cached_input_tokens,
                        "reasoning_tokens": usage.reasoning_output_tokens,
                    }
            stage["attempts"] = [entry]
            stage["status"] = "completed" if accepted else "interrupted"
            if accepted:
                assert result is not None
                entry["result_sha256"] = _result_digest(result)
                stage.update(result)
            elif not stopped:
                _pause(
                    saved,
                    _failure_message(
                        failure or "not_accepted", proved=proved, http_status=http_status
                    ),
                )
            rs._refresh_token_accounting(saved)
            rs._save(path, saved)
            if accepted and on_verified is not None:
                on_verified(_result_digest(stage))
    _trace(
        path,
        session_id,
        "compiler_final",
        attempt_id=intent.attempt_id,
        role="reference_compiler",
        family=binding.family if binding else None,
        model=binding.model if binding else None,
        receipt_state=event.receipt.state if event else None,
        http_status=http_status,
        status="completed" if accepted else "interrupted",
        failure=failure,
    )
    if cancelled:
        raise asyncio.CancelledError
    return accepted
