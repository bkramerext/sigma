"""Bounded structured auxiliary inference through an already admitted route."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from pydantic_ai.messages import ModelRequest

from sigma import research_sessions as rs
from sigma.inference_adapter import (
    AttemptAuthority,
    AttemptReceipt,
    CredentialLease,
    InferenceBinding,
    InferenceObservation,
    WireAdmission,
    dispatch_openai,
    openai_reasoning_payload,
    prepare_openai,
)
from sigma.inference_vertex import dispatch_vertex_raw
from sigma.projects import ProjectError
from sigma.research_role_ingress import ResearchRoleRoute, _contains_secret


@dataclass(frozen=True)
class _CredentialGuard:
    inner: AttemptAuthority
    semantic: dict[str, Any]

    @property
    def gateway_adapter(self):
        return getattr(self.inner, "gateway_adapter", None)

    @property
    def gateway_candidate_efforts(self):
        return getattr(self.inner, "gateway_candidate_efforts", ())

    def _check(self, lease: CredentialLease, wire: bytes | None = None) -> None:
        for key in ("token", "access_token"):
            secret = lease.credential.get(key)
            if (
                isinstance(secret, str)
                and secret
                and (
                    _contains_secret(self.semantic, secret)
                    or (wire is not None and _contains_secret(json.loads(wire), secret))
                )
            ):
                raise ProjectError("Research auxiliary input contains credential material.")

    async def resolve(self, binding: InferenceBinding) -> CredentialLease:
        lease = await self.inner.resolve(binding)
        self._check(lease)
        return lease

    async def before_dispatch(
        self, wire: WireAdmission, lease: CredentialLease, claim_id: str
    ) -> None:
        self._check(lease, wire.body)
        await self.inner.before_dispatch(wire, lease, claim_id)

    async def finish(
        self, binding: InferenceBinding, receipt: AttemptReceipt, claim_id: str
    ) -> None:
        await self.inner.finish(binding, receipt, claim_id)


async def dispatch_auxiliary(
    route: ResearchRoleRoute,
    *,
    instructions: str,
    input_text: str,
    schema: dict[str, Any],
    schema_name: str,
    timeout: float,
    output_tokens: int,
    on_observation: Callable[[InferenceObservation], None],
) -> dict[str, Any]:
    """Return only validated JSON plus an independently emitted attempt observation."""
    binding = route.binding
    limits = replace(
        route.limits,
        timeout_seconds=min(timeout, route.limits.timeout_seconds),
        output_tokens=min(output_tokens, route.limits.output_tokens),
        max_response_bytes=min(rs.MAX_RESEARCH_RESPONSE_BYTES, route.limits.max_response_bytes),
    )
    if limits.timeout_seconds <= 0 or limits.output_tokens <= 0:
        raise ProjectError("Research auxiliary budget or deadline unavailable.")
    semantic = {
        "instructions": instructions,
        "input": input_text,
        "text": {
            "format": {
                "type": "json_schema",
                "name": schema_name,
                "strict": True,
                "schema": schema,
            }
        },
    }
    rs._assert_safe_role_request(semantic)
    authority = _CredentialGuard(route.authority, semantic)
    observations: list[InferenceObservation] = []

    def observe(event: InferenceObservation) -> None:
        observations.append(event)
        on_observation(event)

    if binding.family == "vertex":
        if route.vertex_capability is None or route.personal_worker:
            raise ProjectError("Vertex auxiliary capability unavailable.")
        text = await dispatch_vertex_raw(
            binding,
            capability=route.vertex_capability,
            messages=[ModelRequest.user_text_prompt(input_text)],
            json_schema=schema,
            schema_name=schema_name,
            system_instruction=instructions,
            limits=limits,
            authority=authority,
            on_observation=observe,
        )
    else:
        if route.vertex_capability is not None:
            raise ProjectError("Unexpected Vertex auxiliary capability.")
        payload = {
            **semantic,
            "model": binding.model,
            "reasoning": openai_reasoning_payload(binding),
            "store": False,
            **({} if route.native_allowance else {"max_output_tokens": limits.output_tokens}),
        }
        if binding.family == "gateway":
            payload["stream"] = True
        elif binding.effective_openai_mode() == "chatgpt":
            payload["stream"] = True
            payload["input"] = [{"role": "user", "content": input_text}]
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
            for item in raw.get("output", [])
            if item.get("type") == "message"
            for part in item.get("content", [])
            if part.get("type") == "output_text" and isinstance(part.get("text"), str)
        ]
        if raw.get("status") != "completed" or len(texts) != 1:
            raise ProjectError("Research auxiliary response did not complete.")
        text = texts[0]
    if (
        len(observations) != 1
        or observations[0].binding != binding
        or observations[0].receipt.state != "terminal"
    ):
        raise ProjectError("Research auxiliary terminal receipt unavailable.")
    try:
        output = json.loads(text)
    except (ValueError, TypeError):
        raise ProjectError("Research auxiliary returned invalid JSON.") from None
    if not isinstance(output, dict):
        raise ProjectError("Research auxiliary returned a non-object.")
    return output
