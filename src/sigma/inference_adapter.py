"""Explicit, provider-bound inference; no ambient credential or fallback selection.

B4 owns durable admission, routing and accounting. This module prepares exact
legacy wire and reports each actual physical attempt to that authority.
No domain callers activate this adapter yet.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

import httpx

from sigma import model_dispatch
from sigma.plan_stream import completed, failure
from sigma.projects import ProjectError

Family = Literal["openai", "vertex"]
Kind = Literal["chatgpt", "chatgpt_sponsored", "gemini", "api_key"]
Funding = Literal["personal", "sponsored", "google_project", "api_key"]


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
        if self.family == "vertex":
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

    def native_scope(self) -> tuple[str | None, ...]:
        return (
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


@dataclass(frozen=True)
class UsageObservation:
    """None means absent/invalid, not zero; child buckets are inclusive."""

    input_tokens: int | None
    output_tokens: int | None
    cached_input_tokens: int | None
    reasoning_output_tokens: int | None


def _count(data: Mapping[str, Any], key: str) -> int | None:
    value = data.get(key)
    return value if type(value) is int and value >= 0 else None


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _subset(child: int | None, parent: int | None) -> int | None:
    return child if child is not None and parent is not None and child <= parent else None


def openai_usage(raw: Mapping[str, Any]) -> UsageObservation:
    usage = _mapping(raw.get("usage"))
    incoming = _count(usage, "input_tokens")
    outgoing = _count(usage, "output_tokens")
    cached = _count(_mapping(usage.get("input_tokens_details")), "cached_tokens")
    reasoning = _count(_mapping(usage.get("output_tokens_details")), "reasoning_tokens")
    return UsageObservation(
        incoming, outgoing, _subset(cached, incoming), _subset(reasoning, outgoing)
    )


def vertex_usage(raw: Mapping[str, Any]) -> UsageObservation:
    usage = _mapping(raw.get("usageMetadata"))
    incoming = _count(usage, "promptTokenCount")
    candidates = _count(usage, "candidatesTokenCount")
    reasoning = _count(usage, "thoughtsTokenCount")
    cached = _count(usage, "cachedContentTokenCount")
    outgoing = candidates + reasoning if candidates is not None and reasoning is not None else None
    total = _count(usage, "totalTokenCount")
    if total is not None and incoming is not None and outgoing is not None:
        if total != incoming + outgoing:
            outgoing = None
    return UsageObservation(
        incoming, outgoing, _subset(cached, incoming), _subset(reasoning, outgoing)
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


class AttemptAuthority(Protocol):
    async def before_dispatch(self, wire: WireAdmission) -> None:
        """Revalidate, reserve and durably mark dispatch intent atomically/fail closed."""

    async def finish(self, binding: InferenceBinding, receipt: AttemptReceipt) -> None:
        """Durably reconcile once, including unknown liability."""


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


def prepare_openai(
    binding: InferenceBinding,
    payload: Mapping[str, Any],
    limits: Limits,
    *,
    personal_worker: bool = False,
) -> PreparedOpenAI:
    """Freeze the same HTTPX JSON encoding as the historical strict path."""
    if binding.family != "openai" or payload.get("model") != binding.model:
        raise ProjectError("Inference model binding changed.")
    if _mapping(payload.get("reasoning")).get("effort") != binding.effort:
        raise ProjectError("Inference thinking binding changed.")
    if payload.get("store") is not False:
        raise ProjectError("Unexpected provider storage policy.")
    if personal_worker and binding.kind != "chatgpt":
        raise ProjectError("Invalid Personal worker binding.")
    cap = payload.get("max_output_tokens")
    if cap is None:
        if binding.kind != "chatgpt":
            raise ProjectError("Missing provider output bound.")
    elif type(cap) is not int or cap <= 0 or cap > limits.output_tokens:
        raise ProjectError("Invalid provider output bound.")
    body = httpx.Request("POST", "https://api.openai.com/v1/responses", json=payload).content
    return PreparedOpenAI(
        admit_wire(binding, body, limits), payload.get("stream") is True, personal_worker
    )


async def _read_response(response: httpx.Response, limit: int) -> bytes:
    content = bytearray()
    async for chunk in response.aiter_bytes():
        content.extend(chunk)
        if len(content) > limit:
            raise ProjectError("Inference response exceeds configured limit.")
    return bytes(content)


async def dispatch_openai(
    prepared: PreparedOpenAI,
    *,
    credential: Mapping[str, Any],
    limits: Limits,
    authority: AttemptAuthority,
    transport: httpx.AsyncBaseTransport | None = None,
    on_text_delta: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """One exact legacy dispatch. Credentials never leave the selected transport.

    Personal worker RPC receives the historical decoded payload; strict exact
    upstream byte custody remains with the existing audited direct path.
    """
    wire = prepared.admission
    if wire != admit_wire(wire.binding, wire.body, limits):
        raise ProjectError("Prepared inference wire changed.")
    binding = wire.binding
    if binding.kind == "chatgpt":
        mode = "chatgpt"
    else:
        mode = "api_key"
    if credential.get("mode") != mode or credential.get("status") != "connected":
        raise ProjectError("Inference credential mode changed.")
    if model_dispatch.uses_personal_worker(credential) != prepared.personal_worker:
        raise ProjectError("Inference transport changed.")
    if prepared.personal_worker and credential.get("token"):
        raise ProjectError("Unexpected Personal worker credential.")
    token = credential.get("token")
    if not prepared.personal_worker and (not isinstance(token, str) or not token):
        raise ProjectError("Inference credential unavailable.")
    receipt = AttemptReceipt("unknown")
    admitted = False
    async with asyncio.timeout(limits.timeout_seconds):
        try:
            await authority.before_dispatch(wire)
            admitted = True
            if prepared.personal_worker:
                raw = await model_dispatch.private_response_if_selected(
                    credential,
                    json.loads(wire.body),
                    timeout_seconds=limits.timeout_seconds,
                    request_id=binding.attempt_id,
                )
                if not isinstance(raw, dict):
                    raise ProjectError("Personal worker did not return a response.")
                if len(json.dumps(raw, ensure_ascii=False).encode()) > limits.max_response_bytes:
                    raise ProjectError("Inference response exceeds configured limit.")
            else:
                headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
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
                    if response.status_code == 200 and prepared.stream:
                        raw = await completed(
                            response,
                            guard,
                            max_stream_bytes=limits.max_response_bytes,
                            max_text_bytes=limits.max_response_bytes,
                            on_text_delta=on_text_delta,
                        )
                    else:
                        body = await _read_response(response, limits.max_response_bytes)
                        try:
                            raw = json.loads(body)
                        except ValueError:
                            raw = {}
                        if not isinstance(raw, dict):
                            raw = {}
                        receipt = AttemptReceipt(
                            "unknown", openai_usage(raw), response.status_code
                        )
                        if response.status_code != 200:
                            failure(response.status_code, raw, mode, guard)
            receipt = AttemptReceipt("terminal", openai_usage(raw), receipt.http_status)
        finally:
            if admitted:
                await authority.finish(binding, receipt)
    # Settlement precedes domain acceptance, even for malformed output.
    if raw.get("status") != "completed" or raw.get("model") != binding.model:
        raise ProjectError("Inference response did not complete for the selected model.")
    if any(
        part.get("type") == "refusal"
        for item in raw.get("output", [])
        if isinstance(item, dict)
        for part in item.get("content", [])
        if isinstance(part, dict)
    ):
        raise ProjectError("Inference response was refused.")
    return raw
