"""Explicit B2 ingress for a saved research role; legacy scheduler remains inactive here.

The future scheduler persists the semantic checkpoint before calling this seam.
The admission authority alone owns the physical attempt claim and financial
settlement. No legacy cost reservation, retry, old-provider lookup, or fallback.
"""

import hashlib
import json
from dataclasses import dataclass, replace
from typing import Any

from sigma import research_sessions as rs
from sigma.inference_adapter import (
    AttemptAuthority,
    InferenceBinding,
    Limits,
    dispatch_openai,
    prepare_openai,
)
from sigma.projects import ProjectError, inspect_project

VERSION = 1


@dataclass(frozen=True)
class ResearchRoleRoute:
    """Server-only route; never construct from a browser/imported record."""

    binding: InferenceBinding
    authority: AttemptAuthority
    limits: Limits
    personal_worker: bool = False


def semantic_checkpoint(
    record: dict[str, Any], role: str, context: dict[str, Any]
) -> dict[str, Any]:
    """Capture provider-neutral instructions, exact semantic input and domain schema.

    Do not label this as actual provider wire. The authority separately records
    the exact wire of each new physical attempt. Legacy exact-wire experiments
    and optimized representations must keep their existing execution path.
    """
    if role not in {"investigator", "skeptic"}:
        raise ProjectError("Unknown research role.")
    if rs.rq_bounded_admission.KEY in record or "context_optimization_config" in record:
        raise ProjectError("This research checkpoint requires its existing bounded transport.")
    semantic = rs._role_request_payload(record, role, context, semantic_only=True)
    rs._assert_safe_role_request(semantic)
    return {
        "version": VERSION,
        "role": role,
        "sha256": hashlib.sha256(rs._serialized_role_request(semantic)).hexdigest(),
        "semantic": semantic,
    }


def _saved_step(
    path: str, binding: InferenceBinding, role: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    record = rs._read(path, binding.operation_id)
    if (
        record["project_id"] != binding.project
        or inspect_project(path).project.id != binding.project
    ):
        raise ProjectError("Research attempt belongs to another project.")
    if (
        record.get("status") != "running"
        or record.get("inference_admission_version") != VERSION
        or record.get("cloud_sponsored") is True
        or record.get("hard_budget_ledger") is not None
    ):
        raise ProjectError("Research attempt is not exclusively admitted by the new authority.")
    matches = [
        step
        for step in record.get("steps", [])
        if isinstance(step, dict) and step.get("id") == binding.attempt_id
    ]
    if len(matches) != 1:
        raise ProjectError("Research attempt checkpoint is missing or ambiguous.")
    step = matches[0]
    if (
        step.get("status") != "running"
        or step.get("role") != role
        or step.get("inference_admission_version") != VERSION
        or any(
            key in step
            for key in (
                "attempt_status",
                "cost_reserve",
                "token_reservation",
                "provider_input_audit",
                "hard_budget_status",
            )
        )
    ):
        raise ProjectError("Research attempt is not exclusively admitted by the new authority.")
    return record, step


@dataclass(frozen=True)
class ResearchRoleResult:
    """Validated domain output for the scheduler; no credentials or native history."""

    output: dict[str, Any]
    usage: dict[str, int | None] | None
    provenance: dict[str, Any]
    wire_sha256: str
    transcript_accepted_response_digest: str | None


async def dispatch_saved_role(
    path: str,
    role: str,
    context: dict[str, Any],
    route: ResearchRoleRoute,
) -> ResearchRoleResult:
    """Dispatch a newly prepared saved step exactly through its trusted authority.

    Never consult a historical connection or change the saved checkpoint.
    This isolated OpenAI increment precedes Red's exact raw Vertex/observer
    seam. Until that lands, reject Vertex rather than alter the role schema.
    The scheduler remains responsible for persisting validated domain output.
    """
    binding = route.binding
    record, step = _saved_step(path, binding, role)
    checkpoint = semantic_checkpoint(record, role, context)
    if step.get("semantic_checkpoint") != checkpoint:
        raise ProjectError("Research semantic checkpoint changed before dispatch.")
    if binding.family != "openai":
        raise ProjectError(
            "Exact native research role admission is not available for this provider."
        )
    if binding.kind == "chatgpt" and not route.personal_worker:
        raise ProjectError("Direct ChatGPT research inference is not admitted.")
    remaining = rs._call_timeout_seconds(record)
    if remaining <= 0:
        raise ProjectError("Research deadline expired before dispatch.")
    limits = replace(
        route.limits,
        timeout_seconds=min(remaining, route.limits.timeout_seconds),
        max_request_bytes=min(rs._agent_wire_guard_bytes(record), route.limits.max_request_bytes),
        max_response_bytes=min(rs.MAX_RESEARCH_RESPONSE_BYTES, route.limits.max_response_bytes),
    )
    payload = {
        "model": binding.model,
        "store": False,
        "reasoning": {"effort": binding.effort},
        **checkpoint["semantic"],
    }
    if binding.kind == "chatgpt":
        payload["stream"] = True
        payload["input"] = [{"role": "user", "content": payload["input"]}]
    else:
        payload["max_output_tokens"] = limits.output_tokens
    rs._assert_safe_role_request(payload)
    prepared = prepare_openai(binding, payload, limits, personal_worker=route.personal_worker)
    raw = await dispatch_openai(prepared, limits=limits, authority=route.authority)

    # The authority has already settled the physical attempt, even if the
    # local checkpoint changed or domain acceptance subsequently fails.
    latest, current_step = _saved_step(path, binding, role)
    if current_step != step or semantic_checkpoint(latest, role, context) != checkpoint:
        raise ProjectError("Research semantic checkpoint changed during dispatch.")
    texts = [
        part["text"]
        for item in raw["output"]
        if item.get("type") == "message"
        for part in item["content"]
        if part.get("type") == "output_text" and isinstance(part.get("text"), str)
    ]
    if len(texts) != 1:
        raise ProjectError("Research provider must return exactly one JSON text block.")
    try:
        data = json.loads(texts[0])
    except ValueError:
        raise ProjectError("Research provider response was not valid JSON.") from None
    if not isinstance(data, dict):
        raise ProjectError("Research provider JSON must be an object.")
    output = rs._validate_role_domain_response(
        record, role, context, data, rs._role_schema_model(role, context)
    )
    rs._validate_guidance_acknowledgments(context.get("human_guidance", []), output)
    return ResearchRoleResult(
        output=output,
        usage=rs._usage(raw),
        provenance={
            "provider": binding.family,
            "model": binding.model,
            "reasoning_effort": binding.effort,
            "attempt_id": binding.attempt_id,
        },
        wire_sha256=prepared.admission.body_sha256,
        transcript_accepted_response_digest=rs.session_log.transcript_accepted_response_digest(
            raw, texts[0]
        ),
    )
