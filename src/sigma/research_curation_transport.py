"""Transport selection and conservative liability for administrative inference.

Never switch the selected account or payer *within a provider attempt*. A
stopped session may explicitly rebind for subsequent attempts. Streaming
transports cannot enforce a requested max_output_tokens, so their reservation
uses the reviewed full model ceiling. Transport performs no accounting itself;
the caller must persist and reserve before invoking it.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

import httpx

from sigma import model_dispatch
from sigma.plan_stream import completed
from sigma.projects import ProjectError

MAX_RESPONSE_BYTES = 1_000_000


@dataclass(frozen=True, slots=True)
class Liability:
    input_bound: int
    output_bound: int
    token_hold: int
    cost_hold: float


def liability(
    payload_bytes: int,
    *,
    requested_output_bound: int,
    provider_output_bound: int,
    mode: str,
    prices: Mapping[str, float],
) -> Liability:
    if (
        mode not in {"api_key", "chatgpt"}
        or type(payload_bytes) is not int
        or payload_bytes < 1
        or type(requested_output_bound) is not int
        or not 1 <= requested_output_bound <= provider_output_bound
    ):
        raise ValueError("Invalid auxiliary provider liability bounds")
    input_bound = payload_bytes + 8192
    output_bound = provider_output_bound if mode == "chatgpt" else requested_output_bound
    cost = (
        input_bound * max(prices["input"], prices["cache_write"])
        + output_bound * prices["output"]
    ) / 1_000_000
    return Liability(input_bound, output_bound, input_bound + output_bound, cost)


def same_binding(
    original: Mapping[str, Any], current: Mapping[str, Any], *, identity_hash: str
) -> bool:
    """Compare account, transport and secret binding without saving credentials."""
    identity = current.get("identity")
    return (
        isinstance(identity, str)
        and sha256(identity.encode()).hexdigest() == identity_hash
        and current.get("status") == "connected"
        and all(
            original.get(key) == current.get(key)
            for key in ("identity", "mode", "token", "transport", "worker_binding")
        )
        and (
            model_dispatch.uses_personal_worker(current)
            or (isinstance(current.get("token"), str) and bool(current["token"]))
        )
    )


async def dispatch(
    credential: Mapping[str, Any],
    payload: dict[str, Any],
    encoded: bytes,
    *,
    request_id: str,
    timeout: float,
) -> tuple[dict[str, Any] | None, bool]:
    """Use the selected Personal worker OR the selected direct transport.

    A known pre-inference HTTP rejection returns (None, True). A missing or
    malformed response remains uncertain; callers must not release liability.
    Personal worker errors propagate without trying direct HTTP.
    """
    if timeout <= 0 or credential.get("status") != "connected":
        raise ProjectError("Auxiliary provider connection unavailable")
    mode = credential.get("mode")
    if mode not in {"api_key", "chatgpt"}:
        raise ProjectError("Unsupported auxiliary provider mode")
    if json.loads(encoded) != payload:
        raise ProjectError("Auxiliary request payload differs from its saved body")
    if mode == "chatgpt" and (
        payload.get("stream") is not True or "max_output_tokens" in payload
    ):
        raise ProjectError("Invalid auxiliary streaming request")
    async with asyncio.timeout(timeout):
        personal = await model_dispatch.private_response_if_selected(
            credential, payload, timeout_seconds=timeout, request_id=request_id[:32]
        )
        if personal is not None:
            if len(json.dumps(personal, ensure_ascii=False).encode()) > MAX_RESPONSE_BYTES:
                return None, False
            return personal, False
        token = credential.get("token")
        if not isinstance(token, str) or not token:
            raise ProjectError("Auxiliary provider token unavailable")
        headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
        if mode == "chatgpt":
            headers["Accept"] = "text/event-stream"
        async with (
            httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False) as client,
            client.stream(
                "POST",
                "https://api.openai.com/v1/responses",
                headers=headers,
                content=encoded,
            ) as response,
        ):
            if response.status_code in {400, 401, 403, 404, 422, 429}:
                return None, True
            if response.status_code != 200:
                return None, False
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > MAX_RESPONSE_BYTES:
                    return None, False
            if mode == "chatgpt":
                raw = await completed(
                    httpx.Response(200, headers=response.headers, content=bytes(body)),
                    "research",
                    max_stream_bytes=MAX_RESPONSE_BYTES,
                )
            else:
                raw = json.loads(body)
            return (raw if isinstance(raw, dict) else None), False
