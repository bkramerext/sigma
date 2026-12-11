"""Paper-only adapter seam; production admission is owned by B4.

The installed resolver is trusted task-local server code, never request data.
No resolver means the unchanged legacy paper transport. An installed resolver
must return an admitted route or fail closed; it cannot request legacy fallback.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import asdict, dataclass
from typing import Any

import httpx
import httpx2
from pydantic import BaseModel
from pydantic_ai.messages import ModelRequest, SystemPromptPart, UserPromptPart

from sigma.inference_adapter import (
    AttemptAuthority,
    AttemptReceipt,
    CredentialLease,
    InferenceBinding,
    Limits,
    WireAdmission,
    dispatch_openai,
    prepare_openai,
)
from sigma.inference_vertex import VertexCapability, dispatch_vertex
from sigma.projects import ProjectError


@dataclass(frozen=True)
class PaperRequest:
    """Provider-neutral paper instructions, input, schema and output limit."""

    model: str
    effort: str
    instructions: str
    input_text: str
    schema_name: str
    schema: dict[str, Any]
    max_output_tokens: int

    def openai_payload(self) -> dict[str, Any]:
        """Preserve the exact legacy OpenAI request shape at its transport boundary."""
        return {
            "model": self.model,
            "store": False,
            "max_output_tokens": self.max_output_tokens,
            "reasoning": {"effort": self.effort},
            "instructions": self.instructions,
            "input": self.input_text,
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": self.schema_name,
                    "strict": True,
                    "schema": self.schema,
                }
            },
        }


@dataclass(frozen=True)
class PaperRoute:
    binding: InferenceBinding
    authority: AttemptAuthority
    capability: VertexCapability | None = None
    personal_worker: bool = False
    stream: bool = False
    openai_transport: httpx.AsyncBaseTransport | None = None
    vertex_transport: httpx2.AsyncBaseTransport | None = None
    limits: Limits | None = None

    def configuration(self, previous: Mapping[str, Any]) -> dict[str, Any]:
        return {
            **previous,
            "model": self.binding.model,
            "reasoning_effort": self.binding.effort,
        }


@dataclass(frozen=True)
class PaperSelection:
    """Read-only current selection; never a credential or attempt reservation."""

    project: str
    connection_id: str
    family: str
    model: str
    effort: str


SelectionResolver = Callable[[str, str], Awaitable[PaperSelection]]
_selection: ContextVar[SelectionResolver | None] = ContextVar(
    "sigma_paper_selection_resolver", default=None
)


@contextmanager
def use_selection(resolver: SelectionResolver) -> Iterator[None]:
    token = _selection.set(resolver)
    try:
        yield
    finally:
        _selection.reset(token)


async def selection_for(project_id: str, project_path: str) -> PaperSelection | None:
    resolver = _selection.get()
    if resolver is None:
        return None
    selection = await resolver(project_id, project_path)
    if not isinstance(selection, PaperSelection) or selection.project != project_id:
        raise ProjectError("Paper inference selection unavailable.")
    return selection


async def selected_preflight(
    project_id: str, project_path: str
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Read trusted selection without resolving credentials or reserving attempts."""
    selection = await selection_for(project_id, project_path)
    if selection is None:
        return None
    if _resolver.get() is None:
        raise ProjectError("Paper inference admission unavailable.")
    # This is a credential-free identity for the checkpoint, not an auth lease.
    return (
        {
            "identity": selection.connection_id,
            "mode": "admitted",
            "family": selection.family,
        },
        {
            "available": True,
            "binding": selection.connection_id,
            "model": selection.model,
            "reasoning_effort": selection.effort,
        },
    )


Resolver = Callable[[str | None, str | None, str], Awaitable[PaperRoute]]
_resolver: ContextVar[Resolver | None] = ContextVar("sigma_paper_route_resolver", default=None)


@contextmanager
def use_route(resolver: Resolver) -> Iterator[None]:
    """Install an authorized resolver for this operation/task and its children."""
    token = _resolver.set(resolver)
    try:
        yield
    finally:
        _resolver.reset(token)


async def route_for(
    project_id: str | None, project_path: str | None, schema_name: str
) -> PaperRoute | None:
    resolver = _resolver.get()
    if resolver is None:
        if _selection.get() is not None:
            raise ProjectError("Paper inference admission unavailable.")
        return None
    route = await resolver(project_id, project_path, schema_name)
    if not isinstance(route, PaperRoute):
        raise ProjectError("Paper inference admission unavailable.")
    if project_id is not None and route.binding.project != project_id:
        raise ProjectError("Paper inference project binding changed.")
    return route


class _ObserveReceipt:
    """Observe the canonical receipt only after the real authority settles it."""

    def __init__(self, authority: AttemptAuthority) -> None:
        self.authority = authority
        self.receipt: AttemptReceipt | None = None

    async def resolve(self, binding: InferenceBinding) -> CredentialLease:
        return await self.authority.resolve(binding)

    async def before_dispatch(
        self, wire: WireAdmission, lease: CredentialLease, claim_id: str
    ) -> None:
        await self.authority.before_dispatch(wire, lease, claim_id)

    async def finish(
        self, binding: InferenceBinding, receipt: AttemptReceipt, claim_id: str
    ) -> None:
        await self.authority.finish(binding, receipt, claim_id)
        self.receipt = receipt


@dataclass(frozen=True)
class PaperAttempt:
    """Credential-free identity of the physical attempt producing an accepted result."""

    provider: str
    model: str
    effort: str
    attempt_id: str

    @classmethod
    def from_binding(cls, binding: InferenceBinding) -> PaperAttempt:
        return cls(binding.family, binding.model, binding.effort, binding.attempt_id)

    def metadata(self) -> dict[str, str]:
        return asdict(self)


@dataclass(frozen=True)
class PaperResult:
    value: BaseModel
    usage: dict[str, Any]
    attempt: PaperAttempt | None = None


_accepted_attempt: ContextVar[dict[str, str] | None] = ContextVar(
    "sigma_paper_accepted_attempt", default=None
)


@contextmanager
def capture_attempt(sink: dict[str, str]) -> Iterator[None]:
    """Capture one accepted short-draft result, not an admission or retry."""
    sink.clear()
    token = _accepted_attempt.set(sink)
    try:
        yield
    finally:
        _accepted_attempt.reset(token)


def record_accepted_attempt(attempt: PaperAttempt | None) -> None:
    sink = _accepted_attempt.get()
    if sink is not None:
        sink.clear()
        if attempt is not None:
            sink.update(attempt.metadata())


def valid_attempt_metadata(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and set(value) == {"provider", "model", "effort", "attempt_id"}
        and all(isinstance(item, str) and 0 < len(item) <= 256 for item in value.values())
        and value["provider"] in {"openai", "vertex"}
    )


def _wire_model(model: type[BaseModel], schema: dict[str, Any]) -> type[BaseModel]:
    """Supply the existing paper wire schema without altering runtime validation.

    B1 accepts a Pydantic class for native structured output. The derived class
    has the original validators and defaults; only its wire schema is replaced.
    """

    def model_json_schema(_cls: type[BaseModel], **_kwargs: Any) -> dict[str, Any]:
        return deepcopy(schema)

    return type(
        model.__name__,
        (model,),
        {"__module__": model.__module__, "model_json_schema": classmethod(model_json_schema)},
    )


def _effective_limits(
    route: PaperRoute, request: PaperRequest, timeout_seconds: float, max_response_bytes: int
) -> Limits:
    requested = Limits(timeout_seconds, 4_000_000, max_response_bytes, request.max_output_tokens)
    trusted = route.limits
    if trusted is None:
        return requested
    if requested.output_tokens > trusted.output_tokens:
        raise ProjectError("Paper output bound exceeds trusted admission limit.")
    return Limits(
        min(requested.timeout_seconds, trusted.timeout_seconds),
        min(requested.max_request_bytes, trusted.max_request_bytes),
        min(requested.max_response_bytes, trusted.max_response_bytes),
        requested.output_tokens,
    )


async def dispatch(
    route: PaperRoute,
    request: PaperRequest,
    response_model: type[BaseModel],
    timeout_seconds: float,
    max_response_bytes: int,
    *,
    on_output_delta: Callable[[], Awaitable[None]] | None = None,
    on_text_delta: Callable[[str], None] | None = None,
) -> PaperResult:
    """Dispatch once under the canonical binding; never retry or switch routes."""
    binding = route.binding
    if request.model != binding.model or request.effort != binding.effort:
        raise ProjectError("Paper model binding changed.")
    limits = _effective_limits(route, request, timeout_seconds, max_response_bytes)
    observer = _ObserveReceipt(route.authority)
    activity = asyncio.Event()

    def delta(text: str) -> None:
        if on_text_delta is not None:
            on_text_delta(text)
        activity.set()

    async def invoke() -> BaseModel:
        if binding.family == "openai":
            wire = request.openai_payload()
            if binding.kind == "chatgpt":
                if route.personal_worker:
                    wire.pop("max_output_tokens")
                wire["stream"] = True
                wire["input"] = [{"role": "user", "content": request.input_text}]
            elif route.stream:
                wire["stream"] = True
            raw = await dispatch_openai(
                prepare_openai(binding, wire, limits, personal_worker=route.personal_worker),
                limits=limits,
                authority=observer,
                transport=route.openai_transport,
                on_text_delta=delta,
            )
            texts = [
                part["text"]
                for item in raw["output"]
                if item.get("type") == "message"
                for part in item["content"]
                if part.get("type") == "output_text"
            ]
            if len(texts) != 1:
                raise ProjectError("Provider returned no single structured paper response.")
            return response_model.model_validate_json(texts[0])
        if route.capability is None:
            raise ProjectError("Paper Vertex capability unavailable.")
        result = await dispatch_vertex(
            binding,
            capability=route.capability,
            messages=[
                ModelRequest(
                    parts=[
                        SystemPromptPart(request.instructions),
                        UserPromptPart(request.input_text),
                    ]
                )
            ],
            schema=_wire_model(response_model, request.schema),
            limits=limits,
            authority=observer,
            stream=route.stream,
            on_text_delta=delta,
            transport=route.vertex_transport,
        )
        return response_model.model_validate(result.model_dump())

    async def report_activity() -> None:
        assert on_output_delta is not None
        while True:
            await activity.wait()
            activity.clear()
            await on_output_delta()

    # Bridge B1's synchronous text deltas to the existing asynchronous
    # paper progress callback, coalescing activity without accumulating text.
    task = asyncio.create_task(invoke())
    progress = asyncio.create_task(report_activity()) if on_output_delta is not None else None
    try:
        if progress is not None:
            done, _ = await asyncio.wait((task, progress), return_when=asyncio.FIRST_COMPLETED)
            if progress in done:
                await progress
        result = await task
        if progress is not None:
            progress.cancel()
            await asyncio.gather(progress, return_exceptions=True)
        if on_output_delta is not None:
            await on_output_delta()
    finally:
        if progress is not None:
            progress.cancel()
        if not task.done():
            task.cancel()
        await asyncio.gather(
            *([task, progress] if progress is not None else [task]), return_exceptions=True
        )

    usage: dict[str, Any] = {"usage_status": "unavailable"}
    receipt = observer.receipt
    if receipt is not None:
        measured = receipt.usage
        if measured.invalid:
            usage["usage_status"] = "invalid"
        elif receipt.state == "terminal":
            counts = {
                name: count
                for name, count in (
                    ("input_tokens", measured.input_tokens),
                    ("output_tokens", measured.output_tokens),
                    ("cached_input_tokens", measured.cached_input_tokens),
                    ("reasoning_output_tokens", measured.reasoning_output_tokens),
                )
                if count is not None
            }
            usage.update(counts)
            if counts:
                usage["usage_status"] = (
                    "measured" if {"input_tokens", "output_tokens"} <= counts.keys() else "partial"
                )
        # B4 owns provider-specific tariff/accounting. Do not estimate a
        # Vertex charge using historical OpenAI prices, or invent zero usage.
    return PaperResult(result, usage, PaperAttempt.from_binding(binding))


def replace_usage(sink: dict[str, Any], observation: Mapping[str, Any]) -> None:
    """Replace only attempt-owned accounting, retaining unrelated caller metadata."""
    for key in (
        "input_tokens",
        "output_tokens",
        "cached_input_tokens",
        "reasoning_output_tokens",
        "estimated_cost_usd",
        "usage_status",
        "accepted_attempt",
    ):
        sink.pop(key, None)
    sink.update(observation)
