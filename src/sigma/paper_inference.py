"""Paper-only adapter seam; production admission is owned by B4.

The installed resolver is trusted task-local server code, never request data.
No resolver means the unchanged legacy paper transport. An installed resolver
must return an admitted route or fail closed; it cannot request legacy fallback.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager, contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import asdict, dataclass
from typing import Any, Literal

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
    UsageObservation,
    WireAdmission,
    dispatch_openai,
    openai_reasoning_payload,
    prepare_openai,
)
from sigma.inference_vertex import VertexCapability, dispatch_vertex
from sigma.projects import ProjectError
from sigma.reasoning_modes import assert_effective_reasoning_mode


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


@dataclass(frozen=True)
class PaperAuxiliaryIdentity:
    """An immutable PDF operation, never a generation run or a payer identity."""

    kind: Literal["score", "eli5", "preview"]
    project_id: str
    path: str
    paper_id: str
    pdf_sha256: str
    operation_id: str


def require_auxiliary_intent(identity: PaperAuxiliaryIdentity) -> None:
    """Recheck the domain's durable operation marker under the caller's project fence."""
    from sigma import paper_eli5, paper_preview_markdown, paper_scores, papers

    record = papers._read_one(identity.path, identity.paper_id)
    if (
        record.get("project_id") != identity.project_id
        or record.get("pdf_sha256") != identity.pdf_sha256
        or not papers._valid_pdf_file(identity.path, record)
    ):
        raise ProjectError("Paper auxiliary artifact changed.")
    if identity.kind == "eli5":
        paper_eli5.require_auxiliary_intent(identity)
        if paper_eli5.cached(record) is not None:
            raise ProjectError("Paper explanation is already saved.")
    elif identity.kind == "score":
        attempt = paper_scores._read_attempt(identity.path, identity.paper_id)
        if (
            attempt is None
            or attempt.get("project_id") != identity.project_id
            or attempt.get("pdf_sha256") != identity.pdf_sha256
            or attempt.get("attempt_id") != identity.operation_id
            or attempt.get("status") != "started"
            or attempt.get("rubric_version") != paper_scores.RUBRIC_VERSION
        ):
            raise ProjectError("Paper scoring intent changed.")
    elif identity.kind == "preview":
        paper_preview_markdown.require_auxiliary_intent(identity)
    else:
        raise ProjectError("Paper auxiliary operation unavailable.")


def auxiliary_schema(identity: PaperAuxiliaryIdentity) -> str:
    return {
        "score": "sigma_paper_score_v4",
        "eli5": "sigma_paper_eli5_v2",
        "preview": "sigma_paper_preview_markdown",
    }[identity.kind]


def require_settled_preview(identity: PaperAuxiliaryIdentity, usage: Mapping[str, Any]) -> None:
    """Require a real joined, non-conflicting receipt for the accepted preview."""
    from sigma import cloud_research, cloud_workspaces

    attempt = usage.get("accepted_attempt")
    workspace = cloud_workspaces.current()
    if attempt is None or not valid_attempt_metadata(attempt) or workspace is None:
        raise ProjectError("Paper preview receipt requires reconciliation.")
    with cloud_research._transaction() as db:
        row = db.execute(
            "SELECT p.state,p.conflict,p.receipt_digest,p.charged_units,c.status,"
            "r.state,r.invalid,p.observed_input,p.observed_output,r.input_tokens,r.output_tokens "
            "FROM provider_attempts_v1 p JOIN calls c ON c.call_id=p.attempt_id "
            "AND c.workspace_id=p.workspace_id AND c.session_id=p.job_id "
            "JOIN provider_receipt_evidence_v1 r ON r.attempt_id=p.attempt_id "
            "AND r.digest=p.receipt_digest "
            "JOIN admitted_auxiliary_jobs_v1 a ON a.job_id=p.job_id "
            "AND a.workspace_id=p.workspace_id AND a.operation_id=p.operation_id "
            "WHERE p.attempt_id=? AND p.family=? AND p.model=? AND p.effort=? "
            "AND a.workspace_id=? AND a.owner=? "
            "AND a.project_id=? AND a.kind='preview' AND a.operation_id=?",
            (
                attempt["attempt_id"],
                attempt["provider"],
                attempt["model"],
                attempt["effort"],
                workspace.workspace_id,
                workspace.verified_subject,
                identity.project_id,
                identity.operation_id,
            ),
        ).fetchone()
        if (
            row is None
            or tuple(row)[:2] != ("settled", 0)
            or row[2] is None
            or row[3] is None
            or row[3] < 0
            or tuple(row)[4:7] != ("usage_estimated", "terminal", 0)
            or row[7] is None
            or row[8] is None
            or tuple(row)[7:9] != tuple(row)[9:11]
        ):
            raise ProjectError("Paper preview receipt requires reconciliation.")


AuxiliaryLifecycle = Callable[[PaperAuxiliaryIdentity], AbstractAsyncContextManager[Resolver]]


@dataclass(frozen=True)
class PaperAuxiliaryAdmission:
    """Server-owned selection and lifecycle installed by the actual task owner."""

    selection: SelectionResolver
    lifecycle: AuxiliaryLifecycle

    async def preflight(
        self, project_id: str, path: str, expected_binding: str
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        with use_selection(self.selection):
            selected = await selection_for(project_id, path)
        if selected is None or selected.connection_id != expected_binding:
            raise ProjectError("AI connection changed. Reopen the paper and retry.")
        return {
            "identity": selected.connection_id,
            "mode": "admitted",
            "family": selected.family,
        }, {
            "available": True,
            "binding": selected.connection_id,
            "model": selected.model,
            "reasoning_effort": selected.effort,
        }

    @asynccontextmanager
    async def scope(self, identity: PaperAuxiliaryIdentity, expected_binding: str):
        async with self.lifecycle(identity) as resolve:

            async def exact_route(
                project_id: str | None, path: str | None, schema: str
            ) -> PaperRoute:
                expected_schema = auxiliary_schema(identity)
                if (project_id, path, schema) != (
                    identity.project_id,
                    identity.path,
                    expected_schema,
                ):
                    raise ProjectError("Paper auxiliary operation changed.")
                route = await resolve(project_id, path, schema)
                if (
                    not isinstance(route, PaperRoute)
                    or route.binding.project != identity.project_id
                    or route.binding.operation_id != identity.operation_id
                    or route.binding.connection_id != expected_binding
                ):
                    raise ProjectError("Paper auxiliary execution binding changed.")
                return route

            with use_selection(self.selection), use_route(exact_route):
                yield


@dataclass(frozen=True)
class PaperAutomaticScoreIdentity:
    """Permit only scoring of the already published artifact in this run."""

    project_id: str
    path: str
    run_id: str
    paper_id: str
    pdf_sha256: str


_automatic_score: ContextVar[PaperAutomaticScoreIdentity | None] = ContextVar(
    "sigma_paper_automatic_score", default=None
)


@contextmanager
def automatic_score_scope(identity: PaperAutomaticScoreIdentity) -> Iterator[None]:
    token = _automatic_score.set(identity)
    try:
        yield
    finally:
        _automatic_score.reset(token)


def current_automatic_score() -> PaperAutomaticScoreIdentity | None:
    return _automatic_score.get()


def has_admitted_route() -> bool:
    return _resolver.get() is not None


def require_projectless_legacy() -> None:
    """A standalone PDF has no project-scoped payer or admitted execution identity."""
    if _resolver.get() is not None or _selection.get() is not None:
        raise ProjectError("Projectless paper scoring has no admitted project authority.")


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


@dataclass
class DispatchBoundary:
    """Live-process witness; absence after a crash is never proof of safety."""

    entered: bool = False


_dispatch_boundary: ContextVar[DispatchBoundary | None] = ContextVar(
    "sigma_paper_dispatch_boundary", default=None
)


@contextmanager
def observe_dispatch_boundary() -> Iterator[DispatchBoundary]:
    boundary = DispatchBoundary()
    token = _dispatch_boundary.set(boundary)
    try:
        yield boundary
    finally:
        _dispatch_boundary.reset(token)


class _ObserveReceipt:
    """Observe the canonical receipt only after the real authority settles it."""

    def __init__(self, authority: AttemptAuthority) -> None:
        self.authority = authority
        self.receipt: AttemptReceipt | None = None
        self.claim: tuple[InferenceBinding, str] | None = None
        self.settled_claim: tuple[InferenceBinding, str] | None = None

    @property
    def gateway_adapter(self):
        return getattr(self.authority, "gateway_adapter", None)

    @property
    def gateway_candidate_efforts(self):
        return getattr(self.authority, "gateway_candidate_efforts", ())

    async def resolve(self, binding: InferenceBinding) -> CredentialLease:
        return await self.authority.resolve(binding)

    async def before_dispatch(
        self, wire: WireAdmission, lease: CredentialLease, claim_id: str
    ) -> None:
        boundary = _dispatch_boundary.get()
        if boundary is not None:
            boundary.entered = True
        await self.authority.before_dispatch(wire, lease, claim_id)
        self.claim = (wire.binding, claim_id)

    async def finish(
        self, binding: InferenceBinding, receipt: AttemptReceipt, claim_id: str
    ) -> None:
        await self.authority.finish(binding, receipt, claim_id)
        self.receipt = receipt
        self.settled_claim = (binding, claim_id)


@dataclass(frozen=True)
class PaperAttempt:
    """Credential-free identity of the physical attempt producing an accepted result."""

    provider: str
    model: str
    effort: str
    attempt_id: str
    funding: str | None = None
    connection_id: str | None = None
    usage: UsageObservation | None = None
    # Only an authenticated, settled Pro response adds this historical field.
    reasoning_mode: Literal["pro"] | None = None
    observed_served_model: str | None = None
    observed_served_effort: str | None = None

    @classmethod
    def from_binding(
        cls,
        binding: InferenceBinding,
        usage: UsageObservation | None = None,
        *,
        receipt: AttemptReceipt | None = None,
        response: Mapping[str, Any] | None = None,
    ) -> PaperAttempt:
        confirmed: Literal["pro"] | None = None
        observed_served_model = None
        observed_served_effort = None
        if binding.family == "gateway":
            if (
                receipt is None
                or receipt.state != "terminal"
                or receipt.usage != usage
                or not binding.permits_served_model(receipt.observed_served_model)
                or not receipt.observed_served_effort
            ):
                raise ProjectError("Paper gateway provenance requires its exact settled candidate.")
            observed_served_model = receipt.observed_served_model
            observed_served_effort = receipt.observed_served_effort
        if binding.reasoning_mode == "pro":
            if (
                receipt is None
                or receipt.state != "terminal"
                or receipt.usage != usage
                or response is None
                or response.get("status") != "completed"
                or response.get("model") != binding.model
            ):
                raise ProjectError("Paper Pro provenance requires a settled completed response.")
            try:
                assert_effective_reasoning_mode(binding.reasoning_mode, response)
            except ValueError as exc:
                raise ProjectError(
                    "Paper Pro provenance requires confirmed reasoning mode."
                ) from exc
            confirmed = "pro"
        return cls(
            binding.family,
            binding.model,
            binding.effort,
            binding.attempt_id,
            binding.funding,
            binding.connection_id,
            usage,
            confirmed,
            observed_served_model,
            observed_served_effort,
        )

    def metadata(self) -> dict[str, Any]:
        # Preserve the legacy shape when historical attribution was never recorded.
        result = asdict(self)
        # Avoid changing the historical paper metadata when the optional
        # gateway cache-write bucket was not actually observed.
        if (
            isinstance(result.get("usage"), dict)
            and result["usage"].get("cache_write_input_tokens") is None
        ):
            result["usage"].pop("cache_write_input_tokens", None)
        if self.reasoning_mode is None:
            result.pop("reasoning_mode")
        if self.observed_served_model is None and self.observed_served_effort is None:
            result.pop("observed_served_model", None)
            result.pop("observed_served_effort", None)
        if self.funding is None and self.connection_id is None and self.usage is None:
            for key in ("funding", "connection_id", "usage"):
                result.pop(key)
        return result


@dataclass(frozen=True)
class PaperResult:
    value: BaseModel
    usage: dict[str, Any]
    attempt: PaperAttempt | None = None


_accepted_attempt: ContextVar[dict[str, Any] | None] = ContextVar(
    "sigma_paper_accepted_attempt", default=None
)


@contextmanager
def capture_attempt(sink: dict[str, Any]) -> Iterator[None]:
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
    """Validate descriptive history, never a routing or funding authorization."""
    legacy = {"provider", "model", "effort", "attempt_id"}
    attributed = legacy | {"funding", "connection_id", "usage"}
    gateway_attributed = attributed | {"observed_served_model", "observed_served_effort"}
    if (
        not isinstance(value, dict)
        or set(value)
        not in (legacy, attributed, attributed | {"reasoning_mode"}, gateway_attributed)
        or not all(isinstance(value[key], str) and 0 < len(value[key]) <= 256 for key in legacy)
        or value["provider"] not in {"openai", "vertex", "gateway"}
    ):
        return False
    if value["provider"] == "gateway":
        if set(value) != gateway_attributed or not all(
            isinstance(value[key], str) and 0 < len(value[key]) <= 256
            for key in ("observed_served_model", "observed_served_effort")
        ):
            return False
    elif "observed_served_model" in value or "observed_served_effort" in value:
        return False
    if set(value) == legacy:
        return True
    funding = value["funding"]
    allowed = {"personal", "sponsored", "api_key"}
    if value["provider"] == "vertex":
        allowed = {"google_project"}
    elif value["provider"] == "gateway":
        allowed = {"api_key"}
    if (
        not isinstance(funding, str)
        or funding not in allowed
        or not isinstance(value["connection_id"], str)
        or not 0 < len(value["connection_id"]) <= 256
    ):
        return False
    if "reasoning_mode" in value and (
        value["reasoning_mode"] != "pro"
        or value["provider"] != "openai"
        or funding not in {"sponsored", "api_key"}
    ):
        return False
    usage = value["usage"]
    if usage is None:
        return True
    counts = {"input_tokens", "output_tokens", "cached_input_tokens", "reasoning_output_tokens"}
    allowed_usage_keys = counts | {"invalid"}
    if isinstance(usage, dict) and "cache_write_input_tokens" in usage:
        allowed_usage_keys.add("cache_write_input_tokens")
    if (
        not isinstance(usage, dict)
        or set(usage) != allowed_usage_keys
        or type(usage["invalid"]) is not bool
        or any(
            usage[key] is not None and (type(usage[key]) is not int or usage[key] < 0)
            for key in allowed_usage_keys - {"invalid"}
        )
    ):
        return False
    child_buckets = [
        ("cached_input_tokens", "input_tokens"),
        ("reasoning_output_tokens", "output_tokens"),
    ]
    if "cache_write_input_tokens" in usage:
        child_buckets.append(("cache_write_input_tokens", "input_tokens"))
    if not all(
        usage[child] is None or (usage[parent] is not None and usage[child] <= usage[parent])
        for child, parent in child_buckets
    ):
        return False
    return (
        "cache_write_input_tokens" not in usage
        or usage["cache_write_input_tokens"] is None
        or usage["cached_input_tokens"] is None
        or usage["cache_write_input_tokens"] + usage["cached_input_tokens"]
        <= usage["input_tokens"]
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
    route: PaperRoute, payload: Mapping[str, Any], timeout_seconds: float, max_response_bytes: int
) -> Limits:
    requested = Limits(timeout_seconds, 4_000_000, max_response_bytes, payload["max_output_tokens"])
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
    payload: dict[str, Any],
    response_model: type[BaseModel],
    timeout_seconds: float,
    max_response_bytes: int,
    *,
    on_output_delta: Callable[[], Awaitable[None]] | None = None,
    on_text_delta: Callable[[str], None] | None = None,
) -> PaperResult:
    """Dispatch once under the canonical binding; never retry or switch routes."""
    binding = route.binding
    if payload["model"] != binding.model or payload["reasoning"]["effort"] != binding.effort:
        raise ProjectError("Paper model binding changed.")
    limits = _effective_limits(route, payload, timeout_seconds, max_response_bytes)
    observer = _ObserveReceipt(route.authority)
    activity = asyncio.Event()
    authenticated_response: dict[str, Any] | None = None

    def delta(text: str) -> None:
        if on_text_delta is not None:
            on_text_delta(text)
        activity.set()

    async def invoke() -> BaseModel:
        nonlocal authenticated_response
        if binding.family in ("openai", "gateway"):
            wire = deepcopy(payload)
            if "mode" in wire["reasoning"] and wire["reasoning"]["mode"] != binding.reasoning_mode:
                raise ProjectError("Paper reasoning mode binding changed.")
            wire["reasoning"] = openai_reasoning_payload(binding)
            if binding.kind == "chatgpt":
                if route.personal_worker:
                    wire.pop("max_output_tokens")
                wire["stream"] = True
                wire["input"] = [{"role": "user", "content": payload["input"]}]
            elif route.stream or binding.family == "gateway":
                wire["stream"] = True
            raw = await dispatch_openai(
                prepare_openai(binding, wire, limits, personal_worker=route.personal_worker),
                limits=limits,
                authority=observer,
                transport=route.openai_transport,
                on_text_delta=delta,
            )
            authenticated_response = raw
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
                        SystemPromptPart(payload["instructions"]),
                        UserPromptPart(payload["input"]),
                    ]
                )
            ],
            schema=_wire_model(response_model, payload["text"]["format"]["schema"]),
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
    if binding.reasoning_mode == "pro" and (
        observer.claim is None
        or observer.claim[0] != binding
        or observer.claim != observer.settled_claim
    ):
        raise ProjectError("Paper Pro provenance requires the original settled claim.")
    attempt = PaperAttempt.from_binding(
        binding,
        receipt.usage if receipt else None,
        receipt=receipt,
        response=authenticated_response,
    )
    return PaperResult(result, usage, attempt)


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
