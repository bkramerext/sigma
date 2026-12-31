"""Explicit Vertex direct-model integration, with one admitted HTTP dispatch.

The SDK may serialize request objects; the guarded transport owns actual wire
admission and captures independent terminal/usage evidence. No ADC, retries,
provider fallback, or caller-visible native reasoning data.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator, Callable, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import Any, TypeVar, overload
from uuid import uuid4

import httpx2
from google.genai.types import HttpRetryOptions, ThinkingLevel
from google.oauth2.credentials import Credentials
from pydantic import BaseModel
from pydantic_ai import ModelRequest, ModelResponse, TextPart
from pydantic_ai.direct import model_request, model_request_stream
from pydantic_ai.messages import ModelMessage, SystemPromptPart, ThinkingPart
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.google import GoogleModel, GoogleModelSettings
from pydantic_ai.output import OutputObjectDefinition
from pydantic_ai.providers.google_cloud import GoogleCloudProvider

from sigma.inference_adapter import (
    UNKNOWN_USAGE,
    AttemptAuthority,
    AttemptReceipt,
    CredentialLease,
    IncompleteInference,
    InferenceBinding,
    InferenceObservation,
    Limits,
    ProviderRateLimitError,
    WireAdmission,
    _assert_credential_absent,
    _emit_observation,
    _finish,
    _lease,
    _safe_retry_after,
    admit_wire,
    vertex_usage,
)
from sigma.projects import ProjectError
from sigma.provider_accounting import settlement_cache_tokens
from sigma.provider_vertex_json import VertexDomainJSON, rejection_category

T = TypeVar("T", bound=BaseModel)
_LOG = logging.getLogger("sigma.lifecycle.vertex")


def _unique_response_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Never accept last-key-wins usage or terminal evidence."""
    result: dict[str, Any] = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("Duplicate Vertex response field")
        result[name] = value
    return result


_IDENTIFIER = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}")


@dataclass(frozen=True)
class VertexCapability:
    """Trusted reviewed catalog entry for this exact connection/model/location.

    No model-name heuristics, inferred thinking capabilities or downgrade.
    """

    connection_id: str
    model: str
    location: str
    effort: str
    thinking_level: str
    response_models: tuple[str, ...]
    supports_stream: bool
    supports_text: bool = False
    supports_structured: bool = True

    def validate(
        self, binding: InferenceBinding, stream: bool, *, structured: bool = True
    ) -> ThinkingLevel:
        if (
            binding.family != "vertex"
            or self.connection_id != binding.connection_id
            or self.model != binding.model
            or self.location != binding.location
            or self.effort != binding.effort
            or not self.response_models
            or (stream and not self.supports_stream)
            or (structured and not self.supports_structured)
            or (not structured and not self.supports_text)
        ):
            raise ProjectError("Unsupported Vertex model or thinking selection.")
        if self.thinking_level not in {"MINIMAL", "LOW", "MEDIUM", "HIGH", "XHIGH"}:
            raise ProjectError("Unsupported Vertex thinking level.")
        return ThinkingLevel(self.thinking_level)


@dataclass(frozen=True)
class SemanticTurn:
    role: str
    text: str


def semantic_messages(turns: Sequence[SemanticTurn]) -> list[ModelMessage]:
    """Rebuild only domain-approved text; history is not provider-bound.

    Caller authorizes the semantic history for the current project, including
    imported history. It does not need the former provider or its credentials.
    """
    result: list[ModelMessage] = []
    for turn in turns:
        if not isinstance(turn.text, str) or not turn.text.strip():
            raise ProjectError("Invalid semantic history.")
        if turn.role == "user":
            result.append(ModelRequest.user_text_prompt(turn.text))
        elif turn.role == "model":
            result.append(ModelResponse(parts=[TextPart(turn.text)]))
        else:
            raise ProjectError("Invalid semantic history role.")
    return result


@dataclass(frozen=True, repr=False)
class NativeContinuation:
    """Server-only optional opaque native state; never exported or transferred."""

    scope: tuple[str | None, ...]
    messages: tuple[ModelMessage, ...]

    def for_attempt(self, binding: InferenceBinding) -> tuple[ModelMessage, ...] | None:
        return self.messages if self.scope == binding.native_scope() else None


class _ObservedStream(httpx2.AsyncByteStream):
    def __init__(self, response: httpx2.Response, capture: _GuardedTransport) -> None:
        self.response = response
        self.capture = capture

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for chunk in self.response.aiter_bytes():
            if len(chunk) > self.capture.limits.max_response_bytes - len(self.capture.body):
                raise ProjectError("Vertex response exceeds configured limit.")
            self.capture.body.extend(chunk)
            yield chunk
        self.capture.eof = True

    async def aclose(self) -> None:
        await self.response.aclose()


class _GuardedTransport(httpx2.AsyncBaseTransport):
    def __init__(
        self,
        binding: InferenceBinding,
        lease: CredentialLease,
        authority: AttemptAuthority,
        limits: Limits,
        capability: VertexCapability,
        stream: bool,
        token: str,
        inner: httpx2.AsyncBaseTransport,
        claim_id: str,
        structured: bool,
        system_instruction: str | None,
        raw_contract: VertexDomainJSON | None = None,
    ) -> None:
        self.raw_contract = raw_contract
        self.binding = binding
        self.lease = lease
        self.authority = authority
        self.limits = limits
        self.capability = capability
        self.stream = stream
        self.token = token
        self.inner = inner
        self.claim_id = claim_id
        self.structured = structured
        self.system_instruction = system_instruction
        self.admission_started = False
        self.admitted = False
        self.admission: WireAdmission | None = None
        self.provider_request_id: str | None = None
        self.retry_after_seconds: float | None = None
        self.status: int | None = None
        self.body = bytearray()
        self.eof = False

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        if self.admission_started:
            raise ProjectError("Duplicate Vertex dispatch denied.")
        binding = self.binding
        project, location, model = binding.billing_project, binding.location, binding.model
        if not all(value and _IDENTIFIER.fullmatch(value) for value in (project, location, model)):
            raise ProjectError("Invalid Vertex endpoint binding.")
        host = "aiplatform.googleapis.com"
        if location != "global":
            host = f"{location}-{host}"
        method = "streamGenerateContent" if self.stream else "generateContent"
        suffix = (
            f"/projects/{project}/locations/{location}/publishers/google/models/{model}:{method}"
        )
        if (
            request.method != "POST"
            or request.url.scheme != "https"
            or request.url.host != host
            or request.url.path not in {"/v1" + suffix, "/v1beta1" + suffix}
            or request.headers.get("authorization") != "Bearer " + self.token
            or request.url.params.get("key") is not None
        ):
            raise ProjectError("Vertex endpoint or credential binding changed.")
        wire = await request.aread()
        if len(wire) > self.limits.max_request_bytes:
            raise ProjectError("Vertex request exceeds configured limit.")
        body = json.loads(wire)
        config = body.get("generationConfig", {})
        thinking = config.get("thinkingConfig", {})
        levels = [thinking[k] for k in ("thinkingLevel", "thinking_level") if k in thinking]
        wire_schema = config.get("responseJsonSchema") or config.get("responseSchema")
        mime = config.get("responseMimeType")
        sdk_structured = self.structured and self.raw_contract is None
        system = body.get("systemInstruction")
        if self.system_instruction is not None:
            if not isinstance(system, dict) or system.get("parts") != [
                {"text": self.system_instruction}
            ]:
                raise ProjectError("Vertex system instruction wire changed.")
        elif system:
            raise ProjectError("Unexpected Vertex system instruction.")
        if (
            levels != [self.capability.thinking_level]
            or {"thinkingBudget", "thinking_budget"} & thinking.keys()
            or config.get("maxOutputTokens") != self.limits.output_tokens
            or (sdk_structured and (mime != "application/json" or not wire_schema))
            or (
                not sdk_structured
                and (
                    mime not in (None, "text/plain")
                    or {"responseJsonSchema", "responseSchema"} & config.keys()
                )
            )
            or body.get("tools")
        ):
            raise ProjectError("Vertex SDK wire policy changed.")
        # Ordinary reviewed Gemini generation uses the documented stable v1
        # endpoint, even when the SDK defaults to the beta API. Validate the
        # original endpoint above before normalizing only the version segment.
        # Keep the exact project, location, model, method and query unchanged.
        stable_url = request.url.copy_with(path="/v1" + suffix)
        normalized = "thinking_level" in thinking
        if normalized:
            thinking["thinkingLevel"] = thinking.pop("thinking_level")
        if self.raw_contract is not None:
            # The SDK serialized a text request, without processing the
            # domain schema. Request JSON MIME on the actual admitted wire;
            # the full contract is in the verified system instruction.
            self.raw_contract.normalize_config(config)
            normalized = True
        if normalized:
            wire = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
        if normalized or request.url != stable_url:
            headers = dict(request.headers)
            headers.pop("content-length", None)
            request = httpx2.Request(
                request.method,
                stable_url,
                headers=headers,
                content=wire,
                extensions=request.extensions,
            )
        _assert_credential_absent(wire, self.token)
        admission = admit_wire(binding, wire, self.limits)
        self.admission = admission
        self.admission_started = True
        await self.authority.before_dispatch(admission, self.lease, self.claim_id)
        self.admitted = True
        request.headers["Accept-Encoding"] = "identity"
        response = await self.inner.handle_async_request(request)
        self.status = response.status_code
        encoding = response.headers.get("content-encoding", "identity")
        if encoding.strip().lower() != "identity":
            await response.aclose()
            raise ProjectError("Unexpected Vertex response encoding.")
        self.provider_request_id = response.headers.get("x-request-id")
        if self.provider_request_id and self.token in self.provider_request_id:
            self.provider_request_id = None
        self.retry_after_seconds = _safe_retry_after(response.headers.get("retry-after"))
        headers = dict(response.headers)
        for key in ("content-length", "content-encoding", "transfer-encoding"):
            headers.pop(key, None)
        return httpx2.Response(
            response.status_code,
            headers=headers,
            stream=_ObservedStream(response, self),
            extensions=response.extensions,
        )

    async def aclose(self) -> None:
        await self.inner.aclose()

    def observed(self) -> tuple[AttemptReceipt, str | None, str | None]:
        """Independent wire terminal proof; SDK completion alone is insufficient."""
        receipt = AttemptReceipt("unknown", UNKNOWN_USAGE, self.status)
        if not self.body:
            return receipt, None, None
        events = []
        invalid_terminal = False
        try:
            if self.stream:
                # SSE data must be part of a fully delimited event. A terminal
                # JSON line followed by EOF is not a complete terminal receipt.
                text = self.body.decode().replace("\r\n", "\n").replace("\r", "\n")
                frames = text.split("\n\n")
                if frames.pop().strip():
                    invalid_terminal = True
                for frame in frames:
                    data = []
                    for line in frame.splitlines():
                        if line.startswith("data:"):
                            data.append(line[5:].lstrip(" "))
                        elif line and not line.startswith((":", "event:", "id:", "retry:")):
                            invalid_terminal = True
                    if data:
                        try:
                            events.append(
                                json.loads(
                                    "\n".join(data), object_pairs_hook=_unique_response_object
                                )
                            )
                        except ValueError:
                            invalid_terminal = True
            else:
                events = [json.loads(self.body, object_pairs_hook=_unique_response_object)]
        except (ValueError, UnicodeError):
            return receipt, None, None
        reason = None
        model = None
        usage = UNKNOWN_USAGE
        response_id = None
        usage_invalid = False
        high_water: dict[str, int] = {}
        for event in events:
            if not isinstance(event, dict):
                invalid_terminal = True
                continue
            if "error" in event:
                # A provider error envelope contradicts successful terminal
                # evidence, even when a prior candidate reported STOP.
                invalid_terminal = True
            if "usageMetadata" in event:
                current = vertex_usage(event)
                # A later cumulative observation cannot erase an earlier
                # contradiction or silently reduce already reported counts.
                counts = {
                    "input": current.input_tokens,
                    "output": current.output_tokens,
                    "cached": current.cached_input_tokens,
                    "reasoning": current.reasoning_output_tokens,
                }
                usage_invalid = usage_invalid or current.invalid
                for field, count in counts.items():
                    if count is not None:
                        prior = high_water.get(field, count)
                        if count < prior:
                            usage_invalid = True
                        high_water[field] = max(prior, count)
                # Keep the latest observation's missing-field semantics;
                # high-water marks detect contradictions, not invent usage.
                usage = current
            if "responseId" in event:
                observed_id = event["responseId"]
                if (
                    not isinstance(observed_id, str)
                    or not observed_id
                    or (response_id is not None and response_id != observed_id)
                ):
                    invalid_terminal = True
                else:
                    response_id = observed_id
            if "modelVersion" in event:
                observed_model = event["modelVersion"]
                if (
                    not isinstance(observed_model, str)
                    or not observed_model
                    or (model is not None and model != observed_model)
                ):
                    invalid_terminal = True
                else:
                    model = observed_model
            candidates = event.get("candidates", [])
            if not isinstance(candidates, list) or len(candidates) > 1:
                invalid_terminal = True
                continue
            for candidate in candidates:
                if not isinstance(candidate, dict):
                    invalid_terminal = True
                    continue
                index = candidate.get("index", 0)
                if type(index) is not int or index != 0:
                    invalid_terminal = True
                finish = candidate.get("finishReason")
                if "finishReason" in candidate:
                    if not isinstance(finish, str) or not finish or reason is not None:
                        invalid_terminal = True
                    else:
                        reason = finish
                elif reason is not None:
                    invalid_terminal = True
        if usage_invalid and not usage.invalid:
            usage = replace(usage, invalid=True)
        terminal = (
            self.eof
            and self.status == 200
            and reason
            in {
                "STOP",
                "MAX_TOKENS",
                "SAFETY",
                "RECITATION",
                "OTHER",
                "BLOCKLIST",
                "PROHIBITED_CONTENT",
                "SPII",
                "MALFORMED_FUNCTION_CALL",
                "UNEXPECTED_TOOL_CALL",
                "TOO_MANY_TOOL_CALLS",
                "MISSING_THOUGHT_SIGNATURE",
            }
            and bool(response_id)
            and model in self.capability.response_models
            and not invalid_terminal
        )
        receipt = AttemptReceipt("terminal" if terminal else "unknown", usage, self.status)
        if (
            usage.cached_input_tokens is None
            and high_water.get("cached", 0) > 0
            and settlement_cache_tokens(self.binding, receipt) == 0
        ):
            # A final omission cannot justify derived zero after a positive
            # cache observation in this same response.
            receipt = replace(receipt, usage=replace(usage, invalid=True))
        return receipt, reason, model


def _text(response: ModelResponse) -> str:
    if any(not isinstance(part, (TextPart, ThinkingPart)) for part in response.parts):
        raise ProjectError("Unexpected Vertex output part.")
    return "".join(part.content for part in response.parts if isinstance(part, TextPart))


@overload
async def dispatch_vertex(
    binding: InferenceBinding,
    *,
    capability: VertexCapability,
    messages: Sequence[ModelMessage],
    schema: type[T],
    limits: Limits,
    authority: AttemptAuthority,
    stream: bool = False,
    on_text_delta: Callable[[str], None] | None = None,
    transport: httpx2.AsyncBaseTransport | None = None,
    system_instruction: str | None = None,
    on_observation: Callable[[InferenceObservation], None] | None = None,
) -> T: ...


@overload
async def dispatch_vertex(
    binding: InferenceBinding,
    *,
    capability: VertexCapability,
    messages: Sequence[ModelMessage],
    schema: None,
    limits: Limits,
    authority: AttemptAuthority,
    stream: bool = False,
    on_text_delta: Callable[[str], None] | None = None,
    transport: httpx2.AsyncBaseTransport | None = None,
    system_instruction: str | None = None,
    on_observation: Callable[[InferenceObservation], None] | None = None,
) -> str: ...


async def dispatch_vertex(
    binding: InferenceBinding,
    *,
    capability: VertexCapability,
    messages: Sequence[ModelMessage],
    schema: type[T] | None,
    limits: Limits,
    authority: AttemptAuthority,
    stream: bool = False,
    on_text_delta: Callable[[str], None] | None = None,
    transport: httpx2.AsyncBaseTransport | None = None,
    system_instruction: str | None = None,
    on_observation: Callable[[InferenceObservation], None] | None = None,
) -> T | str:
    """Validate typed output only after the physical attempt is settled."""
    definition = (
        OutputObjectDefinition(json_schema=schema.model_json_schema(), name=schema.__name__)
        if schema is not None
        else None
    )
    text = await _dispatch_vertex_text(
        binding,
        capability=capability,
        messages=messages,
        output_object=definition,
        limits=limits,
        authority=authority,
        stream=stream,
        on_text_delta=on_text_delta,
        transport=transport,
        system_instruction=system_instruction,
        on_observation=on_observation,
    )
    return schema.model_validate_json(text) if schema is not None else text


async def dispatch_vertex_raw(
    binding: InferenceBinding,
    *,
    capability: VertexCapability,
    messages: Sequence[ModelMessage],
    json_schema: dict[str, Any],
    schema_name: str,
    limits: Limits,
    authority: AttemptAuthority,
    stream: bool = False,
    on_text_delta: Callable[[str], None] | None = None,
    transport: httpx2.AsyncBaseTransport | None = None,
    system_instruction: str | None = None,
    on_observation: Callable[[InferenceObservation], None] | None = None,
) -> str:
    """Domain-validated JSON wire; caller must validate the full schema before acceptance."""
    if not isinstance(json_schema, dict) or not json_schema or not schema_name.strip():
        raise ProjectError("Invalid native structured output schema.")
    return await _dispatch_vertex_text(
        binding,
        capability=capability,
        messages=messages,
        output_object=None,
        raw_contract=VertexDomainJSON(deepcopy(json_schema)),
        limits=limits,
        authority=authority,
        stream=stream,
        on_text_delta=on_text_delta,
        transport=transport,
        system_instruction=system_instruction,
        on_observation=on_observation,
    )


async def _dispatch_vertex_text(
    binding: InferenceBinding,
    *,
    capability: VertexCapability,
    messages: Sequence[ModelMessage],
    output_object: OutputObjectDefinition | None,
    limits: Limits,
    authority: AttemptAuthority,
    stream: bool,
    on_text_delta: Callable[[str], None] | None,
    transport: httpx2.AsyncBaseTransport | None,
    system_instruction: str | None,
    on_observation: Callable[[InferenceObservation], None] | None,
    raw_contract: VertexDomainJSON | None = None,
) -> str:
    """One physical Vertex attempt, settling independent wire usage before validation."""
    structured = output_object is not None or raw_contract is not None
    thinking = capability.validate(binding, stream, structured=structured)
    if system_instruction is not None and not system_instruction.strip():
        raise ProjectError("Empty Vertex system instruction.")
    # Support the previously published messages contract as well as the
    # explicit keyword, but never combine two representations of instructions.
    embedded = [
        part.content
        for message in messages
        if isinstance(message, ModelRequest)
        for part in message.parts
        if isinstance(part, SystemPromptPart)
    ]
    if embedded:
        if system_instruction is not None or len(embedded) != 1 or not embedded[0].strip():
            raise ProjectError("Ambiguous Vertex system instruction.")
        system_instruction = embedded[0]
        request_messages = []
        for message in messages:
            if isinstance(message, ModelRequest):
                parts = [part for part in message.parts if not isinstance(part, SystemPromptPart)]
                if parts:
                    request_messages.append(replace(message, parts=parts))
            else:
                request_messages.append(message)
    else:
        request_messages = list(messages)
    if raw_contract is not None:
        system_instruction = raw_contract.instructions(system_instruction)
    if system_instruction is not None:
        request_messages.insert(0, ModelRequest(parts=[SystemPromptPart(system_instruction)]))
    deadline = asyncio.get_running_loop().time() + limits.timeout_seconds
    claim_id = uuid4().hex
    async with asyncio.timeout_at(deadline):
        lease = await _lease(authority, binding)
    token = lease.credential.get("access_token")
    if not isinstance(token, str) or not token:
        raise ProjectError("Vertex credential unavailable.")
    inner = transport or httpx2.AsyncHTTPTransport(retries=0, trust_env=False)
    capture = _GuardedTransport(
        binding,
        lease,
        authority,
        limits,
        capability,
        stream,
        token,
        inner,
        claim_id,
        structured,
        system_instruction,
        raw_contract,
    )
    response: ModelResponse
    try:
        async with (
            asyncio.timeout_at(deadline),
            httpx2.AsyncClient(
                transport=capture,
                timeout=limits.timeout_seconds,
                trust_env=False,
                follow_redirects=False,
            ) as client,
        ):
            provider = GoogleCloudProvider(
                project=binding.billing_project,
                location=binding.location,
                credentials=Credentials(token=token),
                http_client=client,
                retry_options=HttpRetryOptions(attempts=1),
            )
            model = GoogleModel(binding.model, provider=provider)
            settings = GoogleModelSettings(
                max_tokens=limits.output_tokens,
                google_thinking_config={"thinking_level": thinking},
                max_retries=0,
            )
            parameters = (
                ModelRequestParameters(
                    output_mode="native",
                    output_object=output_object,
                )
                if output_object is not None
                else ModelRequestParameters()
            )
            if stream:
                async with model_request_stream(
                    model,
                    request_messages,
                    model_settings=settings,
                    model_request_parameters=parameters,
                    instrument=False,
                ) as result:
                    previous = ""
                    async for _event in result:
                        if on_text_delta is not None:
                            current = _text(result.get())
                            if current.startswith(previous):
                                if current != previous:
                                    on_text_delta(current[len(previous) :])
                                previous = current
                    response = result.get()
            else:
                response = await model_request(
                    model,
                    request_messages,
                    model_settings=settings,
                    model_request_parameters=parameters,
                    instrument=False,
                )
    except Exception as exc:
        # The research session deliberately does not expose raw provider
        # messages. Record safe transport facts for automatic diagnosis.
        _LOG.warning(
            "vertex dispatch failed: model=%s effort=%s stream=%s structured=%s schema_mode=%s "
            "admission_started=%s admitted=%s http_status=%s exception_class=%s rejection_category=%s",
            capability.model,
            capability.effort,
            stream,
            structured,
            "domain_json"
            if raw_contract is not None
            else "native"
            if output_object is not None
            else "text",
            capture.admission_started,
            capture.admitted,
            capture.status,
            type(exc).__name__,
            rejection_category(capture.body, capture.status),
        )
        # Only a response captured after the durable claim establishes 429.
        # CancelledError is not caught; settlement runs in the finally below.
        if capture.admitted and capture.status == 429:
            raise ProviderRateLimitError(binding.kind, capture.retry_after_seconds) from None
        if capture.admitted and capture.status == 404:
            # SDK exceptions can embed provider response bodies. Keep only
            # the observed status and reviewed binding, not raw error details.
            raise ProjectError(
                "Vertex generation endpoint returned HTTP 404 for the selected model and project. "
                "Verify model availability and project access; original settlement is unverified."
            ) from None
        raise
    finally:
        receipt, reason, actual_model = capture.observed()
        if capture.admission_started:
            await _finish(authority, binding, receipt, claim_id)
        if capture.admitted and capture.admission is not None:
            _emit_observation(
                on_observation,
                capture.admission,
                claim_id,
                receipt,
                reason if receipt.state == "terminal" else None,
                capture.provider_request_id,
                capture.retry_after_seconds,
            )
    if receipt.state == "terminal" and reason == "MAX_TOKENS":
        raise IncompleteInference("vertex", reason, _text(response))
    if (
        receipt.state != "terminal"
        or reason != "STOP"
        or actual_model not in capability.response_models
        or response.state != "complete"
        or response.finish_reason != "stop"
    ):
        _LOG.warning(
            "vertex response not accepted: model=%s effort=%s stream=%s structured=%s "
            "http_status=%s receipt_terminal=%s stop=%s model_matches=%s sdk_complete=%s "
            "sdk_stop=%s",
            capability.model,
            capability.effort,
            stream,
            structured,
            receipt.http_status,
            receipt.state == "terminal",
            reason == "STOP",
            actual_model in capability.response_models,
            response.state == "complete",
            response.finish_reason == "stop",
        )
        raise ProjectError("Vertex response did not complete for the selected model.")
    text = _text(response)
    if not text.strip():
        raise ProjectError("Vertex response is empty.")
    return text
