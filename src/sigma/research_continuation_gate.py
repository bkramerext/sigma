"""Fail-closed admission of a fresh segment from historical research.

A saved result is not authority to resume or settle its original execution.
"""

from dataclasses import asdict
from typing import Any

from sigma.projects import ProjectError

_ERROR = "Continuation requires a clean saved research checkpoint."


def _clean_attempt(row: Any) -> bool:
    if not isinstance(row, dict):
        return False
    if row.get("status") in ("running", "pending", "queued", "unknown"):
        return False
    if row.get("status") == "interrupted" and row.get("attempt_status") not in (
        "settled",
        "not_dispatched",
        "provider_rejected",
    ) and row.get("usage_status") not in ("known", "rejected", "not_dispatched"):
        return False
    if row.get("attempt_status") not in (
        None,
        "settled",
        "usage_estimated",
        "not_dispatched",
        "provider_rejected",
    ):
        return False
    if row.get("usage_status") not in (None, "known", "rejected", "not_dispatched"):
        return False
    observation = row.get("inference_observation")
    if observation is not None:
        if not isinstance(observation, dict) or observation.get("receipt_state") != "terminal":
            return False
        usage = observation.get("usage")
        if (
            not isinstance(usage, dict)
            or usage.get("invalid") is not False
            or type(usage.get("input_tokens")) is not int
            or usage["input_tokens"] < 0
            or type(usage.get("output_tokens")) is not int
            or usage["output_tokens"] < 0
        ):
            return False
    return True


def _rekeyed_history(source: dict[str, Any]) -> bool:
    origin = source.get("continuation_history_origin")
    if isinstance(origin, dict) and origin.get("kind") == "rekeyed_copy":
        origin_id = origin.get("session_id")
    elif source.get("imported_via_bundle") is True:
        origin_id = source.get("source_session_id")
    else:
        return False
    return isinstance(origin_id, str) and bool(origin_id) and origin_id != source.get("id")


def require_clean_attempt_history(source: dict[str, Any]) -> None:
    """Called only on an authorized, saved source under the project writer fence."""
    steps = source.get("steps", [])
    reviews = source.get("supervisor_reviews", [])
    curation = source.get("obligation_curation_attempts", [])
    if (
        source.get("current_steps")
        or any(
            not isinstance(rows, list) or not all(_clean_attempt(row) for row in rows)
            for rows in (steps, reviews, curation)
        )
        or any(
            row.get("status") not in ("completed", "failed", "interrupted", "skipped")
            for row in reviews
        )
        or any(row.get("status") in ("running", "pending") for row in curation)
    ):
        raise ProjectError(_ERROR)
    compiler = source.get("reference_compilation")
    if compiler is not None:
        if (
            not _clean_attempt(compiler)
            or compiler.get("status")
            not in ("completed", "fallback", "disabled", "not_needed", "skipped")
            or not isinstance(compiler.get("attempts", []), list)
            or not all(_clean_attempt(row) for row in compiler.get("attempts", []))
        ):
            raise ProjectError(_ERROR)

    # Legacy records and server-rekeyed imports are historical material only.
    # Never adopt their original execution identity or infer a new payer.
    if "inference_admission_version" not in source or _rekeyed_history(source):
        return

    from sigma.provider_settlement_proof import read_original_run_attempts
    from sigma.research_role_ingress import VERSION

    session_id = source.get("id")
    project_id = source.get("project_id")
    key = source.get("idempotency_key")
    if (
        source.get("inference_admission_version") != VERSION
        or not isinstance(session_id, str)
        or not isinstance(project_id, str)
        or not isinstance(key, str)
        or not key
    ):
        raise ProjectError(_ERROR)
    proof = read_original_run_attempts(
        project_id=project_id, session_id=session_id, idempotency_key=key
    )
    if proof is None or not proof.clean:
        raise ProjectError("Continuation source has unresolved original provider evidence.")

    # Reconcile the domain's original observations with the verified physical
    # settlement, not just the existence of an attempt with the same ID.
    physical = {attempt.attempt_id: attempt.settlement for attempt in proof.attempts}
    if len(physical) != len(proof.attempts):
        raise ProjectError(_ERROR)
    required_ids: set[str] = set()

    def require_attempt(row: dict[str, Any], field: str) -> None:
        observation = row.get("inference_observation")
        identifier = row.get(field)
        if row.get("attempt_status") == "not_dispatched":
            if observation is not None or (
                identifier is not None
                and (not isinstance(identifier, str) or identifier in physical)
            ):
                raise ProjectError(_ERROR)
            return
        if not isinstance(identifier, str) or not identifier or identifier in required_ids:
            raise ProjectError(_ERROR)
        settlement = physical.get(identifier)
        if settlement is None:
            raise ProjectError("Continuation source is missing original provider attempt evidence.")
        if not isinstance(observation, dict):
            raise ProjectError(_ERROR)
        wire = observation.get("wire_sha256", observation.get("request_sha256"))
        if (
            observation.get("attempt_id") != identifier
            or settlement.attempt_id != identifier
            or observation.get("claim_id") != settlement.claim_id
            or wire != settlement.wire_sha256
            or observation.get("provider") != settlement.family
            or observation.get("model") != settlement.model
            or observation.get("reasoning_effort") != settlement.effort
            or observation.get("funding") != settlement.funding
            or observation.get("usage") != asdict(settlement.usage)
        ):
            raise ProjectError("Continuation source disagrees with original provider evidence.")
        required_ids.add(identifier)

    for rows, field in ((steps, "id"), (reviews, "id"), (curation, "admitted_attempt_id")):
        for row in rows:
            require_attempt(row, field)
    if isinstance(compiler, dict):
        for row in compiler.get("attempts", []):
            require_attempt(row, "attempt_id")
        identifier = compiler.get("admitted_attempt_id")
        if identifier is not None and (
            not isinstance(identifier, str) or identifier not in required_ids
        ):
            raise ProjectError(_ERROR)
    if required_ids != set(physical):
        raise ProjectError("Continuation source is missing original provider attempt evidence.")
