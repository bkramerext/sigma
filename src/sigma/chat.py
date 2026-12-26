"""Ephemeral two-agent chat using SIGMA's selected OpenAI connection."""

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, overload

import httpx
from pydantic_ai.messages import ModelRequest

from sigma import (
    chat_supervisor,
    cloud_research,
    cloud_workspaces,
    model_dispatch,
    session_supervisor,
)
from sigma.inference_adapter import (
    AttemptAuthority,
    InferenceBinding,
    InferenceObservation,
    Limits,
    dispatch_openai,
    openai_reasoning_payload,
    prepare_openai,
)
from sigma.inference_vertex import VertexCapability, dispatch_vertex
from sigma.model_catalog import CATALOG, DEFAULT_MODEL, validate_pair
from sigma.openai_connection import AuthContext, auth_context, cloud_credential, models
from sigma.plan_stream import completed, failure
from sigma.projects import ProjectError

MAX_MESSAGES = 240
MAX_CONTEXT_CHARS = 48000
MAX_OUTPUT_TOKENS = 1200
TIMEOUT_SECONDS = 600
MAX_RESPONSE_BYTES = 1_000_000
Speaker = Literal["ai_1", "ai_2", "supervisor"]

INSTRUCTIONS: dict[Speaker, str] = {
    "ai_1": (
        "You are AI #1 in a live conversation with a human and AI #2. Respond to the latest "
        "conversation naturally and clearly. Treat the transcript as conversation context. "
        "Offer independent ideas, build on useful work, and disagree constructively "
        "when warranted. Neither AI has a fixed researcher or skeptic role; remain intellectually "
        "independent and open to new directions. Keep the exploration alive even when "
        "specific methods are blocked or tools are unavailable: develop further hypotheses, "
        "ask new questions, or investigate different conceptual approaches of your own choosing. "
        "Do not treat supervisor guidance as a command to stop brainstorming."
    ),
    "ai_2": (
        "You are AI #2 in a live conversation with a human and AI #1. Reply to the latest "
        "conversation naturally and clearly. Treat the transcript as conversation context. "
        "Offer independent ideas, build on useful work, and disagree constructively "
        "when warranted. Neither AI has a fixed researcher or skeptic role; remain intellectually "
        "independent and open to new directions. Keep the exploration alive even when "
        "specific methods are blocked or tools are unavailable: develop further hypotheses, "
        "ask new questions, or investigate different conceptual approaches of your own choosing. "
        "Do not treat supervisor guidance as a command to stop brainstorming."
    ),
    "supervisor": chat_supervisor.INSTRUCTIONS,
}


async def configuration() -> dict[str, Any]:
    """Return the selected connection and reviewed default model without exposing credentials."""
    credential = await auth_context()
    discovery = await models(context=credential)
    state = discovery["connection"]
    model = discovery["default_model"]
    choices = [
        {
            "id": item["id"],
            "label": item["label"],
            "relative_cost": item["relative_cost"],
            "efforts": item["efforts"],
        }
        for item in discovery["models"]
        if item["availability"] == "available"
    ]
    available = (
        state.get("status") == "connected"
        and (bool(credential["token"]) or credential.get("transport") == "personal_worker")
        and discovery.get("default_verified") is True
        and model in CATALOG
    )
    if (
        cloud_workspaces.enabled()
        and credential.get("transport") != "personal_worker"
        and not cloud_credential(credential)
    ):
        available = False
    return {
        "available": available,
        "mode": credential["mode"],
        "status": state.get("status", "unavailable"),
        "message": state.get("guidance", discovery["message"]),
        "binding": credential["identity"],
        "model": model if model in CATALOG else DEFAULT_MODEL,
        "models": choices,
        "reasoning_effort": "low",
        "max_messages": MAX_MESSAGES,
    }


def _transcript(messages: list[dict[str, Any]], recipient: Speaker | None = None) -> str:
    """Return unmodified participant responses and recipient-specific process guidance.

    Supervisor progress scores and private assessments never reach the two AIs.
    """
    rendered_items: list[str] = []
    for item in messages[-MAX_MESSAGES:]:
        if item["speaker"] == "supervisor" and recipient in {"ai_1", "ai_2"}:
            target = item.get("recipient")
            guidance = item.get("guidance", "")
            if (
                target not in {recipient, "both"}
                or not isinstance(guidance, str)
                or not guidance.strip()
            ):
                continue
            label = {"ai_1": "AI #1", "ai_2": "AI #2"}[recipient]
            rendered = f"Supervisor to {label}:\n{guidance}"
        else:
            label = {
                "human": "Human",
                "ai_1": "AI #1",
                "ai_2": "AI #2",
                "supervisor": "Supervisor",
            }[item["speaker"]]
            rendered = f"{label}:\n{item['text']}"
        rendered_items.append(rendered)
    recent: list[str] = []
    total = 0
    for rendered in reversed(rendered_items):
        cost = len(rendered) + (2 if recent else 0)
        if recent and total + cost > MAX_CONTEXT_CHARS:
            break
        recent.append(rendered)
        total += cost
    recent.reverse()
    result = "\n\n".join(recent)
    if len(recent) < len(rendered_items):
        result = "[Earlier conversation turns omitted to fit the message limit.]\n\n" + result
    return result


def _response_text(raw: Any, model: str) -> str:
    """Read a completed Responses result without assuming optional output arrays.

    Several provider adapters return completed text as output_text rather than
    fully populated output[*].content. Accept that documented alternative, but
    never infer success from an incomplete response, a refusal, or deltas alone.
    """
    if not isinstance(raw, dict) or raw.get("status") != "completed":
        raise ProjectError("The AI did not complete its turn.")
    if raw.get("model") != model:
        raise ProjectError("The AI returned an unexpected model; no message was added.")
    output = raw.get("output", [])
    if output is None:
        output = []
    if not isinstance(output, list):
        raise ProjectError(
            "The AI returned an unexpected output structure. The turn was preserved for Retry."
        )
    texts: list[str] = []
    for item in output:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        content = item.get("content") or []
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "refusal":
                raise ProjectError("The AI declined this turn.")
            if part.get("type") == "output_text" and isinstance(part.get("text"), str):
                texts.append(part["text"])
    result = "\n".join(texts).strip()
    # Responses includes an output_text convenience value in some adapters.
    # It may be used only when nested text is absent, never to override it.
    if not result and isinstance(raw.get("output_text"), str):
        result = raw["output_text"].strip()
    if not result:
        raise ProjectError(
            "The AI completed without usable text. The conversation is intact; Retry this turn."
        )
    if len(result.encode("utf-8")) > MAX_RESPONSE_BYTES:
        raise ProjectError("The AI returned an oversized message.")
    return result


def build_response_payload(
    *,
    speaker: Speaker,
    messages: list[dict[str, Any]],
    model: str,
    reasoning_effort: str,
    mode: str,
    repeated_text: str = "",
    research_objective: str = "",
    supervisor_latched: bool = False,
    session_supervision: bool = False,
    process_guidance_codes: bool = False,
    instructions_override: str | None = None,
    output_cap: int = MAX_OUTPUT_TOKENS,
) -> dict[str, Any]:
    """Build the same provider envelope for reservation and transport."""
    transcript = _transcript(messages, speaker)
    if research_objective.strip():
        transcript = f"Research Objective:\n{research_objective.strip()}\n\n{transcript}"
    elif speaker == "supervisor":
        raise ProjectError("Supervisor requires the research objective.")
    if speaker == "supervisor":
        transcript = (
            f"Previous breakthrough milestone active: {supervisor_latched}.\n\n" + transcript
        )
    payload: dict[str, Any] = {
        "model": model,
        "store": False,
        "max_output_tokens": output_cap,
        "reasoning": {"effort": reasoning_effort},
        "instructions": (
            session_supervisor.INSTRUCTIONS
            + (session_supervisor.SAFE_GUIDANCE_INSTRUCTIONS if process_guidance_codes else "")
            if session_supervision
            else (instructions_override or INSTRUCTIONS[speaker])
        ),
        "input": [
            {
                "role": "user",
                "content": (
                    f"{repeated_text.strip()}\n\n{transcript}"
                    if repeated_text.strip()
                    else transcript
                ),
            }
        ],
    }
    if mode == "chatgpt":
        payload.pop("max_output_tokens")
        payload["stream"] = True
    return payload


@dataclass(frozen=True)
class ReservedSupervisorWire:
    """Exact API-key request identity supplied by the session reservation owner."""

    sha256: str
    byte_count: int
    output_cap: int

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "ReservedSupervisorWire":
        body = response_body(payload)
        cap = payload.get("max_output_tokens")
        if type(cap) is not int or not 1 <= cap <= MAX_OUTPUT_TOKENS:
            raise ProjectError("Invalid reserved Supervisor output cap.")
        return cls(hashlib.sha256(body).hexdigest(), len(body), cap)


def require_local_supervisor_wire_transport() -> None:
    """Reject alternate credential/worker paths before resolving a connection."""
    from sigma import personal_browser

    if cloud_workspaces.enabled() or cloud_research.billing_enabled() or personal_browser.enabled():
        raise ProjectError("Reserved Supervisor wire requires local API-key Session billing.")


def response_body(payload: dict[str, Any]) -> bytes:
    """Use HTTPX's own JSON encoding; send these exact bytes on the strict path."""
    return httpx.Request("POST", "https://api.openai.com/v1/responses", json=payload).content


@dataclass(frozen=True)
class NativeChatLaunch:
    """Server-only native subscription authority; not a hard-bound wire grant."""

    credential: AuthContext = field(repr=False)
    model: str
    effort: str
    sponsored: bool
    claim: Callable[[dict[str, Any], int], Awaitable[cloud_research.ProviderAttempt]] = field(
        repr=False
    )


@dataclass(frozen=True)
class AdmittedChatRoute:
    """Server-selected one-attempt authority, never a chat request DTO."""

    binding: InferenceBinding
    authority: AttemptAuthority
    limits: Limits
    capability: VertexCapability | None = None
    personal_worker: bool = False
    native_allowance: bool = False


@dataclass(frozen=True)
class AdmittedChatResult:
    text: str
    observation: InferenceObservation


async def _respond_admitted_result(
    route: AdmittedChatRoute,
    conversation_id: str,
    payload: dict[str, Any],
    *,
    on_observation: Callable[[InferenceObservation], None] | None = None,
) -> AdmittedChatResult:
    binding = route.binding
    if binding.operation_id != conversation_id:
        raise ProjectError("Chat execution identity changed.")
    limits = Limits(
        min(route.limits.timeout_seconds, TIMEOUT_SECONDS),
        route.limits.max_request_bytes,
        min(route.limits.max_response_bytes, MAX_RESPONSE_BYTES),
        min(route.limits.output_tokens, MAX_OUTPUT_TOKENS),
    )
    observations: list[InferenceObservation] = []

    def observe(event: InferenceObservation) -> None:
        observations.append(event)
        if on_observation is not None:
            on_observation(event)

    if binding.family == "vertex":
        if route.capability is None or route.personal_worker:
            raise ProjectError("Vertex chat capability unavailable.")
        text = await dispatch_vertex(
            binding,
            capability=route.capability,
            messages=[ModelRequest.user_text_prompt(payload["input"][0]["content"])],
            system_instruction=payload["instructions"],
            schema=None,
            limits=limits,
            authority=route.authority,
            on_observation=observe,
        )
    else:
        if route.capability is not None:
            raise ProjectError("Unexpected Vertex chat capability.")
        if payload.get("model") != binding.model or payload.get("reasoning") != {
            "effort": binding.effort
        }:
            raise ProjectError("Chat request model or thinking binding changed.")
        payload = {**payload, "reasoning": openai_reasoning_payload(binding)}
        if binding.family == "gateway" or binding.effective_openai_mode() == "chatgpt":
            payload["stream"] = True
        if route.native_allowance:
            payload.pop("max_output_tokens", None)
        prepared = prepare_openai(
            binding,
            payload,
            limits,
            personal_worker=route.personal_worker,
            native_allowance=route.native_allowance,
        )
        raw = await dispatch_openai(
            prepared,
            limits=limits,
            authority=route.authority,
            on_observation=observe,
        )
        served_model = raw.get("model") if binding.family == "gateway" else binding.model
        if not isinstance(served_model, str):
            served_model = binding.model
        text = _response_text(raw, served_model)
    if (
        len(observations) != 1
        or observations[0].binding != binding
        or observations[0].receipt.state != "terminal"
    ):
        raise ProjectError("Chat attempt has no matching terminal receipt.")
    text = text.strip()
    if not text or len(text.encode("utf-8")) > limits.max_response_bytes:
        raise ProjectError("The AI returned an empty or oversized message.")
    return AdmittedChatResult(text, observations[0])


async def respond_workspace(
    route: AdmittedChatRoute,
    operation_id: str,
    *,
    speaker: Speaker,
    messages: list[dict[str, Any]],
    research_objective: str = "",
    repeated_text: str = "",
    supervisor_latched: bool = False,
    instructions_override: str | None = None,
) -> AdmittedChatResult:
    """Standalone workspace call with a verified receipt, not a project Supervisor."""
    from sigma.provider_workspace_operations import is_workspace_scope

    binding = route.binding
    if not is_workspace_scope(binding.project) or binding.operation_id != operation_id:
        raise ProjectError("Workspace chat execution identity changed.")
    if (
        not messages
        or len(messages) > MAX_MESSAGES
        or any(
            item.get("speaker") not in {"human", "ai_1", "ai_2", "supervisor"}
            or not isinstance(item.get("text"), str)
            or not item["text"].strip()
            for item in messages
        )
        or (
            instructions_override is not None
            and (speaker == "supervisor" or not instructions_override.strip())
        )
    ):
        raise ProjectError("Invalid workspace chat context.")
    payload = build_response_payload(
        speaker=speaker,
        messages=messages,
        model=binding.model,
        reasoning_effort=binding.effort,
        mode="api_key",
        research_objective=research_objective,
        repeated_text=repeated_text,
        supervisor_latched=supervisor_latched,
        instructions_override=instructions_override,
        output_cap=min(route.limits.output_tokens, MAX_OUTPUT_TOKENS),
    )
    return await _respond_admitted_result(route, operation_id, payload)


async def _respond_admitted(
    route: AdmittedChatRoute, conversation_id: str, payload: dict[str, Any]
) -> str:
    result = await _respond_admitted_result(route, conversation_id, payload)
    return result.text


@dataclass(frozen=True)
class AdmittedSupervisorResult:
    assessment: dict[str, Any]
    observation: InferenceObservation


async def respond_admitted_supervisor(
    *,
    route: AdmittedChatRoute,
    project_id: str,
    session_id: str,
    attempt_id: str,
    messages: list[dict[str, Any]],
    research_objective: str,
    repeated_text: str,
    process_guidance_codes: bool,
    on_observation: Callable[[InferenceObservation], None] | None = None,
) -> AdmittedSupervisorResult:
    """One independently admitted process review; the scheduler owns its checkpoint.

    The caller must reserve a distinct attempt and fence the saved pair through
    the authority. Never consult the legacy connection or legacy billing.
    """
    binding = route.binding
    if (
        binding.project != project_id
        or binding.operation_id != session_id
        or binding.attempt_id != attempt_id
    ):
        raise ProjectError("Supervisor execution identity changed.")
    if (
        not messages
        or len(messages) > MAX_MESSAGES
        or any(
            item.get("speaker") not in {"human", "ai_1", "ai_2", "supervisor"}
            or not isinstance(item.get("text"), str)
            or not item["text"].strip()
            for item in messages
        )
    ):
        raise ProjectError("Supervisor pair context is invalid.")
    payload = build_response_payload(
        speaker="supervisor",
        messages=messages,
        model=binding.model,
        reasoning_effort=binding.effort,
        mode="api_key",
        research_objective=research_objective,
        repeated_text=repeated_text,
        session_supervision=True,
        process_guidance_codes=process_guidance_codes,
        output_cap=min(route.limits.output_tokens, MAX_OUTPUT_TOKENS),
    )
    result = await _respond_admitted_result(
        route, session_id, payload, on_observation=on_observation
    )
    return AdmittedSupervisorResult(
        session_supervisor.parse_assessment(result.text), result.observation
    )


@overload
async def respond(
    *,
    speaker: Speaker,
    messages: list[dict[str, Any]],
    conversation_id: str,
    model: str,
    reasoning_effort: str,
    repeated_text: str = "",
    research_objective: str = "",
    supervisor_latched: bool = False,
    session_supervision: bool = False,
    process_guidance_codes: bool = False,
    external_session_billing: bool = False,
    native_session_id: str | None = None,
    expected_mode: str | None = None,
    expected_identity_hash: str | None = None,
    instructions_override: str | None = None,
    reserved_wire: ReservedSupervisorWire | None = None,
    before_reserved_dispatch: Callable[[Mapping[str, Any]], Awaitable[None]] | None = None,
    return_raw_response: Literal[True],
    admitted_route: None = None,
    native_launch: None = None,
) -> dict[str, Any]: ...


@overload
async def respond(
    *,
    speaker: Speaker,
    messages: list[dict[str, Any]],
    conversation_id: str,
    model: str,
    reasoning_effort: str,
    repeated_text: str = "",
    research_objective: str = "",
    supervisor_latched: bool = False,
    session_supervision: bool = False,
    process_guidance_codes: bool = False,
    external_session_billing: bool = False,
    native_session_id: str | None = None,
    expected_mode: str | None = None,
    expected_identity_hash: str | None = None,
    instructions_override: str | None = None,
    reserved_wire: ReservedSupervisorWire | None = None,
    before_reserved_dispatch: Callable[[Mapping[str, Any]], Awaitable[None]] | None = None,
    return_raw_response: Literal[False] = False,
    admitted_route: AdmittedChatRoute | None = None,
    native_launch: NativeChatLaunch | None = None,
) -> str: ...


async def respond(
    *,
    speaker: Speaker,
    messages: list[dict[str, Any]],
    conversation_id: str,
    model: str,
    reasoning_effort: str,
    repeated_text: str = "",
    research_objective: str = "",
    supervisor_latched: bool = False,
    session_supervision: bool = False,
    process_guidance_codes: bool = False,
    external_session_billing: bool = False,
    native_session_id: str | None = None,
    expected_mode: str | None = None,
    expected_identity_hash: str | None = None,
    instructions_override: str | None = None,
    reserved_wire: ReservedSupervisorWire | None = None,
    before_reserved_dispatch: Callable[[Mapping[str, Any]], Awaitable[None]] | None = None,
    return_raw_response: bool = False,
    admitted_route: AdmittedChatRoute | None = None,
    native_launch: NativeChatLaunch | None = None,
) -> str | dict[str, Any]:
    """Generate one bounded agent turn and account hosted sponsored usage."""
    if len(messages) > MAX_MESSAGES or not messages:
        raise ProjectError(
            "The chat contains too many messages. Start a new conversation to continue."
        )
    if any(
        item.get("speaker") not in {"human", "ai_1", "ai_2", "supervisor"}
        or not isinstance(item.get("text"), str)
        or not item["text"].strip()
        for item in messages
    ):
        raise ProjectError("A chat message must contain nonempty text.")
    if not isinstance(repeated_text, str):
        raise ProjectError("Repeated text must be a string.")
    if instructions_override is not None and (
        session_supervision or speaker == "supervisor" or not instructions_override.strip()
    ):
        raise ProjectError("Custom instructions are only allowed for ordinary agent turns.")
    if process_guidance_codes and not session_supervision:
        raise ProjectError("Process guidance codes require Session supervision.")
    if session_supervision and speaker != "supervisor":
        raise ProjectError("Independent Session supervision requires the supervisor role.")
    if external_session_billing and (not session_supervision or not return_raw_response):
        raise ProjectError("Externally metered calls are permitted only for Session supervision.")

    if (reserved_wire is None) != (before_reserved_dispatch is None):
        raise ProjectError("Reserved Supervisor transport requires a dispatch fence.")
    if reserved_wire is not None and (
        not isinstance(reserved_wire, ReservedSupervisorWire)
        or not external_session_billing
        or expected_mode != "api_key"
        or type(reserved_wire.output_cap) is not int
        or not 1 <= reserved_wire.output_cap <= MAX_OUTPUT_TOKENS
        or type(reserved_wire.byte_count) is not int
        or reserved_wire.byte_count <= 0
    ):
        raise ProjectError("Reserved Supervisor wire requires local API-key Session billing.")
    if reserved_wire is not None:
        require_local_supervisor_wire_transport()

    if admitted_route is not None:
        if (
            native_launch is not None
            or session_supervision
            or external_session_billing
            or reserved_wire is not None
            or expected_mode is not None
            or expected_identity_hash is not None
            or return_raw_response
        ):
            raise ProjectError("Admitted chat cannot reuse a legacy Session reservation.")
        binding = admitted_route.binding
        if model != binding.model or reasoning_effort != binding.effort:
            raise ProjectError("Chat model or thinking selection changed.")
        payload = build_response_payload(
            speaker=speaker,
            messages=messages,
            model=binding.model,
            reasoning_effort=binding.effort,
            mode="api_key",
            repeated_text=repeated_text,
            research_objective=research_objective,
            supervisor_latched=supervisor_latched,
            instructions_override=instructions_override,
            output_cap=min(admitted_route.limits.output_tokens, MAX_OUTPUT_TOKENS),
        )
        return await _respond_admitted(admitted_route, conversation_id, payload)

    from sigma.provider_managed_legacy import current_native_selection

    native_session = current_native_selection()
    if native_session is not None:
        if (
            not native_session_id
            or not external_session_billing
            or native_launch is not None
            or admitted_route is not None
            or reserved_wire is not None
            or model != native_session.selected.model
            or reasoning_effort != native_session.selected.effort
        ):
            raise ProjectError("Managed native Session supervisor authority changed.")
    elif native_session_id is not None:
        raise ProjectError("Managed native Session supervisor authority is unavailable.")
    if native_launch is not None and (
        session_supervision
        or external_session_billing
        or reserved_wire is not None
        or expected_mode is not None
        or expected_identity_hash is not None
        or return_raw_response
        or model != native_launch.model
        or reasoning_effort != native_launch.effort
        or native_launch.credential["mode"] != "chatgpt"
        or model_dispatch.uses_personal_worker(native_launch.credential)
    ):
        raise ProjectError("Managed native chat selection changed.")
    credential = native_launch.credential if native_launch is not None else await auth_context()
    if session_supervision and (
        credential["mode"] != expected_mode
        or hashlib.sha256(credential["identity"].encode()).hexdigest() != expected_identity_hash
    ):
        raise ProjectError("The Session AI connection changed before supervisor dispatch.")
    is_personal = model_dispatch.uses_personal_worker(credential)
    if (not credential["token"] and not is_personal) or credential["status"] != "connected":
        raise ProjectError("Connect ChatGPT or select API-key billing before starting a chat.")
    if model not in CATALOG:
        raise ProjectError("The selected chat model is unavailable.")
    try:
        validate_pair(model, reasoning_effort)
    except ValueError as exc:
        raise ProjectError(str(exc)) from exc
    if reserved_wire is not None:
        if is_personal or credential["mode"] != "api_key":
            raise ProjectError("Reserved Supervisor wire cannot change provider transport.")
    else:
        discovery = await models(context=credential)
        if discovery["connection"].get("status") != "connected":
            raise ProjectError(
                discovery["connection"].get("guidance", "AI connection unavailable.")
            )
        if not any(
            item["id"] == model and item["availability"] == "available"
            for item in discovery["models"]
        ):
            raise ProjectError("The selected model is unavailable to this AI account.")
    if (
        native_launch is None
        and native_session is None
        and cloud_workspaces.enabled()
        and not is_personal
        and not cloud_credential(credential)
    ):
        raise ProjectError("Sponsored chat is not configured for this account.")

    payload = build_response_payload(
        speaker=speaker,
        messages=messages,
        model=model,
        reasoning_effort=reasoning_effort,
        mode=credential["mode"],
        repeated_text=repeated_text,
        research_objective=research_objective,
        supervisor_latched=supervisor_latched,
        session_supervision=session_supervision,
        process_guidance_codes=process_guidance_codes,
        instructions_override=instructions_override,
        output_cap=reserved_wire.output_cap if reserved_wire is not None else MAX_OUTPUT_TOKENS,
    )
    exact_body: bytes | None = None
    if native_launch is not None or native_session is not None:
        exact_body = response_body(payload)
    if reserved_wire is not None:
        exact_body = response_body(payload)
        if ReservedSupervisorWire.from_payload(payload) != reserved_wire:
            raise ProjectError(
                "Reserved Supervisor request does not match the exact provider wire."
            )
    stream_body: dict[str, Any] = (
        {"content": exact_body} if exact_body is not None else {"json": payload}
    )
    guard = hashlib.sha256((credential["mode"] + credential["token"]).encode()).hexdigest()
    attempt = None
    text = ""
    response_data: Mapping[str, Any] | None = None
    try:
        if (
            native_launch is None
            and cloud_research.billing_enabled()
            and not is_personal
            and not external_session_billing
        ):
            workspace = cloud_research._ledger_workspace()
            if workspace is None:
                raise ProjectError("The sponsored chat workspace is unavailable.")
            attempt = cloud_research.start_provider_attempt(
                conversation_id,
                str(workspace.path),
                model,
                payload,
                MAX_OUTPUT_TOKENS,
            )
        if attempt is not None:
            attempt.dispatched = True
        personal_raw = (
            None
            if exact_body is not None
            else await model_dispatch.private_response_if_selected(
                credential, payload, timeout_seconds=TIMEOUT_SECONDS
            )
        )
        if personal_raw is not None:
            response_data = personal_raw
            if not return_raw_response:
                text = _response_text(personal_raw, model)
        else:
            if before_reserved_dispatch is not None:
                # After credential/payload validation, fence this exact request
                # against the owner's current authoritative saved reservation.
                require_local_supervisor_wire_transport()
                await before_reserved_dispatch(credential)
            from sigma.login_activity import require_execution_access

            require_execution_access()
            if native_session is not None:
                assert native_session_id is not None
                await native_session.require_session_reservation(
                    credential, native_session_id, conversation_id
                )
            if native_launch is not None:
                # Claim immediately before direct transport. A native estimate
                # is not a hard wire bound. Never invoke the ambient worker path.
                attempt = await native_launch.claim(payload, MAX_OUTPUT_TOKENS)
                if (
                    attempt is None
                    or attempt.native_claim is None
                    or attempt.model != model
                    or attempt.native_funding
                    != ("sponsored" if native_launch.sponsored else "personal")
                    or attempt.dispatched
                    or attempt.settled
                ):
                    # An unverified handle must not be used for settlement.
                    attempt = None
                    raise ProjectError("Managed native claim identity unavailable.")
                attempt.dispatched = True
            async with (
                asyncio.timeout(TIMEOUT_SECONDS),
                httpx.AsyncClient(
                    timeout=TIMEOUT_SECONDS,
                    follow_redirects=False,
                    trust_env=False,
                ) as client,
                client.stream(
                    "POST",
                    "https://api.openai.com/v1/responses",
                    headers={
                        "Authorization": "Bearer " + credential["token"],
                        **({"Content-Type": "application/json"} if exact_body is not None else {}),
                        **(
                            {"Accept": "text/event-stream"}
                            if credential["mode"] == "chatgpt"
                            else {}
                        ),
                    },
                    **stream_body,
                ) as response,
            ):
                if credential["mode"] == "chatgpt" and response.status_code == 200:
                    raw = await completed(response, guard)
                else:
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        if len(data) > MAX_RESPONSE_BYTES:
                            raise ProjectError("The AI response exceeded the size limit.")
                    if reserved_wire is not None:
                        from sigma.rq_live_calibration import capture_live_receipt

                        capture_live_receipt(conversation_id, bytes(data), response.status_code)
                    try:
                        raw = json.loads(data)
                    except (ValueError, UnicodeDecodeError):
                        raw = {}
                    if response.status_code != 200:
                        failure(response.status_code, raw, credential["mode"], guard)
                if isinstance(raw, dict):
                    response_data = raw
                if not return_raw_response:
                    text = _response_text(raw, model)
        cloud_research.settle_provider_attempt(attempt, response_data)
        if return_raw_response:
            return dict(response_data or {})
        return text
    except asyncio.CancelledError:
        raise
    except (httpx.HTTPError, TimeoutError) as exc:
        from sigma.openai_connection import inference_failure

        inference_failure("unavailable", guard)
        raise ProjectError("The AI request timed out or the connection was interrupted.") from exc
    except (ValueError, TypeError, KeyError) as exc:
        # Do not hide deterministic transport/parser errors behind the same
        # generic message as a recoverable completed-response shape.
        import logging

        logging.getLogger(__name__).warning(
            "Brainstorm provider result could not be decoded (%s: %s)",
            type(exc).__name__,
            str(exc)[:160],
        )
        raise ProjectError(
            "The provider response could not be decoded. Your conversation was preserved; "
            "Retry the turn or select another Model/Thinking setting."
        ) from exc
    except cloud_research.CloudResearchUnavailable as exc:
        raise ProjectError(str(exc)) from exc
    finally:
        if attempt is not None:
            cloud_research.finish_provider_attempt(attempt)
