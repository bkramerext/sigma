"""Explicit B2 ingress for a saved research role; legacy scheduler remains inactive here.

The future scheduler persists the semantic checkpoint before calling this seam.
The admission authority alone owns the physical attempt claim and financial
settlement. No legacy cost reservation, retry, old-provider lookup, or fallback.
"""

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any, Literal

import httpx
import httpx2
from pydantic_ai.exceptions import ModelConnectionError, ModelHTTPError, UnexpectedModelBehavior
from pydantic_ai.messages import ModelRequest

from sigma import research_admitted_evidence as admitted_evidence
from sigma import research_sessions as rs
from sigma.context_optimization import admitted as optimization
from sigma.inference_adapter import (
    AttemptAuthority,
    AttemptReceipt,
    CredentialLease,
    InferenceBinding,
    InferenceObservation,
    Limits,
    UsageObservation,
    WireAdmission,
    dispatch_openai,
    openai_reasoning_payload,
    prepare_openai,
)
from sigma.inference_vertex import VertexCapability, dispatch_vertex_raw
from sigma.projects import ProjectError, inspect_project
from sigma.research_attempt_diagnostics import RoleAttemptDiagnostics

VERSION = 1


@dataclass(frozen=True)
class ResearchRoleRoute:
    """Server-only route; never construct from a browser/imported record."""

    binding: InferenceBinding
    authority: AttemptAuthority
    limits: Limits
    personal_worker: bool = False
    vertex_capability: VertexCapability | None = None
    native_allowance: bool = False


def frozen_optimization_config(record: dict[str, Any]) -> optimization.OptimizationConfig:
    try:
        return optimization.frozen_config(record)
    except ValueError as exc:
        raise ProjectError("Invalid frozen context optimization configuration.") from exc


def _semantic_request(record: dict[str, Any], role: str, context: dict[str, Any]) -> dict[str, Any]:
    """Assemble provider-neutral instructions, exact semantic input and domain schema.

    Do not label this as actual provider wire. The authority separately records
    the exact wire of each new physical attempt. Legacy exact-wire experiments
    must keep their existing execution path. Optional optimization is applied
    separately to the input of each newly admitted attempt.
    """
    if role not in {"investigator", "skeptic"}:
        raise ProjectError("Unknown research role.")
    if rs.rq_bounded_admission.KEY in record:
        raise ProjectError("This research checkpoint requires its existing bounded transport.")
    frozen_optimization_config(record)
    semantic = rs._role_request_payload(record, role, context, semantic_only=True)
    rs._assert_safe_role_request(semantic)
    return semantic


def _checkpoint(role: str, semantic: dict[str, Any]) -> dict[str, Any]:
    # Persist a commitment, not a second copy of user-supplied text before
    # the selected credential has been resolved and checked for exclusion.
    return {
        "version": VERSION,
        "role": role,
        "sha256": hashlib.sha256(rs._serialized_role_request(semantic)).hexdigest(),
    }


def semantic_checkpoint(
    record: dict[str, Any], role: str, context: dict[str, Any]
) -> dict[str, Any]:
    """Commit the reconstructed semantic input without retaining its text."""
    return _checkpoint(role, _semantic_request(record, role, context))


def _contains_secret(value: Any, secret: str) -> bool:
    if isinstance(value, str):
        return secret in value
    if isinstance(value, dict):
        return any(
            _contains_secret(key, secret) or _contains_secret(child, secret)
            for key, child in value.items()
        )
    if isinstance(value, list):
        return any(_contains_secret(child, secret) for child in value)
    return False


@dataclass(frozen=True)
class _RoleAuthority:
    """Check the actual selected lease before forwarding its original claim.

    No separate resolution or replacement lease; the backing authority still
    owns all generation checks, exact-wire admission and durable settlement.
    """

    inner: AttemptAuthority
    semantic: dict[str, Any]
    wire_evidence: list[dict[str, Any]]
    prepared: optimization.AdmittedInput
    peer_lineage: dict[str, Any] | None = None
    diagnostics: RoleAttemptDiagnostics | None = None

    @property
    def gateway_adapter(self):
        return getattr(self.inner, "gateway_adapter", None)

    @property
    def gateway_candidate_efforts(self):
        return getattr(self.inner, "gateway_candidate_efforts", ())

    def _check(self, lease: CredentialLease, body: bytes | None = None) -> None:
        source = json.loads(self.semantic["input"])
        for field in ("token", "access_token"):
            secret = lease.credential.get(field)
            if not isinstance(secret, str) or not secret:
                continue
            if (
                _contains_secret(self.semantic, secret)
                or _contains_secret(source, secret)
                or (body is not None and _contains_secret(json.loads(body), secret))
            ):
                raise ProjectError("Research input contains credential material; nothing was sent.")

    async def resolve(self, binding: InferenceBinding) -> CredentialLease:
        if self.diagnostics is not None:
            self.diagnostics.phase = "credential_resolution"
        lease = await self.inner.resolve(binding)
        self._check(lease)
        if self.diagnostics is not None:
            self.diagnostics.phase = "provider_preparation"
        return lease

    async def before_dispatch(
        self, wire: WireAdmission, lease: CredentialLease, claim_id: str
    ) -> None:
        if self.diagnostics is not None:
            self.diagnostics.phase = "admission"
        self._check(lease, wire.body)
        projection = admitted_evidence.observe_wire(
            wire.body,
            wire.binding.family,
            self.semantic,
            wire.binding.attempt_id,
            prepared=self.prepared,
            peer_lineage=self.peer_lineage,
        )
        await self.inner.before_dispatch(wire, lease, claim_id)
        self.wire_evidence.append(projection)
        if self.diagnostics is not None:
            self.diagnostics.phase = "provider_dispatch"

    async def finish(
        self, binding: InferenceBinding, receipt: AttemptReceipt, claim_id: str
    ) -> None:
        if self.diagnostics is not None:
            self.diagnostics.phase = "settlement"
        await self.inner.finish(binding, receipt, claim_id)
        if self.diagnostics is not None:
            self.diagnostics.phase = "provider_response"


def _usage_status(
    usage: UsageObservation,
) -> Literal["invalid", "unavailable", "partial", "measured"]:
    if usage.invalid:
        return "invalid"
    if usage.input_tokens is not None and usage.output_tokens is not None:
        return "measured"
    if any(
        value is not None
        for value in (
            usage.input_tokens,
            usage.output_tokens,
            usage.cached_input_tokens,
            usage.reasoning_output_tokens,
        )
    ):
        return "partial"
    return "unavailable"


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
    usage: UsageObservation
    usage_status: Literal["invalid", "unavailable", "partial", "measured"]
    provenance: dict[str, Any]
    wire_sha256: str
    transcript_accepted_response_digest: str | None
    observation: InferenceObservation
    context_evidence: dict[str, Any] | None = None


async def dispatch_saved_role(
    path: str,
    role: str,
    context: dict[str, Any],
    route: ResearchRoleRoute,
    *,
    on_observation: Callable[[InferenceObservation], None] | None = None,
    diagnostics: RoleAttemptDiagnostics | None = None,
) -> ResearchRoleResult:
    """Dispatch a newly prepared saved step exactly through its trusted authority.

    Never consult a historical connection or change the saved checkpoint.
    Use the full domain schema and terminal observation; partial output must
    never be accepted as a completed role.
    The scheduler remains responsible for persisting validated domain output.
    """
    diagnostics = diagnostics if diagnostics is not None else RoleAttemptDiagnostics()
    binding = route.binding
    record, step = _saved_step(path, binding, role)
    semantic = _semantic_request(record, role, context)
    checkpoint = _checkpoint(role, semantic)
    if step.get("semantic_checkpoint") != checkpoint:
        raise ProjectError("Research semantic checkpoint changed before dispatch.")
    if binding.family == "vertex" and (route.vertex_capability is None or route.personal_worker):
        raise ProjectError("Vertex research capability is unavailable.")
    if binding.family == "openai" and route.vertex_capability is not None:
        raise ProjectError("Unexpected Vertex research capability.")
    if binding.kind == "chatgpt" and not (route.personal_worker or route.native_allowance):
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
    config = frozen_optimization_config(record)
    diagnostics.phase = "context_optimization"
    prepared_input = await optimization.prepare(semantic["input"], config, binding.model)
    remaining = rs._call_timeout_seconds(record)
    if remaining <= 0:
        raise ProjectError("Research deadline expired before dispatch.")
    limits = replace(limits, timeout_seconds=min(remaining, limits.timeout_seconds))
    observations: list[InferenceObservation] = []

    def observe(event: InferenceObservation) -> None:
        observations.append(event)
        if on_observation is not None:
            on_observation(event)

    wire_evidence: list[dict[str, Any]] = []
    lineage = None
    if record.get("iteration_policy_version") == rs.ADAPTIVE_POLICY_VERSION:
        # The original assembly inventory is out-of-band and not provider text.
        # Compare it with current authorized originals, rather than assigning
        # new lineage to an already prepared context after a concurrent edit.
        snapshot = getattr(context, "omission_metadata", {}).get("peer_retrieval_lineage")
        if not isinstance(snapshot, dict):
            raise ProjectError("Registered adaptive context lineage is unavailable.")
        current = rs.peer_retrieval_lineage(
            record, step["strategy_id"], record.get("artifacts", [])
        )
        lineage = {key: row for key, row in snapshot.items() if current.get(key) == row}
    diagnostics.phase = "provider_preparation"
    authority = _RoleAuthority(
        route.authority, semantic, wire_evidence, prepared_input, lineage, diagnostics
    )
    transcript_digest = None
    try:
        if binding.family == "vertex":
            assert route.vertex_capability is not None
            text = await dispatch_vertex_raw(
                binding,
                capability=route.vertex_capability,
                messages=[ModelRequest.user_text_prompt(prepared_input.text)],
                json_schema=semantic["text"]["format"]["schema"],
                schema_name=semantic["text"]["format"]["name"],
                limits=limits,
                authority=authority,
                system_instruction=semantic["instructions"],
                on_observation=observe,
            )
        else:
            payload = {
                "model": binding.model,
                "store": False,
                "reasoning": openai_reasoning_payload(binding),
                **semantic,
                "input": prepared_input.text,
            }
            if binding.kind in ("chatgpt", "gateway") or route.native_allowance:
                payload["stream"] = True
                payload["input"] = [{"role": "user", "content": payload["input"]}]
            if binding.family == "gateway" or (
                binding.kind != "chatgpt" and not route.native_allowance
            ):
                payload["max_output_tokens"] = limits.output_tokens
            if payload["reasoning"] != openai_reasoning_payload(binding):
                raise ProjectError("Research reasoning mode binding changed.")
            rs._assert_safe_role_request(payload)
            prepared = prepare_openai(
                binding,
                payload,
                limits,
                personal_worker=route.personal_worker,
                native_allowance=route.native_allowance,
            )
            raw = await dispatch_openai(
                prepared, limits=limits, authority=authority, on_observation=observe
            )
            texts = [
                part["text"]
                for item in raw["output"]
                if item.get("type") == "message"
                for part in item["content"]
                if part.get("type") == "output_text" and isinstance(part.get("text"), str)
            ]
            if len(texts) != 1:
                raise ProjectError("Research provider must return exactly one JSON text block.")
            text = texts[0]
            transcript_digest = rs.session_log.transcript_accepted_response_digest(raw, text)
    except (TimeoutError, httpx.TimeoutException, httpx2.TimeoutException):
        raise ProjectError("Research provider timed out; no role was accepted.") from None
    except ModelConnectionError as exc:
        if isinstance(exc.__cause__, (TimeoutError, httpx2.TimeoutException)):
            raise ProjectError("Research provider timed out; no role was accepted.") from None
        raise ProjectError("Research provider connection failed; no role was accepted.") from None
    except ModelHTTPError:
        raise ProjectError(
            "Research provider rejected the request; no role was accepted."
        ) from None
    except (httpx.HTTPError, httpx2.HTTPError):
        raise ProjectError("Research provider connection failed; no role was accepted.") from None
    except UnexpectedModelBehavior:
        raise ProjectError(
            "Research provider returned invalid output; no role was accepted."
        ) from None

    diagnostics.phase = "receipt_validation"
    # Settlement has already occurred. Missing/foreign/ambiguous observation
    # cannot be represented as accepted output or zero cost.
    if (
        len(observations) != 1
        or observations[0].binding != binding
        or observations[0].receipt.state != "terminal"
    ):
        raise ProjectError("Research terminal observation is unavailable.")
    observation = observations[0]
    if len(wire_evidence) != 1 or wire_evidence[0]["wire_sha256"] != observation.request_sha256:
        raise ProjectError("Research accepted wire evidence is unavailable.")
    diagnostics.phase = "checkpoint_validation"
    latest, current_step = _saved_step(path, binding, role)
    if (
        current_step != step
        or semantic_checkpoint(latest, role, context) != checkpoint
        or frozen_optimization_config(latest) != config
    ):
        raise ProjectError("Research semantic checkpoint changed during dispatch.")
    diagnostics.phase = "json_decode"
    try:
        data = json.loads(text)
    except ValueError:
        raise ProjectError("Research provider response was not valid JSON.") from None
    if not isinstance(data, dict):
        raise ProjectError("Research provider JSON must be an object.")
    diagnostics.phase = "domain_validation"
    try:
        output = rs._validate_role_domain_response(
            record, role, context, data, rs._role_schema_model(role, context)
        )
    except Exception as exc:
        diagnostics.domain_failure(exc, semantic["text"]["format"]["schema"])
        raise
    diagnostics.phase = "guidance_validation"
    rs._validate_guidance_acknowledgments(context.get("human_guidance", []), output)
    diagnostics.phase = "complete"
    usage = observation.receipt.usage
    provenance = {
        "provider": binding.family,
        "model": binding.model,
        "reasoning_effort": binding.effort,
        "attempt_id": binding.attempt_id,
    }
    if binding.family == "gateway":
        if (
            not observation.receipt.observed_served_model
            or not observation.receipt.observed_served_effort
        ):
            raise ProjectError("Research gateway provenance lacks its served candidate.")
        provenance["requested_model"] = binding.model
        provenance["model"] = observation.receipt.observed_served_model
        provenance["reasoning_effort"] = observation.receipt.observed_served_effort
    return ResearchRoleResult(
        output=output,
        usage=usage,
        usage_status=_usage_status(usage),
        provenance=provenance,
        wire_sha256=observation.request_sha256,
        transcript_accepted_response_digest=transcript_digest,
        observation=observation,
        context_evidence=wire_evidence[0],
    )
