"""Bounded Responses SSE completion; no partial draft counts as a result."""

import codecs
import email.utils
import json
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import httpx

from sigma.openai_connection import inference_failure
from sigma.projects import ProjectError

MAX_STREAM_BYTES = 1000000
KNOWN_ERRORS = {
    "server_is_overloaded": (
        "unavailable",
        "ChatGPT is temporarily overloaded. Saved work is retained.",
    ),
    "subscription_sharing_usage_limit_exceeded": (
        "limited",
        "ChatGPT plan or app usage limit reached. Manage usage at https://chatgpt.com/settings/usage; no API-key fallback occurred.",
    ),
    "subscription_sharing_user_not_eligible": (
        "forbidden",
        "ChatGPT plan use is unavailable for this account/workspace/policy. Choose another billing mode or reconnect an eligible account.",
    ),
    "subscription_sharing_unsupported_capability": (
        "forbidden",
        "This ChatGPT-plan route does not support the requested model/structured-output/reasoning capability. Change settings explicitly; no retry or fallback occurred.",
    ),
    "subscription_sharing_route_not_supported": (
        "forbidden",
        "This ChatGPT-plan route is not enabled for the selected integration. No fallback occurred.",
    ),
    "subscription_sharing_invalid_user": (
        "unauthorized",
        "ChatGPT authorization was not accepted. Reconnect the selected account.",
    ),
    "chatpass_v2_scope_not_authorized": (
        "plan_not_permitted",
        "ChatGPT plan permission does not authorize this operation. Enable plan use for this account.",
    ),
    "chatpass_v2_invalid_authorization_context": (
        "plan_not_permitted",
        "ChatGPT authorization context was not accepted. Reconnect the selected account.",
    ),
    "subscription_sharing_usage_unavailable": (
        "unavailable",
        "ChatGPT usage availability could not be checked. Account retained; retry later.",
    ),
    "subscription_sharing_user_unavailable": (
        "unavailable",
        "ChatGPT account/workspace is temporarily unavailable. Account retained; retry later.",
    ),
}
_SAFE_LIMIT_HEADER_NAME = re.compile(
    r"(?:x-ratelimit-[a-z0-9-]{1,48}|x-codex-(?:primary|secondary)-[a-z0-9-]{1,48}|"
    r"x-codex-(?:active-limit|plan-type))\Z",
    re.IGNORECASE,
)
_SAFE_LIMIT_HEADER_VALUE = re.compile(r"[A-Za-z0-9_.:%-]{1,64}\Z")


def _safe_provider_limit_headers(headers: Any) -> dict[str, str]:
    """Retain only bounded provider rate/plan telemetry, never arbitrary headers."""
    if not hasattr(headers, "items"):
        return {}
    safe: dict[str, str] = {}
    for name, value in headers.items():
        if not isinstance(name, str) or not _SAFE_LIMIT_HEADER_NAME.fullmatch(name):
            continue
        if not isinstance(value, str) or not _SAFE_LIMIT_HEADER_VALUE.fullmatch(value):
            continue
        safe[name.lower()] = value
        if len(safe) >= 24:
            break
    return safe


class IncompleteProviderResponse(ProjectError):
    """A terminal incomplete response with only allowlisted reason metadata."""

    def __init__(self, raw: dict[str, Any]) -> None:
        super().__init__(
            "ChatGPT returned an incomplete response. Retry explicitly; no strategy was saved."
        )
        details = raw.get("incomplete_details")
        reason = details.get("reason") if isinstance(details, dict) else None
        self.reason = reason if reason in ("max_output_tokens", "content_filter") else "unknown"


class ChatGPTProviderRejection(ProjectError):
    """A classified provider error with real HTTP/stream provenance.

    The outer transport may be HTTP 200 even if a Responses SSE event
    reports a failed inference. Never synthesize an HTTP 400 for that case.
    """

    def __init__(
        self,
        message: str,
        *,
        state: str,
        code: str | None,
        http_status: int,
        streamed: bool,
        stream_event: str | None = None,
        retry_after_seconds: float | None = None,
        provider_request_id: str | None = None,
        response_shape: str | None = None,
        provider_limit_headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.state = state
        self.code = (
            code if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", code) else None
        )
        self.http_status = http_status
        self.streamed = streamed
        # Only local parser event types are stored, never untrusted provider text.
        self.stream_event = (
            stream_event if streamed and stream_event in {"error", "response.failed"} else None
        )
        self.retry_after_seconds = retry_after_seconds
        self.provider_request_id = provider_request_id
        self.response_shape = response_shape
        self.provider_limit_headers = _safe_provider_limit_headers(provider_limit_headers or {})


def failure(
    status: int,
    raw: Any,
    mode: str,
    guard: str | None = None,
    *,
    streamed: bool = False,
    stream_event: str | None = None,
    retry_after: str | None = None,
    provider_request_id: str | None = None,
    provider_limit_headers: Any = None,
) -> None:
    retry_after_seconds = None
    if retry_after is not None:
        try:
            parsed_retry_after = float(retry_after.strip())
        except (TypeError, ValueError):
            try:
                retry_date = email.utils.parsedate_to_datetime(retry_after)
                if retry_date.tzinfo is None:
                    retry_date = retry_date.replace(tzinfo=UTC)
                parsed_retry_after = (retry_date - datetime.now(UTC)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                parsed_retry_after = None
        if parsed_retry_after is not None and 0 <= parsed_retry_after <= 3600:
            retry_after_seconds = parsed_retry_after
    error = raw.get("error") if isinstance(raw, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    # Direct-route admission errors can have {"detail": "..."} rather
    # than the conventional nested {"error": {"code": ...}} envelope.
    shape = "unknown"
    if isinstance(raw, dict):
        if isinstance(error, dict):
            shape = "responses-error"
        elif isinstance(raw.get("detail"), str):
            shape = "admission-detail"
        elif isinstance(error, str):
            shape = "error-string"
        elif raw.get("type") == "error":
            shape = "top-level-error"
        else:
            shape = "other-object"
    safe_request_id = (
        provider_request_id
        if isinstance(provider_request_id, str)
        and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", provider_request_id)
        else None
    )
    safe_limit_headers = _safe_provider_limit_headers(provider_limit_headers)
    if mode == "chatgpt":
        # Strict-schema rejection is an actionable request defect, not an
        # account/plan failure. Expose only a locally allowlisted provider
        # error code, never the raw provider message or arbitrary parameters.
        if status == 400 and code == "invalid_json_schema":
            inference_failure("unavailable", guard)
            raise ChatGPTProviderRejection(
                "ChatGPT rejected SIGMA's structured-output schema "
                "(HTTP 400; provider code: invalid_json_schema). "
                "The account remains connected; no automatic retry or "
                "billing fallback occurred.",
                state="unavailable",
                code=None,
                http_status=status,
                streamed=streamed,
                stream_event=stream_event,
                retry_after_seconds=retry_after_seconds,
                provider_request_id=safe_request_id,
                response_shape=shape,
                provider_limit_headers=safe_limit_headers,
            )
        # An overload code must not override contradictory HTTP rejection status.
        known_code = code if isinstance(code, str) else ""
        if known_code == "server_is_overloaded" and not (
            (status == 200 and streamed and stream_event in {"error", "response.failed"})
            or status in {500, 502, 503, 504}
        ):
            known_code = ""
        state, message = KNOWN_ERRORS.get(
            known_code,
            {
                401: (
                    "unauthorized",
                    "ChatGPT authorization or plan permission was not accepted. Reconnect the selected account.",
                ),
                403: (
                    "forbidden",
                    "ChatGPT plan/workspace/region policy denied this request. Check account permissions.",
                ),
                429: (
                    "limited",
                    "ChatGPT plan or app usage is limited. Manage usage at https://chatgpt.com/settings/usage.",
                ),
            }.get(
                status,
                (
                    "unavailable",
                    "ChatGPT request could not complete. Account retained; retry explicitly later.",
                ),
            ),
        )
        inference_failure(state, guard)
        # Provider fields can echo credentials or user data, including fields
        # that look like machine metadata. Report only locally derived status
        # and response shape.
        if state == "unavailable" and message.startswith("ChatGPT request could not complete"):
            description = (
                f"ChatGPT returned an unclassified streamed error (HTTP transport {status}, "
                f"response shape: {shape}). "
                if streamed
                else f"ChatGPT rejected the request (HTTP {status}, response shape: {shape}). "
            )
            raise ChatGPTProviderRejection(
                description + "Account retained; no automatic billing fallback occurred.",
                state=state,
                code=code if isinstance(code, str) else None,
                http_status=status,
                streamed=streamed,
                stream_event=stream_event,
                retry_after_seconds=retry_after_seconds,
                provider_request_id=safe_request_id,
                response_shape=shape,
                provider_limit_headers=safe_limit_headers,
            )
        # A Responses stream is admitted at the outer HTTP status and can then
        # fail in-band; the provider error code is not a second HTTP response.
        safe_code = known_code if known_code in KNOWN_ERRORS else None
        if streamed:
            provenance = (
                f" Provider error code: {safe_code} ({stream_event or 'streamed response'}; "
                f"HTTP transport {status})."
                if safe_code
                else f" Provider error within streamed response (HTTP transport {status})."
            )
        else:
            provenance = f" (HTTP {status}"
            if safe_code:
                provenance += f"; provider code: {safe_code}"
            provenance += ")."
        if safe_code == "subscription_sharing_usage_limit_exceeded":
            provenance += (
                " This is separate from SIGMA's sponsored-dollar allowance. "
                "The provider did not identify whether its limit is plan-wide or app-specific."
            )
        raise ChatGPTProviderRejection(
            f"{message}{provenance} No strategy was saved.",
            state=state,
            code=(
                code
                if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", code)
                else None
            ),
            http_status=status,
            streamed=streamed,
            stream_event=stream_event,
            retry_after_seconds=retry_after_seconds,
            provider_request_id=safe_request_id,
            response_shape=shape,
            provider_limit_headers=safe_limit_headers,
        )
    # Provider error bodies can contain request context or other sensitive
    # values. Surface only a small allowlist of machine fields; never echo the
    # provider message or an arbitrary code/parameter into the UI.
    safe_codes = {
        "invalid_json_schema",
        "invalid_request_error",
        "invalid_parameter",
        "unsupported_parameter",
        "unsupported_value",
        "model_not_found",
        "model_access_denied",
        "project_spend_limit_exceeded",
        "insufficient_quota",
        "billing_hard_limit_reached",
    }
    safe_params = {
        "text.format",
        "text.format.schema",
        "reasoning.effort",
        "max_output_tokens",
        "model",
    }
    safe_code = code if isinstance(code, str) and code in safe_codes else None
    param = error.get("param") if isinstance(error, dict) else None
    safe_param = param if isinstance(param, str) and param in safe_params else None
    if safe_code in {
        "invalid_json_schema",
        "invalid_request_error",
        "invalid_parameter",
        "unsupported_parameter",
        "unsupported_value",
    }:
        diagnosis = "The provider rejected a request parameter or structured-output schema."
    elif safe_code in {"model_not_found", "model_access_denied"}:
        diagnosis = "The provider rejected access to the selected model."
    elif safe_code in {"insufficient_quota", "billing_hard_limit_reached"}:
        diagnosis = "The provider reported an API billing or quota limit."
    else:
        diagnosis = "The provider rejected the request; the cause is not classified."
    details = []
    if safe_code:
        details.append(f"code={safe_code}")
    if safe_param:
        details.append(f"param={safe_param}")
    detail_text = f" ({', '.join(details)})" if details else ""
    error = ProjectError(
        f"OpenAI API request failed (HTTP {status}): {diagnosis}{detail_text} "
        "No automatic retry or billing fallback occurred; no paper was saved."
    )
    error.retry_after_seconds = retry_after_seconds  # type: ignore[attr-defined]
    raise error


async def completed(
    response: httpx.Response,
    guard: str | None = None,
    *,
    max_stream_bytes: int | None = MAX_STREAM_BYTES,
    overflow_message: str = "Provider stream exceeded the byte limit; no strategy was saved.",
    retry_after: str | None = None,
    max_event_chars: int | None = None,
    max_text_bytes: int | None = None,
    max_events: int | None = None,
    on_output_delta: Callable[[], Awaitable[None]] | None = None,
    on_event_observed: Callable[[str, int], None] | None = None,
    on_text_delta: Callable[[str], None] | None = None,
    return_incomplete: bool = False,
    incomplete_message: str = (
        "ChatGPT stream ended without a valid response.completed. No strategy was saved."
    ),
) -> dict:
    content_type = response.headers.get("content-type", "")
    ct_main = content_type.split(";")[0].strip().lower()
    if ct_main not in {"", "text/event-stream"}:
        raise ValueError(f"plan_stream:content_type({content_type!r})")
    decoder = codecs.getincrementaldecoder("utf-8")("strict")
    buffer = ""
    byte_count = 0
    sequence = -1
    response_id = None
    terminal = None
    delta_chunks: list[str] = []
    delta_bytes = 0
    event_count = 0
    refused = False
    done_seen = False
    last_event_type = "none"
    saw_first_character = False
    pending_cr = False

    def normalize_sse_newlines(text: str) -> str:
        """Normalize all three SSE line terminators across arbitrary TCP chunks."""
        nonlocal saw_first_character, pending_cr
        if not text:
            return ""
        # The SSE specification permits one UTF-8 BOM at stream start.
        if not saw_first_character:
            saw_first_character = True
            text = text.removeprefix("\ufeff")
        # A previous chunk's CR was already emitted as LF. Swallow its
        # matching LF instead of creating a fictitious blank event boundary.
        if pending_cr and text.startswith("\n"):
            text = text[1:]
        pending_cr = text.endswith("\r")
        return text.replace("\r\n", "\n").replace("\r", "\n")

    async def stream_chunks_with_eof():
        async for chunk in response.aiter_bytes():
            yield chunk, False
        yield b"", True

    async for chunk, at_eof in stream_chunks_with_eof():
        if at_eof:
            buffer += normalize_sse_newlines(decoder.decode(b"", final=True))
            # A proxy can end a stream after complete terminal JSON but before
            # the final blank SSE line. Accept only fully parsed terminal events,
            # processed through the same validation as normally framed events.
            trailing_data = "\n".join(
                line[5:].lstrip(" ") for line in buffer.split("\n") if line.startswith("data:")
            )
            try:
                trailing_event = json.loads(trailing_data)
            except (TypeError, ValueError):
                trailing_event = None
            if isinstance(trailing_event, dict) and trailing_event.get("type") in {
                "response.completed",
                "response.failed",
                "response.incomplete",
            }:
                buffer += "\n\n"
        else:
            byte_count += len(chunk)
            if max_stream_bytes is not None and byte_count > max_stream_bytes:
                raise ProjectError(overflow_message)
            buffer += normalize_sse_newlines(decoder.decode(chunk))
        while "\n\n" in buffer:
            block, buffer = buffer.split("\n\n", 1)
            event_count += 1
            if max_events is not None and event_count > max_events:
                raise ProjectError("Provider emitted too many streaming events.")
            if max_event_chars is not None and len(block) > max_event_chars:
                raise ProjectError("Provider emitted an oversized streaming event.")
            data = "\n".join(
                line[5:].lstrip(" ") for line in block.split("\n") if line.startswith("data:")
            )
            if not data:
                continue
            if data == "[DONE]":
                if terminal is None:
                    raise ValueError("plan_stream:done_before_terminal")
                if done_seen:
                    raise ValueError("plan_stream:duplicate_done")
                done_seen = True
                continue
            if done_seen:
                raise ValueError("plan_stream:event_after_done")
            try:
                event = json.loads(data)
            except (TypeError, ValueError) as exc:
                raise ValueError("plan_stream:invalid_event_json") from exc
            if not isinstance(event, dict):
                raise TypeError("plan_stream:event_not_object")
            kind = event.get("type")
            # Never expose arbitrary provider content in diagnostic messages.
            last_event_type = (
                kind
                if isinstance(kind, str) and re.fullmatch(r"[a-z][a-z0-9._-]{0,63}", kind)
                else "other"
            )
            seq = event.get("sequence_number")
            if (
                not isinstance(kind, str)
                or not isinstance(seq, int)
                or isinstance(seq, bool)
                or seq <= sequence
            ):
                raise ValueError(f"plan_stream:seq(kind={kind},seq={seq},expected>{sequence})")
            sequence = seq
            # Metadata only. Never inspect or persist the provider's raw content.
            if on_event_observed is not None:
                delta = event.get("delta")
                on_event_observed(
                    kind,
                    len(delta.encode("utf-8"))
                    if kind == "response.output_text.delta" and isinstance(delta, str)
                    else 0,
                )
            declared = [line[6:].strip() for line in block.split("\n") if line.startswith("event:")]
            if declared and declared != [kind]:
                raise ValueError(f"plan_stream:declared_event({declared}!=[{kind}])")
            if terminal is not None:
                if kind in {"response.completed", "response.failed", "response.incomplete"}:
                    raise ValueError(f"plan_stream:conflicting_terminal_event({kind})")
                if kind == "response.usage":
                    usage = event.get("usage")
                    if not isinstance(usage, dict) or not any(
                        isinstance(usage.get(field), int)
                        and not isinstance(usage.get(field), bool)
                        and usage[field] >= 0
                        for field in ("input_tokens", "output_tokens", "total_tokens")
                    ):
                        raise ValueError("plan_stream:invalid_trailing_usage")
                    continue
                raise ValueError(f"plan_stream:unexpected_trailing_event({kind})")
            if kind == "error":
                # Responses SSE errors wrap the provider error in an `error`
                # event envelope. Normalize it to the JSON error shape used
                # by the non-streaming path so safe codes (including ChatGPT
                # plan routing codes) are classified consistently.
                raw_error = event.get("error")
                failure(
                    response.status_code,
                    {"error": raw_error} if isinstance(raw_error, dict) else {"error": event},
                    "chatgpt",
                    guard,
                    streamed=True,
                    stream_event="error",
                    retry_after=retry_after,
                    provider_request_id=response.headers.get("x-request-id"),
                    provider_limit_headers=response.headers,
                )
            if kind == "response.created":
                if response_id is not None or not isinstance(
                    event.get("response", {}).get("id"), str
                ):
                    raise ValueError("plan_stream:created_id")
                response_id = event["response"]["id"]
            elif response_id is None:
                raise ValueError(f"plan_stream:no_id_before_{kind}")
            if kind in {"response.completed", "response.failed", "response.incomplete"}:
                raw = event.get("response")
                if not isinstance(raw, dict) or raw.get("id") != response_id:
                    raise ValueError("plan_stream:response_id_mismatch")
                if kind == "response.failed":
                    failure(
                        response.status_code,
                        raw,
                        "chatgpt",
                        guard,
                        streamed=True,
                        stream_event="response.failed",
                        retry_after=retry_after,
                        provider_request_id=response.headers.get("x-request-id"),
                        provider_limit_headers=response.headers,
                    )
                if kind == "response.incomplete" and not return_incomplete:
                    raise IncompleteProviderResponse(raw)
                expected_status = "incomplete" if kind == "response.incomplete" else "completed"
                if raw.get("status") != expected_status or refused:
                    raise ProjectError(
                        "ChatGPT declined or did not complete this proposal; no strategy was saved."
                    )
                terminal = raw
            elif kind == "response.output_text.delta":
                delta = event.get("delta")
                if not isinstance(delta, str):
                    raise ValueError("plan_stream:delta_not_str")
                delta_bytes += len(delta.encode("utf-8"))
                if max_text_bytes is not None and delta_bytes > max_text_bytes:
                    raise ProjectError(
                        "Provider generated text exceeds the bounded response capacity."
                    )
                if delta and on_text_delta is not None:
                    on_text_delta(delta)
                delta_chunks.append(delta)
                if delta and on_output_delta is not None:
                    await on_output_delta()
            elif kind.startswith("response.refusal."):
                refused = True
        # Drop fully processed events: the retained partial frame stays bounded
        # independently of cumulative SSE transport traffic.
        if max_event_chars is not None and len(buffer) > max_event_chars:
            raise ProjectError("Provider emitted an oversized streaming event.")
    if terminal is None:
        raise ProjectError(
            f"{incomplete_message} "
            f"(SSE events: {event_count}; last event: {last_event_type}; "
            f"response started: {'yes' if response_id else 'no'}; "
            f"stream bytes: {byte_count}; trailing bytes: {len(buffer.encode('utf-8'))})."
        )
    if return_incomplete and buffer.strip():
        raise ValueError("plan_stream:unframed_trailing_data")
    if max_text_bytes is not None:
        output_items = terminal.get("output", [])
        if not isinstance(output_items, list):
            raise ValueError("plan_stream:invalid_terminal_output")
        final_text_bytes = sum(
            len(part["text"].encode("utf-8"))
            for item in output_items
            if isinstance(item, dict) and isinstance(item.get("content", []), list)
            for part in item.get("content", [])
            if isinstance(part, dict)
            and part.get("type") == "output_text"
            and isinstance(part.get("text"), str)
        )
        if final_text_bytes > max_text_bytes:
            raise ProjectError("Provider generated text exceeds the bounded response capacity.")
    if delta_chunks:
        deltas = "".join(delta_chunks)
        # Some streaming adapters provide the complete text only through
        # response.output_text.delta events and omit it from the terminal
        # response's output array. Reconstruct that missing field rather than
        # declaring a successfully completed stream malformed. Never replace
        # or override conflicting final text.
        items = terminal.get("output", [])
        if not isinstance(items, list):
            raise ValueError("plan_stream:invalid_terminal_output")
        texts = [
            content.get("text", "")
            for item in items
            if isinstance(item, dict) and isinstance(item.get("content", []), list)
            for content in item.get("content", [])
            if isinstance(content, dict) and content.get("type") == "output_text"
        ]
        # The completed response is authoritative. Some provider transports
        # deliver partial/suppressed text deltas even when the terminal message
        # contains the full, valid output. Never reject that completed output
        # solely because its intermediate progress deltas differ.
        # When no terminal text exists, reconstruct from the streamed deltas.
        if not texts:
            terminal = {
                **terminal,
                "output": [
                    *items,
                    {"type": "message", "content": [{"type": "output_text", "text": deltas}]},
                ],
            }
    return terminal
