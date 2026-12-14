"""Fail-closed admission of a fresh segment from historical research.

A saved result is not authority to resume or settle its original execution.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from sigma.projects import ProjectError
from sigma.research_history_lineage import history_origins, root_project_id

if TYPE_CHECKING:
    from sigma.provider_settlement_proof import OriginalRunProof

_ERROR = "Continuation requires a clean saved research checkpoint."


def _valid_usage(usage: Any, *, observed: bool) -> bool:
    if not isinstance(usage, dict):
        return False
    if observed and usage.get("invalid") is not False:
        return False
    for parent, children in (
        ("input_tokens", ("cached_input_tokens",)),
        ("output_tokens", ("reasoning_output_tokens", "reasoning_tokens")),
    ):
        total = usage.get(parent)
        if type(total) is not int or total < 0:
            return False
        for field in children:
            count = usage.get(field)
            if count is not None and (type(count) is not int or not 0 <= count <= total):
                return False
    return True


def _projected_usage(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "input_tokens": raw.get("input_tokens"),
        "output_tokens": raw.get("output_tokens"),
        "cached_input_tokens": raw.get("cached_input_tokens"),
        "reasoning_tokens": raw.get("reasoning_output_tokens"),
    }


def _clean_attempt(row: Any) -> bool:
    if not isinstance(row, dict):
        return False
    if row.get("status") in ("running", "pending", "queued", "unknown"):
        return False
    if (
        row.get("status") == "interrupted"
        and row.get("attempt_status")
        not in (
            "settled",
            "not_dispatched",
            "provider_rejected",
        )
        and row.get("usage_status") not in ("known", "rejected", "not_dispatched")
    ):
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
    if row.get("token_usage_status") not in (None, "reported", "known"):
        return False
    if row.get("token_usage") is not None and not _valid_usage(row["token_usage"], observed=False):
        return False
    observation = row.get("inference_observation")
    if observation is not None:
        if not isinstance(observation, dict) or observation.get("receipt_state") != "terminal":
            return False
        raw = observation.get("usage")
        if not isinstance(raw, dict) or not _valid_usage(raw, observed=True):
            return False
        saved = row.get("token_usage")
        if isinstance(saved, dict):
            projection = _projected_usage(raw)
            if any(key in saved and saved[key] != value for key, value in projection.items()):
                return False
            if "reasoning_output_tokens" in saved and saved["reasoning_output_tokens"] != raw.get(
                "reasoning_output_tokens"
            ):
                return False
    return True


def require_clean_attempt_history(
    source: dict[str, Any], *, report_workspace_id: str | None = None
) -> OriginalRunProof | None:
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
    if compiler is not None and (
        not _clean_attempt(compiler)
        or compiler.get("status")
        not in ("completed", "fallback", "disabled", "not_needed", "skipped")
        or not isinstance(compiler.get("attempts", []), list)
        or not all(_clean_attempt(row) for row in compiler.get("attempts", []))
    ):
        raise ProjectError(_ERROR)

    # History may supply findings, never the original execution authority.
    # Check current and intermediate identities separately from the root.
    # A local root must prove its own settled attempts; an unreadable ledger
    # is not evidence of absence.
    from sigma.provider_settlement_proof import (
        read_original_job_presence,
        read_original_rekeyed_run_attempts,
        read_original_run_attempts,
    )
    from sigma.research_role_ingress import VERSION

    origins = history_origins(source)
    session_id = source["id"]
    project_id = source.get("project_id")
    key = source.get("idempotency_key")
    if origins:
        root = origins[0]
        for identifier in (session_id, *origins[1:]):
            if read_original_job_presence(session_id=identifier) != "absent":
                raise ProjectError("Continuation source has unresolved original provider evidence.")
        presence = read_original_job_presence(session_id=root)
        if presence == "absent":
            return None
        root_project = root_project_id(source)
        if (
            presence != "present"
            or source.get("inference_admission_version") != VERSION
            or root_project is None
        ):
            raise ProjectError("Continuation source has unresolved original provider evidence.")
        if report_workspace_id is None:
            proof = read_original_rekeyed_run_attempts(session_id=root, project_id=root_project)
        else:
            # Only the reporting caller supplies an authenticated workspace.
            # Continuation proof remains independent of current billing.
            proof = read_original_rekeyed_run_attempts(
                session_id=root, project_id=root_project, required_workspace_id=report_workspace_id
            )
    elif "inference_admission_version" not in source:
        if read_original_job_presence(session_id=session_id) != "absent":
            raise ProjectError("Continuation source has unresolved original provider evidence.")
        return None
    else:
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
    from sigma.provider_job_lifecycle import require_cumulative_input_limit

    require_cumulative_input_limit(
        proof.cumulative_input_limit, source.get("maximum_input_tokens_per_session")
    )

    # Reconcile the domain's original observations with the verified physical
    # settlement, not just the existence of an attempt with the same ID.
    physical = {attempt.attempt_id: attempt for attempt in proof.attempts}
    if len(physical) != len(proof.attempts):
        raise ProjectError(_ERROR)
    required_ids: set[str] = set()

    def require_attempt(
        row: dict[str, Any],
        field: str,
        *,
        auxiliary: tuple[str, str, str] | None = None,
    ) -> None:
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
        attempt = physical.get(identifier)
        if attempt is None or attempt.settlement is None:
            raise ProjectError("Continuation source is missing original provider attempt evidence.")
        settlement = attempt.settlement
        expected_slot = auxiliary if auxiliary is not None else (None, None, None)
        if (
            attempt.auxiliary_purpose,
            attempt.auxiliary_task_id,
            attempt.auxiliary_context_sha256,
        ) != expected_slot:
            raise ProjectError("Continuation source disagrees with original auxiliary identity.")
        if not isinstance(observation, dict):
            raise ProjectError(_ERROR)
        wire = observation.get("wire_sha256", observation.get("request_sha256"))
        if (
            (
                "wire_sha256" in observation
                and "request_sha256" in observation
                and observation["wire_sha256"] != observation["request_sha256"]
            )
            or observation.get("attempt_id") != identifier
            or settlement.attempt_id != identifier
            or observation.get("claim_id") != settlement.claim_id
            or wire != settlement.wire_sha256
            or observation.get("provider") != settlement.family
            or observation.get("model") != settlement.model
            or observation.get("reasoning_effort") != settlement.effort
            or observation.get("funding") != settlement.funding
            or observation.get("usage") != asdict(settlement.usage)
            or row.get("token_usage") != _projected_usage(asdict(settlement.usage))
            or (
                "receipt_digest" in observation
                and observation["receipt_digest"] != settlement.receipt_digest
            )
        ):
            raise ProjectError("Continuation source disagrees with original provider evidence.")
        required_ids.add(identifier)

    from sigma import research_admitted_evidence

    for row in steps + reviews:
        require_attempt(row, "id")
        if (
            research_admitted_evidence.FIELD in row
            and research_admitted_evidence.accepted_evidence(row) is None
        ):
            raise ProjectError("Saved accepted research evidence changed.")
    for row in curation:
        if row.get("attempt_status") == "not_dispatched":
            require_attempt(row, "admitted_attempt_id")
            continue
        from sigma.research_admitted_curation import _digest, _intent

        intent = _intent(source, row)
        if row.get("status") == "completed" and (
            row.get("result_sha256") != _digest([row.get("response"), row.get("delta")])
        ):
            raise ProjectError("Saved curation result changed.")
        require_attempt(
            row,
            "admitted_attempt_id",
            auxiliary=(intent.purpose, intent.task_id, intent.context_sha256),
        )
    if isinstance(compiler, dict):
        entries = compiler.get("attempts", [])
        identifier = compiler.get("admitted_attempt_id")
        if entries or identifier is not None or compiler.get("status") == "completed":
            from sigma import research_reference_compiler
            from sigma.research_admitted_compiler import _result_digest, _semantic

            task_id = compiler.get("admitted_task_id")
            context = compiler.get("admitted_context_sha256")
            if (
                len(entries) != 1
                or not isinstance(identifier, str)
                or entries[0].get("attempt_id") != identifier
                or not isinstance(task_id, str)
                or not isinstance(context, str)
                or _semantic(source)[1] != context
            ):
                raise ProjectError(_ERROR)
            if compiler.get("status") != "completed":
                raise ProjectError(_ERROR)
            valid = research_reference_compiler.validate_result(
                compiler, source["research_method_sources"]["sources"]
            )
            if (
                valid["guidance_sha256"] != compiler.get("guidance_sha256")
                or entries[0].get("status") != "completed"
                or entries[0].get("usage_status") != "known"
                or entries[0].get("result_sha256")
                != _result_digest({key: compiler.get(key) for key in valid})
            ):
                raise ProjectError("Saved reference compilation result changed.")
            require_attempt(
                entries[0],
                "attempt_id",
                auxiliary=("reference_compiler", task_id, context),
            )
    if required_ids != set(physical):
        raise ProjectError("Continuation source is missing original provider attempt evidence.")
    return proof
