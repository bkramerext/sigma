"""Explicit, provider-bound inference; no ambient credential or fallback selection.

B4 owns durable admission, routing and accounting. This module prepares exact
legacy wire and reports each actual physical attempt to that authority.
No domain callers activate this adapter yet.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any, Literal, Protocol
from uuid import uuid4

import httpx

from sigma import model_dispatch
from sigma.plan_stream import completed, failure
from sigma.projects import ProjectError
from sigma.reasoning_modes import assert_effective_reasoning_mode, available_reasoning_modes

Family = Literal["openai", "vertex", "gateway"]
Kind = Literal["chatgpt", "chatgpt_sponsored", "gemini", "api_key", "gateway"]
Funding = Literal["personal", "sponsored", "google_project", "api_key"]
OpenAIMode = Literal["chatgpt", "api_key"]


@dataclass(frozen=True)
class InferenceBinding:
    """Trusted server-resolved snapshot; not an HTTP request DTO."""

    owner: str
    project: str
    operation_id: str
    attempt_id: str
    connection_id: str
    family: Family
    kind: Kind
    funding: Funding
    inference_principal: str
    billing_project: str | None
    location: str | None
    authorization_generation: str
    model: str
    effort: str
    # Explicit only for the sponsored route, whose funding identity alone
    # cannot distinguish the designated plan from operator API billing.
    openai_mode: OpenAIMode | None = None
    reasoning_mode: Literal["standard", "pro"] = "standard"
    # Nonempty only for a reviewed gateway routing intent. The requested
    # identifier stays in model; default and candidates are immutable evidence.
    candidate_models: tuple[str, ...] = ()
    default_candidate_model: str | None = None

    def __post_init__(self) -> None:
        for value in (
            self.owner,
            self.project,
            self.operation_id,
            self.attempt_id,
            self.connection_id,
            self.inference_principal,
            self.authorization_generation,
            self.model,
            self.effort,
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("Incomplete inference binding")
        if self.family == "gateway":
            if (
                self.kind != "gateway"
                or self.funding != "api_key"
                or self.billing_project is not None
                or self.location is not None
                or self.openai_mode is not None
                or self.reasoning_mode != "standard"
            ):
                raise ValueError("Invalid gateway binding")
        elif self.family == "vertex":
            if (
                self.kind != "gemini"
                or self.funding != "google_project"
                or not self.billing_project
                or not self.location
            ):
                raise ValueError("Incomplete Vertex binding")
        elif (
            self.family != "openai"
            or (self.kind, self.funding)
            not in {
                ("chatgpt", "personal"),
                ("chatgpt_sponsored", "sponsored"),
                ("api_key", "api_key"),
            }
            or self.billing_project is not None
            or self.location is not None
        ):
            raise ValueError("Invalid OpenAI binding")
        if self.openai_mode is not None and (
            self.kind != "chatgpt_sponsored" or self.openai_mode not in {"chatgpt", "api_key"}
        ):
            raise ValueError("Invalid explicit sponsored transport mode")
        if self.reasoning_mode not in ("standard", "pro"):
            raise ValueError("Invalid reasoning mode.")
        if self.reasoning_mode == "pro" and (
            self.family != "openai"
            or (self.kind == "chatgpt_sponsored" and self.openai_mode != "api_key")
            or "pro"
            not in available_reasoning_modes(
                family=self.family,
                model=self.model,
                transport_mode=self.effective_openai_mode(),
                model_access_verified=True,
            )
        ):
            # The legacy implicit sponsored transport is not proof of Pro.
            # Live selection and credential fences must separately verify access.
            raise ValueError("Pro reasoning requires a reviewed API-key Responses transport.")

        # Historical bindings must not acquire gateway routing authority. JSON
        # persistence rehydrates tuples as lists; restore the immutable shape.
        candidates = self.candidate_models
        if not isinstance(candidates, (tuple, list)):
            raise TypeError("Invalid candidate model evidence")
        if any(
            not isinstance(model, str) or not model or model.strip() != model
            for model in candidates
        ):
            raise ValueError("Invalid candidate model identity")
        candidates = tuple(candidates)
        if (
            len(set(candidates)) != len(candidates)
            or (bool(candidates) != (self.default_candidate_model is not None))
            or (candidates and self.default_candidate_model not in candidates)
            or (candidates and self.family != "gateway")
        ):
            raise ValueError("Invalid gateway candidate model set")
        object.__setattr__(self, "candidate_models", candidates)

    def permits_served_model(self, observed: object) -> bool:
        """Exact model identity, never vendor-prefix or mutable catalog matching."""
        return isinstance(observed, str) and (
            observed in self.candidate_models if self.candidate_models else observed == self.model
        )

    def effective_openai_mode(self) -> OpenAIMode:
        if self.family != "openai":
            raise ValueError("Not an OpenAI binding")
        if self.openai_mode is not None:
            return self.openai_mode
        return "chatgpt" if self.kind == "chatgpt" else "api_key"

    def native_scope(self) -> tuple[str | None, ...]:
        legacy = (
            self.owner,
            self.project,
            self.operation_id,
            self.connection_id,
            self.family,
            self.kind,
            self.funding,
            self.inference_principal,
            self.billing_project,
            self.location,
            self.authorization_generation,
            self.model,
        )
        # Native state is ephemeral. Keep the original scope for old bindings;
        # an explicit sponsored transport always creates a fresh scope.
        scope = legacy if self.openai_mode is None else (*legacy, self.openai_mode)
        return (*scope, "reasoning-mode:pro") if self.reasoning_mode == "pro" else scope


@dataclass(frozen=True)
class UsageObservation:
    """None means absent/invalid, not zero; child buckets are inclusive."""

    input_tokens: int | None
    output_tokens: int | None
    cached_input_tokens: int | None
    reasoning_output_tokens: int | None
    invalid: bool = False
    # A disjoint child bucket of input_tokens; absent is not a claim of zero.
    cache_write_input_tokens: int | None = None


def _count(data: Mapping[str, Any], key: str) -> int | None:
    value = data.get(key)
    return value if type(value) is int and value >= 0 else None


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _subset(child: int | None, parent: int | None) -> int | None:
    return child if child is not None and parent is not None and child <= parent else None


def _invalid_count(data: Mapping[str, Any], key: str) -> bool:
    return key in data and _count(data, key) is None


def openai_usage(raw: Mapping[str, Any]) -> UsageObservation:
    usage = _mapping(raw.get("usage"))
    incoming = _count(usage, "input_tokens")
    outgoing = _count(usage, "output_tokens")
    input_details = _mapping(usage.get("input_tokens_details"))
    output_details = _mapping(usage.get("output_tokens_details"))
    cached = _count(input_details, "cached_tokens")
    reasoning = _count(output_details, "reasoning_tokens")
    invalid = (
        any(_invalid_count(usage, key) for key in ("input_tokens", "output_tokens"))
        or _invalid_count(input_details, "cached_tokens")
        or _invalid_count(output_details, "reasoning_tokens")
        or (cached is not None and incoming is not None and cached > incoming)
        or (reasoning is not None and outgoing is not None and reasoning > outgoing)
        or ("usage" in raw and not isinstance(raw["usage"], Mapping))
        or any(
            key in usage and not isinstance(usage[key], Mapping)
            for key in ("input_tokens_details", "output_tokens_details")
        )
    )
    return UsageObservation(
        incoming, outgoing, _subset(cached, incoming), _subset(reasoning, outgoing), invalid
    )


def vertex_usage(raw: Mapping[str, Any]) -> UsageObservation:
    usage = _mapping(raw.get("usageMetadata"))
    incoming = _count(usage, "promptTokenCount")
    candidates = _count(usage, "candidatesTokenCount")
    reasoning = _count(usage, "thoughtsTokenCount")
    cached = _count(usage, "cachedContentTokenCount")
    outgoing = candidates + reasoning if candidates is not None and reasoning is not None else None
    total = _count(usage, "totalTokenCount")
    tool_tokens = _count(usage, "toolUsePromptTokenCount")
    tool_details = usage.get("toolUsePromptTokensDetails", [])
    cache_details = usage.get("cacheTokensDetails", [])
    # If a breakdown is provided, it must agree with the aggregate. Positive
    # details without an aggregate are insufficient for an exact cache count.
    cache_detail_counts = (
        [
            _count(detail, "tokenCount") if isinstance(detail, Mapping) else None
            for detail in cache_details
        ]
        if isinstance(cache_details, list)
        else [None]
    )
    invalid_cache_details = any(count is None for count in cache_detail_counts)
    if cache_detail_counts and not invalid_cache_details:
        detail_total = sum(count for count in cache_detail_counts if count is not None)
        invalid_cache_details = detail_total != (cached if cached is not None else 0)
    # Vertex's documented total includes prompt, candidate, thought and
    # tool-result input tokens. Our reviewed wire admits no tools. A complete
    # total can establish inclusive output even when one output child is
    # omitted; do not invent a reasoning child count.
    if (
        outgoing is None
        and incoming is not None
        and total is not None
        and (candidates is not None or reasoning is not None)
        and tool_tokens in (None, 0)
        and not tool_details
        and total >= incoming
    ):
        outgoing = total - incoming
    invalid = (
        any(
            _invalid_count(usage, key)
            for key in (
                "promptTokenCount",
                "candidatesTokenCount",
                "thoughtsTokenCount",
                "cachedContentTokenCount",
                "totalTokenCount",
                "toolUsePromptTokenCount",
            )
        )
        or (cached is not None and incoming is not None and cached > incoming)
        or ("usageMetadata" in raw and not isinstance(raw["usageMetadata"], Mapping))
        # Tool input is outside the reviewed ordinary text tariff.
        or tool_tokens not in (None, 0)
        or not isinstance(tool_details, list)
        or bool(tool_details)
        or (total is not None and incoming is not None and total < incoming)
        or (candidates is not None and outgoing is not None and candidates > outgoing)
        or (reasoning is not None and outgoing is not None and reasoning > outgoing)
        or invalid_cache_details
        # The reviewed tariff covers ordinary on-demand requests only.
        or (
            "trafficType" in usage
            and usage["trafficType"] not in ("ON_DEMAND", "TRAFFIC_TYPE_UNSPECIFIED")
        )
    )
    if (
        total is not None
        and incoming is not None
        and outgoing is not None
        and total != incoming + outgoing
    ):
        invalid = True
    return UsageObservation(
        incoming, outgoing, _subset(cached, incoming), _subset(reasoning, outgoing), invalid
    )


UNKNOWN_USAGE = UsageObservation(None, None, None, None)


@dataclass(frozen=True)
class WireAdmission:
    binding: InferenceBinding
    body_sha256: str
    body_bytes: int
    output_limit: int
    # Retain bytes for audited hash/reservation and send exactly those bytes.
    body: bytes = field(repr=False)


@dataclass(frozen=True)
class AttemptReceipt:
    # Terminal response or uncertain dispatched outcome. A status error is not
    # universal proof that no charge occurred.
    state: Literal["terminal", "unknown"]
    usage: UsageObservation = UNKNOWN_USAGE
    http_status: int | None = None
    # Authenticated physical response evidence, not the requested binding.
    # Absent for legacy/Standard, unverified and uncertain attempts.
    observed_effective_mode: Literal["pro"] | None = None
    # Exact authenticated gateway evidence, not the requested intent. Effort
    # may be unreported. Legacy receipts omit these fields from their digest.
    observed_served_model: str | None = None
    observed_served_effort: str | None = None


@dataclass(frozen=True, repr=False)
class InferenceObservation:
    """Credential-free attempt metadata, never accepted domain output.

    Response content is explicitly unavailable: arbitrary provider bodies may
    echo secrets or sensitive context. Domain output is returned separately.
    """

    binding: InferenceBinding
    claim_id: str
    request_sha256: str
    request_bytes: int
    receipt: AttemptReceipt
    terminal_reason: str | None
    provider_request_id: str | None
    retry_after_seconds: float | None = None
    response_bytes: bytes | None = field(default=None, repr=False)


class ProviderRateLimitError(ProjectError):
    """An actual HTTP 429 from the admitted provider, not a guessed quota."""

    def __init__(self, provider: str, retry_after_seconds: float | None) -> None:
        super().__init__("The selected provider returned HTTP 429 (rate limited).")
        self.provider = provider
        self.retry_after_seconds = retry_after_seconds

    def availability(self) -> dict[str, str | float]:
        result: dict[str, str | float] = {
            "provider": self.provider,
            "code": "provider_rate_limit",
            "scope": "provider",
            "message": str(self),
        }
        if self.retry_after_seconds is not None:
            result["retry_after_seconds"] = self.retry_after_seconds
        return result


class IncompleteInference(ProjectError):
    """Proven incomplete terminal; never a successful domain result."""

    def __init__(self, family: Family, reason: str, partial_text: str) -> None:
        super().__init__("Provider returned incomplete output; no result was accepted.")
        self.family = family
        self.reason = reason
        self.partial_text = partial_text


def _safe_id(value: object) -> str | None:
    return (
        value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", value) else None
    )


def _emit_observation(
    callback: Callable[[InferenceObservation], None] | None,
    wire: WireAdmission,
    claim_id: str,
    receipt: AttemptReceipt,
    reason: str | None,
    provider_request_id: str | None,
    retry_after_seconds: float | None = None,
) -> None:
    # Durable settlement is authoritative; this synchronous diagnostic hook
    # must not replace a provider error or cancellation with a callback error.
    if callback is not None:
        try:
            callback(
                InferenceObservation(
                    wire.binding,
                    claim_id,
                    wire.body_sha256,
                    wire.body_bytes,
                    receipt,
                    reason,
                    _safe_id(provider_request_id),
                    retry_after_seconds,
                )
            )
        except (Exception, asyncio.CancelledError):  # noqa: BLE001 - isolate diagnostic callback failures
            logging.getLogger(__name__).warning("Inference observation callback failed.")


def _safe_retry_after(value: object) -> float | None:
    if not isinstance(value, str) or len(value) > 32:
        return None
    try:
        seconds = float(value)
    except ValueError:
        return None
    return seconds if math.isfinite(seconds) and 0 <= seconds <= 3600 else None


def _assert_credential_absent(body: bytes, secret: str) -> None:
    """Exclude the actual selected credential from exact JSON wire and decoded strings."""
    if not secret:
        return
    message = "Selected inference credential is present in request content."
    if secret.encode() in body:
        raise ProjectError(message)
    pending: list[Any] = [json.loads(body)]
    while pending:
        value = pending.pop()
        if isinstance(value, str):
            if secret in value:
                raise ProjectError(message)
        elif isinstance(value, dict):
            pending.extend(value.keys())
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)


def _partial_openai_text(raw: Mapping[str, Any], limit: int) -> str:
    output = raw.get("output")
    if not isinstance(output, list):
        return ""
    chunks = []
    for item in output:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        content = item.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if (
                isinstance(part, dict)
                and part.get("type") == "output_text"
                and isinstance(part.get("text"), str)
            ):
                chunks.append(part["text"])
    text = "".join(chunks)
    if len(text.encode()) > limit:
        raise ProjectError("Partial response exceeds configured limit.")
    return text


@dataclass(frozen=True, repr=False)
class CredentialLease:
    """Ephemeral authority-issued credential; never a persisted request field."""

    binding: InferenceBinding
    credential: Mapping[str, Any] = field(repr=False)

    def __post_init__(self) -> None:
        snapshot = dict(self.credential)
        if any(
            type(value) not in (str, bool, int, float, type(None)) for value in snapshot.values()
        ):
            raise ValueError("Credential lease must contain only immutable scalar values")
        object.__setattr__(self, "credential", MappingProxyType(snapshot))


class AttemptAuthority(Protocol):
    async def resolve(self, binding: InferenceBinding) -> CredentialLease:
        """Resolve a fresh exact credential; does not reserve or authorize I/O."""
        ...

    async def before_dispatch(
        self, wire: WireAdmission, lease: CredentialLease, claim_id: str
    ) -> None:
        """Atomically verify lease/generation, reserve and record one dispatch intent.

        This is the revocation/dispatch linearization point. Duplicate attempt
        IDs or stale/rebound leases fail closed. Persist claim_id with the intent.
        A later revoke cannot undo a
        previously admitted dispatch. No provider I/O occurs in this method.
        """

    async def finish(
        self, binding: InferenceBinding, receipt: AttemptReceipt, claim_id: str
    ) -> None:
        """Idempotently reconcile; absent reservation is a no-op, foreign is denied.

        Must preserve durable unknown liability on cancellation/process loss.\n        An unknown receipt cannot overwrite a previously settled terminal receipt.
        Only the matching durable claim may mutate its attempt; a competing or
        rejected invocation's claim must be a no-op.
        """


async def _finish(
    authority: AttemptAuthority, binding: InferenceBinding, receipt: AttemptReceipt, claim_id: str
) -> None:
    # Independent bounded reconciliation; the durable intent remains the
    # recovery source if this task is interrupted or the process disappears.
    async def settle() -> None:
        async with asyncio.timeout(30):
            await authority.finish(binding, receipt, claim_id)

    task = asyncio.create_task(settle())
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        # Do not cancel durable settlement on a second caller cancellation.
        # Retrieve a later exception to avoid an unobserved task warning.
        task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        raise


async def _lease(authority: AttemptAuthority, binding: InferenceBinding) -> CredentialLease:
    lease = await authority.resolve(binding)
    if not isinstance(lease, CredentialLease) or lease.binding != binding:
        raise ProjectError("Inference credential binding changed.")
    return lease


@dataclass(frozen=True)
class Limits:
    timeout_seconds: float
    max_request_bytes: int
    max_response_bytes: int
    output_tokens: int

    def __post_init__(self) -> None:
        if not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueError("Invalid inference timeout")
        if any(
            type(value) is not int or value <= 0
            for value in (self.max_request_bytes, self.max_response_bytes, self.output_tokens)
        ):
            raise ValueError("Invalid inference bounds")


def admit_wire(binding: InferenceBinding, body: bytes, limits: Limits) -> WireAdmission:
    if len(body) > limits.max_request_bytes:
        raise ProjectError("Inference request exceeds configured limit.")
    return WireAdmission(
        binding, hashlib.sha256(body).hexdigest(), len(body), limits.output_tokens, body
    )


@dataclass(frozen=True)
class PreparedOpenAI:
    admission: WireAdmission
    stream: bool
    personal_worker: bool
    native_allowance: bool = False


def openai_reasoning_payload(binding: InferenceBinding) -> dict[str, str]:
    """Construct reasoning options from the frozen binding, not ambient settings.

    This is a wire builder, not an entitlement grant. The binding constructor
    and the live admission authority enforce Pro capability and selection.
    Legacy Standard keeps exactly its historical effort-only representation.
    """
    if binding.family not in ("openai", "gateway"):
        raise ProjectError("Not an OpenAI-compatible reasoning binding.")
    return {
        "effort": binding.effort,
        **({"mode": "pro"} if binding.reasoning_mode == "pro" else {}),
    }


def prepare_openai(
    binding: InferenceBinding,
    payload: Mapping[str, Any],
    limits: Limits,
    *,
    personal_worker: bool = False,
    native_allowance: bool = False,
) -> PreparedOpenAI:
    """Freeze the same HTTPX JSON encoding as the historical strict path."""
    if binding.family == "gateway":
        if (
            binding.kind != "gateway"
            or binding.funding != "api_key"
            or personal_worker
            or native_allowance
            or payload.get("model") != binding.model
            or payload.get("reasoning") != {"effort": binding.effort}
            or ("store" in payload and payload.get("store") is not False)
            or type(payload.get("max_output_tokens")) is not int
            or not 0 < payload["max_output_tokens"] <= limits.output_tokens
            or payload.get("stream") is not True
        ):
            raise ProjectError("Invalid registered gateway request.")
        body = httpx.Request(
            "POST", "https://registered-gateway.invalid/responses", json=dict(payload)
        ).content
        return PreparedOpenAI(admit_wire(binding, body, limits), True, False)
    if binding.family != "openai" or payload.get("model") != binding.model:
        raise ProjectError("Inference model binding changed.")
    reasoning = _mapping(payload.get("reasoning"))
    if reasoning.get("effort") != binding.effort:
        raise ProjectError("Inference thinking binding changed.")
    if (binding.reasoning_mode == "pro" and reasoning.get("mode") != "pro") or (
        "mode" in reasoning and reasoning.get("mode") != binding.reasoning_mode
    ):
        raise ProjectError("Inference reasoning mode binding changed.")
    if payload.get("store") is not False:
        raise ProjectError("Unexpected provider storage policy.")
    if personal_worker and binding.kind != "chatgpt":
        raise ProjectError("Invalid Personal worker binding.")
    cap = payload.get("max_output_tokens")
    if native_allowance:
        if (
            cap is not None
            or personal_worker
            or binding.effective_openai_mode() != "chatgpt"
            or payload.get("stream") is not True
        ):
            raise ProjectError("Invalid native allowance transport.")
        body = httpx.Request("POST", "https://api.openai.com/v1/responses", json=payload).content
        # output_limit is the allowance estimate here, not an asserted upstream cap.
        return PreparedOpenAI(admit_wire(binding, body, limits), True, False, True)
    if cap is None:
        # A bounded RPC body/reply is not an upstream token ceiling. The
        # historical uncapped Personal request is not a hard-reservation route.
        raise ProjectError("Missing provider output bound.")
    if type(cap) is not int or cap <= 0 or cap > limits.output_tokens:
        raise ProjectError("Invalid provider output bound.")
    if "stream" in payload and type(payload["stream"]) is not bool:
        raise ProjectError("Invalid stream policy.")
    # The reviewed direct plan wire is SSE. Historical uncapped requests
    # remain on their legacy route; never silently insert a cap or change
    # billing to satisfy a hard-reservation attempt.
    if binding.effective_openai_mode() == "chatgpt" and payload.get("stream") is not True:
        raise ProjectError("ChatGPT-plan inference requires bounded streaming.")
    body = httpx.Request("POST", "https://api.openai.com/v1/responses", json=payload).content
    return PreparedOpenAI(
        admit_wire(binding, body, limits), payload.get("stream") is True, personal_worker
    )


async def _read_response(response: httpx.Response, limit: int) -> bytes:
    content = bytearray()
    async for chunk in response.aiter_bytes():
        if len(chunk) > limit - len(content):
            raise ProjectError("Inference response exceeds configured limit.")
        content.extend(chunk)
    return bytes(content)


async def dispatch_openai(
    prepared: PreparedOpenAI,
    *,
    limits: Limits,
    authority: AttemptAuthority,
    transport: httpx.AsyncBaseTransport | None = None,
    on_text_delta: Callable[[str], None] | None = None,
    on_observation: Callable[[InferenceObservation], None] | None = None,
) -> dict[str, Any]:
    """One exact legacy dispatch. Credentials never leave the selected transport.

    Personal worker RPC receives the historical decoded payload; strict exact
    upstream byte custody remains with the existing audited direct path.
    """
    wire = prepared.admission
    if wire != admit_wire(wire.binding, wire.body, limits):
        raise ProjectError("Prepared inference wire changed.")
    binding = wire.binding
    payload = json.loads(wire.body)
    if binding.family == "gateway":
        if not isinstance(payload, dict) or prepared != prepare_openai(binding, payload, limits):
            raise ProjectError("Prepared gateway request changed.")
        adapter = getattr(authority, "gateway_adapter", None)
        if adapter is None:
            raise ProjectError("No registered gateway adapter.")
        return await dispatch_gateway(
            adapter,
            binding,
            payload,
            limits=limits,
            authority=authority,
            transport=transport,
            on_text_delta=on_text_delta,
            on_observation=on_observation,
        )
    if not isinstance(payload, dict) or prepared != prepare_openai(
        binding,
        payload,
        limits,
        personal_worker=prepared.personal_worker,
        native_allowance=prepared.native_allowance,
    ):
        raise ProjectError("Prepared inference policy changed.")
    deadline = asyncio.get_running_loop().time() + limits.timeout_seconds
    claim_id = uuid4().hex
    async with asyncio.timeout_at(deadline):
        lease = await _lease(authority, binding)
    credential = lease.credential
    mode = binding.effective_openai_mode()
    if credential.get("mode") != mode or credential.get("status") != "connected":
        raise ProjectError("Inference credential mode changed.")
    if model_dispatch.uses_personal_worker(credential) != prepared.personal_worker:
        raise ProjectError("Inference transport changed.")
    if prepared.personal_worker and credential.get("token"):
        raise ProjectError("Unexpected Personal worker credential.")
    token = credential.get("token")
    if not prepared.personal_worker and (not isinstance(token, str) or not token):
        raise ProjectError("Inference credential unavailable.")
    if isinstance(token, str):
        _assert_credential_absent(wire.body, token)
    worker_binding = credential.get("worker_binding")
    if isinstance(worker_binding, str):
        _assert_credential_absent(wire.body, worker_binding)
    if prepared.personal_worker and (
        not isinstance(worker_binding, str) or not re.fullmatch(r"[0-9a-f]{64}", worker_binding)
    ):
        raise ProjectError("Invalid Personal worker binding.")
    receipt = AttemptReceipt("unknown")
    terminal_reason = None
    provider_request_id = None
    retry_after_seconds = None
    admission_started = False
    admitted = False
    try:
        async with asyncio.timeout_at(deadline):
            admission_started = True
            await authority.before_dispatch(wire, lease, claim_id)
            admitted = True
            if prepared.personal_worker:
                remaining = deadline - asyncio.get_running_loop().time()
                # The RPC accepts 1–3600 seconds and a 32-hex request ID.
                # Use the already-unique claim as the physical request ID.
                if remaining < 1:
                    raise ProjectError("Personal worker deadline expired before dispatch.")
                raw = await model_dispatch.private_response_if_selected(
                    credential,
                    json.loads(wire.body),
                    timeout_seconds=min(remaining, 3600.0),
                    request_id=claim_id,
                )
                if not isinstance(raw, dict):
                    raise ProjectError("Personal worker did not return a response.")
                if len(json.dumps(raw, ensure_ascii=False).encode()) > limits.max_response_bytes:
                    raise ProjectError("Inference response exceeds configured limit.")
            else:
                assert isinstance(token, str)
                headers = {
                    "Authorization": "Bearer " + token,
                    "Content-Type": "application/json",
                    "Accept-Encoding": "identity",
                }
                if prepared.stream:
                    headers["Accept"] = "text/event-stream"
                guard = hashlib.sha256((mode + token).encode()).hexdigest()
                async with (
                    httpx.AsyncClient(
                        timeout=limits.timeout_seconds,
                        follow_redirects=False,
                        trust_env=False,
                        transport=transport,
                    ) as client,
                    client.stream(
                        "POST",
                        "https://api.openai.com/v1/responses",
                        content=wire.body,
                        headers=headers,
                    ) as response,
                ):
                    receipt = AttemptReceipt("unknown", http_status=response.status_code)
                    encoding = response.headers.get("content-encoding", "identity")
                    if encoding.strip().lower() != "identity":
                        raise ProjectError("Unexpected inference response encoding.")
                    provider_request_id = _safe_id(response.headers.get("x-request-id"))
                    if provider_request_id and token in provider_request_id:
                        provider_request_id = None
                    retry_after_seconds = _safe_retry_after(response.headers.get("retry-after"))
                    if response.status_code == 200 and prepared.stream:
                        raw = await completed(
                            response,
                            guard,
                            max_stream_bytes=limits.max_response_bytes,
                            max_text_bytes=limits.max_response_bytes,
                            # Pro text cannot escape before terminal mode attestation.
                            on_text_delta=(
                                None if binding.reasoning_mode == "pro" else on_text_delta
                            ),
                            return_incomplete=True,
                        )
                    else:
                        body = await _read_response(response, limits.max_response_bytes)
                        try:
                            raw = json.loads(body)
                        except ValueError:
                            raw = {}
                        if not isinstance(raw, dict):
                            raw = {}
                        receipt = AttemptReceipt("unknown", openai_usage(raw), response.status_code)
                        if response.status_code == 429:
                            raise ProviderRateLimitError(binding.kind, retry_after_seconds)
                        if response.status_code != 200:
                            failure(response.status_code, raw, mode, guard)
            status = raw.get("status")
            terminal = (
                status in ("completed", "failed", "incomplete")
                and raw.get("model") == binding.model
            )
            terminal_reason = status if terminal else None
            observed_effective_mode: Literal["pro"] | None = None
            if (
                terminal
                and status == "completed"
                and receipt.http_status == 200
                and mode == "api_key"
                and binding.reasoning_mode == "pro"
                and _mapping(raw.get("reasoning")).get("mode") == "pro"
            ):
                observed_effective_mode = "pro"
            receipt = AttemptReceipt(
                "terminal" if terminal else "unknown",
                openai_usage(raw),
                receipt.http_status,
                observed_effective_mode,
            )
    finally:
        if admission_started:
            await _finish(authority, binding, receipt, claim_id)
        if admitted:
            _emit_observation(
                on_observation,
                wire,
                claim_id,
                receipt,
                terminal_reason,
                provider_request_id,
                retry_after_seconds,
            )
    # Settlement precedes domain acceptance, even for malformed output.
    # A provider that reports exceeding the requested ceiling must not have
    # its output accepted or its measured liability silently clamped.
    cap = payload.get("max_output_tokens")
    measured = receipt.usage.output_tokens
    if cap is not None and receipt.state == "terminal" and measured is not None and measured > cap:
        raise ProjectError("Inference provider exceeded the requested output bound.")
    # No Pro partial output or success may escape without an authenticated
    # terminal response confirming the requested mode. Accounting above still
    # settles every actual attempt, including a missing/mismatched attestation.
    if (
        binding.reasoning_mode == "pro"
        and receipt.state == "terminal"
        and receipt.observed_effective_mode != "pro"
    ):
        raise ProjectError("Provider reasoning mode could not be confirmed.")
    if receipt.state == "terminal" and raw.get("status") == "incomplete":
        details = _mapping(raw.get("incomplete_details"))
        reason = details.get("reason")
        if raw.get("model") == binding.model and reason == "max_output_tokens":
            raise IncompleteInference(
                "openai", reason, _partial_openai_text(raw, limits.max_response_bytes)
            )
    if raw.get("status") != "completed" or raw.get("model") != binding.model:
        raise ProjectError("Inference response did not complete for the selected model.")
    try:
        assert_effective_reasoning_mode(binding.reasoning_mode, raw)
    except ValueError as exc:
        raise ProjectError("Provider reasoning mode could not be confirmed.") from exc
    output = raw.get("output")
    if not isinstance(output, list):
        raise ProjectError("Invalid inference output.")
    for item in output:
        if not isinstance(item, dict):
            raise ProjectError("Invalid inference output.")
        if item.get("type") == "message":
            content = item.get("content")
            if not isinstance(content, list) or any(not isinstance(part, dict) for part in content):
                raise ProjectError("Invalid inference output.")
            if any(part.get("type") == "refusal" for part in content):
                raise ProjectError("Inference response was refused.")
    return raw


@dataclass(frozen=True, repr=False)
class GatewayExchange:
    """Bounded adapter-normalized Responses result and physical evidence."""

    raw: dict[str, Any]
    receipt: AttemptReceipt
    provider_request_id: str | None = None
    retry_after_seconds: float | None = None


class GatewayResponsesAdapter(Protocol):
    """Code-owned registered adapter; never constructed from a browser DTO.

    The adapter owns the exact fixed HTTPS origin/path, allowed fields, model
    capabilities, wire preparation, bounded parsing and error normalization.
    It must not follow redirects, use ambient proxies, retry, or send outside
    that origin. The shared dispatcher owns the actual authority/claim and
    settlement, so the adapter receives its ephemeral credential only once
    that claim commits. A test transport is supplied only by server composition.
    """

    def prepare(
        self, binding: InferenceBinding, payload: Mapping[str, Any], limits: Limits
    ) -> WireAdmission: ...

    async def send(
        self,
        wire: WireAdmission,
        *,
        token: str,
        limits: Limits,
        transport: httpx.AsyncBaseTransport | None,
    ) -> GatewayExchange: ...


def _gateway_evidence_id(value: str | None, token: str) -> str | None:
    # Model IDs are opaque vendor-qualified strings, not arbitrary response text.
    if (
        isinstance(value, str)
        and token not in value
        and re.fullmatch(r"[A-Za-z0-9_./:-]{1,256}", value)
    ):
        return value
    return None


async def dispatch_gateway(
    adapter: GatewayResponsesAdapter,
    binding: InferenceBinding,
    payload: Mapping[str, Any],
    *,
    limits: Limits,
    authority: AttemptAuthority,
    transport: httpx.AsyncBaseTransport | None = None,
    on_text_delta: Callable[[str], None] | None = None,
    on_observation: Callable[[InferenceObservation], None] | None = None,
) -> dict[str, Any]:
    """Dispatch one explicitly registered gateway attempt, preserving old paths.

    A registration supplies the adapter and authority together. Neither a
    provider-looking model prefix nor wire compatibility grants that authority.
    """
    if binding.family != "gateway" or binding.kind != "gateway":
        raise ProjectError("Invalid gateway transport binding.")
    wire = adapter.prepare(binding, payload, limits)
    if wire != admit_wire(binding, wire.body, limits):
        raise ProjectError("Prepared gateway wire changed.")
    serialized = json.loads(wire.body)
    if not isinstance(serialized, dict) or serialized.get("model") != binding.model:
        raise ProjectError("Prepared gateway model binding changed.")
    cap = serialized.get("max_output_tokens")
    if type(cap) is not int or cap <= 0 or cap > wire.output_limit:
        raise ProjectError("Missing or invalid gateway output bound.")
    claim_id = uuid4().hex
    deadline = asyncio.get_running_loop().time() + limits.timeout_seconds
    async with asyncio.timeout_at(deadline):
        lease = await _lease(authority, binding)
        credential = lease.credential
        if credential.get("mode") != "gateway" or credential.get("status") != "connected":
            raise ProjectError("Gateway credential transport changed.")
        token = credential.get("token")
        if not isinstance(token, str) or not token:
            raise ProjectError("Gateway credential unavailable.")
        _assert_credential_absent(wire.body, token)
    receipt = AttemptReceipt("unknown")
    terminal_reason = None
    provider_request_id = None
    retry_after_seconds = None
    admission_started = False
    admitted = False
    try:
        async with asyncio.timeout_at(deadline):
            admission_started = True
            await authority.before_dispatch(wire, lease, claim_id)
            admitted = True
            try:
                result = await adapter.send(wire, token=token, limits=limits, transport=transport)
            except Exception:  # noqa: BLE001 - sanitize adapter failures
                # Adapter exceptions can contain provider-controlled bodies or
                # request headers. Keep only safe state and original hold.
                raise ProjectError("Gateway inference request failed.") from None
            raw = result.raw
            observed = result.receipt
            observed_model = _gateway_evidence_id(observed.observed_served_model, token)
            observed_effort = _gateway_evidence_id(observed.observed_served_effort, token)
            raw_reasoning = raw.get("reasoning")
            raw_effort = _gateway_evidence_id(
                raw_reasoning.get("effort") if isinstance(raw_reasoning, dict) else None,
                token,
            )
            terminal = (
                observed.state == "terminal"
                and observed.http_status == 200
                and observed.observed_effective_mode is None
                and observed_model is not None
                and binding.permits_served_model(observed_model)
                and raw.get("model") == observed_model
                and raw_effort == observed_effort
                and raw.get("status") in ("completed", "failed", "incomplete")
                and (
                    observed.observed_served_effort is None
                    or observed_effort == observed.observed_served_effort
                )
            )
            receipt = replace(
                observed,
                state="terminal" if terminal else "unknown",
                observed_effective_mode=None,
                observed_served_model=observed_model,
                observed_served_effort=observed_effort,
            )
            terminal_reason = raw.get("status") if terminal else None
            candidate_efforts = getattr(authority, "gateway_candidate_efforts", ())
            if binding.candidate_models == (binding.model,):
                unattested = getattr(authority, "gateway_unattested_effort_models", ())
                effort_permitted = (
                    isinstance(candidate_efforts, tuple)
                    and (binding.model, binding.effort) in candidate_efforts
                    and (
                        observed_effort == binding.effort
                        or (
                            observed_effort is None
                            and isinstance(unattested, tuple)
                            and binding.model in unattested
                        )
                    )
                )
            elif binding.candidate_models:
                effort_permitted = (
                    isinstance(candidate_efforts, tuple)
                    and (observed_model, observed_effort) in candidate_efforts
                )
            else:
                effort_permitted = observed_effort is None or observed_effort == binding.effort
            terminal = terminal and effort_permitted
            receipt = replace(receipt, state="terminal" if terminal else "unknown")
            terminal_reason = raw.get("status") if terminal else None
            provider_request_id = _safe_id(result.provider_request_id)
            if provider_request_id is not None and token in provider_request_id:
                provider_request_id = None
            retry_after_seconds = _safe_retry_after(str(result.retry_after_seconds))
    finally:
        if admission_started:
            await _finish(authority, binding, receipt, claim_id)
        if admitted:
            _emit_observation(
                on_observation,
                wire,
                claim_id,
                receipt,
                terminal_reason,
                provider_request_id,
                retry_after_seconds,
            )
    if receipt.http_status == 429:
        raise ProviderRateLimitError(binding.kind, retry_after_seconds)
    if receipt.state != "terminal":
        raise ProjectError("Gateway response did not complete for an admitted model.")
    measured = receipt.usage.output_tokens
    if receipt.usage.invalid or measured is None or measured > cap:
        raise ProjectError("Gateway output bound could not be verified.")
    # Do not accept provider-controlled evidence containing the credential,
    # including a decoded JSON string or key. Settlement has already occurred.
    serialized_response = json.dumps(raw, ensure_ascii=False).encode()
    if len(serialized_response) > limits.max_response_bytes:
        raise ProjectError("Gateway response exceeds configured limit.")
    _assert_credential_absent(serialized_response, token)
    if raw.get("status") == "incomplete":
        reason = _mapping(raw.get("incomplete_details")).get("reason")
        if reason == "max_output_tokens":
            raise IncompleteInference(
                "gateway", reason, _partial_openai_text(raw, limits.max_response_bytes)
            )
    if raw.get("status") != "completed":
        raise ProjectError("Gateway response did not complete.")
    output = raw.get("output")
    if not isinstance(output, list):
        raise ProjectError("Invalid gateway output.")
    for item in output:
        if not isinstance(item, dict):
            raise ProjectError("Invalid gateway output.")
        if item.get("type") == "message":
            content = item.get("content")
            if not isinstance(content, list) or any(not isinstance(part, dict) for part in content):
                raise ProjectError("Invalid gateway output.")
            if any(part.get("type") == "refusal" for part in content):
                raise ProjectError("Gateway response was refused.")
    # No unverified served-model text escapes before the terminal check.
    if on_text_delta is not None:
        text = _partial_openai_text(raw, limits.max_response_bytes)
        if text:
            on_text_delta(text)
    return raw
