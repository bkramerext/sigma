"""Native translation for admitted strategy roles and proposal operations.

Domain callers pass semantic instructions, context and schemas; these two
reviewed wire shapes intentionally remain distinct.
"""

from dataclasses import dataclass
from typing import Any, TypeVar

import httpx
import httpx2
from pydantic import BaseModel, ValidationError
from pydantic_ai.exceptions import ModelConnectionError, ModelHTTPError, UnexpectedModelBehavior
from pydantic_ai.messages import ModelRequest, SystemPromptPart, UserPromptPart

from sigma.inference_adapter import (
    AttemptAuthority,
    InferenceBinding,
    InferenceObservation,
    Limits,
    openai_reasoning_payload,
    prepare_openai,
)
from sigma.inference_adapter import dispatch_openai as dispatch_agentic_openai
from sigma.inference_adapter import dispatch_openai as dispatch_proposal_openai
from sigma.inference_vertex import VertexCapability, dispatch_vertex, dispatch_vertex_raw
from sigma.projects import ProjectError

T = TypeVar("T", bound=BaseModel)


@dataclass(frozen=True)
class AdmittedAgenticRoute:
    """Trusted per-attempt strategy route from server admission."""

    binding: InferenceBinding
    authority: AttemptAuthority
    capability: VertexCapability | None = None
    personal_worker: bool = False
    limits: Limits | None = None


@dataclass(frozen=True)
class AdmittedProposalRoute:
    """Server-only route for a proposal, suggestion, or durable inference."""

    binding: InferenceBinding
    authority: AttemptAuthority
    limits: Limits
    capability: VertexCapability | None = None
    personal_worker: bool = False


def _openai_role_result(raw: dict[str, Any], schema_type: type[T]) -> T:
    contents = [
        part
        for item in raw.get("output", [])
        if item.get("type") == "message"
        for part in item.get("content", [])
    ]
    if any(part.get("type") == "refusal" for part in contents):
        raise ProjectError("Provider declined a research step; no strategy was saved.")
    texts = [part["text"] for part in contents if part.get("type") == "output_text"]
    if len(texts) != 1:
        raise ValueError("Invalid provider output")
    return schema_type.model_validate_json(texts[0])


def _proposal_text(raw: dict[str, Any]) -> str:
    if raw.get("status") != "completed":
        raise ProjectError(
            "Provider did not complete the proposal. Retry explicitly; no strategy was saved."
        )
    contents = [
        c
        for item in raw.get("output", [])
        if item.get("type") == "message"
        for c in item.get("content", [])
    ]
    if any(c.get("type") == "refusal" for c in contents):
        raise ProjectError("Provider declined this request; no strategy was saved.")
    texts = [c["text"] for c in contents if c.get("type") == "output_text"]
    if len(texts) != 1:
        raise ProjectError("Provider returned an invalid proposal; no strategy was saved.")
    return texts[0]


async def infer_agentic_step(
    route: AdmittedAgenticRoute,
    *,
    instructions: str,
    context: str,
    schema_type: type[T],
    schema_name: str,
    limits: Limits,
) -> tuple[T, InferenceObservation]:
    binding = route.binding
    observations: list[InferenceObservation] = []
    try:
        if binding.family == "vertex":
            if route.capability is None or route.personal_worker:
                raise ProjectError("Vertex strategy inference capability is unavailable.")
            result = await dispatch_vertex(
                binding,
                capability=route.capability,
                messages=[
                    ModelRequest(parts=[SystemPromptPart(instructions), UserPromptPart(context)])
                ],
                schema=schema_type,
                limits=limits,
                authority=route.authority,
                on_observation=observations.append,
            )
        else:
            if route.capability is not None:
                raise ProjectError("Unexpected Vertex strategy inference capability.")
            payload: dict[str, Any] = {
                "model": binding.model,
                "store": False,
                "max_output_tokens": limits.output_tokens,
                "reasoning": openai_reasoning_payload(binding),
                "instructions": instructions,
                "input": context,
                "text": {
                    "format": {
                        "type": "json_schema",
                        "name": schema_name,
                        "strict": True,
                        "schema": schema_type.model_json_schema(),
                    }
                },
            }
            if binding.kind == "chatgpt":
                # B1 currently admits uncapped streaming only via the audited
                # Personal worker. Never silently switch to another transport.
                if not route.personal_worker:
                    raise ProjectError("Direct ChatGPT strategy inference is not admitted.")
                del payload["max_output_tokens"]
                payload["stream"] = True
                payload["input"] = [{"role": "user", "content": context}]
            elif binding.family == "gateway":
                payload["stream"] = True
            prepared = prepare_openai(
                binding, payload, limits, personal_worker=route.personal_worker
            )
            raw = await dispatch_agentic_openai(
                prepared,
                limits=limits,
                authority=route.authority,
                on_observation=observations.append,
            )
            result = _openai_role_result(raw, schema_type)
        if (
            len(observations) != 1
            or observations[0].binding != binding
            or observations[0].receipt.state != "terminal"
        ):
            raise ProjectError("Strategy step has no matching terminal receipt.")
        return result, observations[0]
    except ProjectError:
        raise
    except (TimeoutError, httpx.TimeoutException, httpx2.TimeoutException):
        raise ProjectError("A research step timed out. No strategy was saved.") from None
    except ModelConnectionError as exc:
        # Pydantic AI wraps the SDK's httpx2 transport failures. Do not expose
        # provider exception text, and never retry against another connection.
        if isinstance(exc.__cause__, (TimeoutError, httpx2.TimeoutException)):
            raise ProjectError("A research step timed out. No strategy was saved.") from None
        raise ProjectError(
            "Could not reach the selected provider. No strategy was saved."
        ) from None
    except ModelHTTPError:
        raise ProjectError(
            "The selected provider rejected the request. No strategy was saved."
        ) from None
    except (httpx.HTTPError, httpx2.HTTPError):
        raise ProjectError(
            "Could not reach the selected provider. No strategy was saved."
        ) from None
    except UnexpectedModelBehavior:
        raise ProjectError(
            "Provider returned malformed research output; no strategy was saved."
        ) from None
    except (ValueError, KeyError, TypeError, AttributeError, ValidationError) as exc:
        raise ProjectError(
            "Provider returned malformed research output; no strategy was saved."
        ) from exc


async def infer_proposal_text(
    route: AdmittedProposalRoute,
    *,
    instructions: str,
    context: str,
    schema_name: str,
    schema: dict[str, Any],
    limits: Limits,
) -> tuple[str, InferenceObservation]:
    binding = route.binding
    observations: list[InferenceObservation] = []
    if binding.family == "vertex":
        if route.capability is None or route.personal_worker:
            raise ProjectError("Vertex proposal capability unavailable.")
        text = await dispatch_vertex_raw(
            binding,
            capability=route.capability,
            messages=[ModelRequest.user_text_prompt(context)],
            json_schema=schema,
            schema_name=schema_name,
            system_instruction=instructions,
            limits=limits,
            authority=route.authority,
            on_observation=observations.append,
        )
    else:
        if route.capability is not None:
            raise ProjectError("Unexpected Vertex proposal capability.")
        payload = {
            "model": binding.model,
            "store": False,
            "max_output_tokens": limits.output_tokens,
            "reasoning": openai_reasoning_payload(binding),
            "instructions": instructions,
            "input": context,
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": schema_name,
                    "strict": True,
                    "schema": schema,
                }
            },
        }
        if binding.family == "gateway":
            payload["stream"] = True
        elif binding.effective_openai_mode() == "chatgpt":
            payload["stream"] = True
            payload["input"] = [{"role": "user", "content": payload["input"]}]
        prepared = prepare_openai(binding, payload, limits, personal_worker=route.personal_worker)
        raw = await dispatch_proposal_openai(
            prepared,
            limits=limits,
            authority=route.authority,
            on_observation=observations.append,
        )
        if binding.family == "gateway":
            if not binding.permits_served_model(raw.get("model")):
                raise ProjectError("Proposal gateway served an unregistered model.")
        elif raw.get("model") != binding.model:
            raise ProjectError("Proposal model binding changed.")
        text = _proposal_text(raw)
    if (
        len(observations) != 1
        or observations[0].binding != binding
        or observations[0].receipt.state != "terminal"
    ):
        raise ProjectError("Proposal attempt has no matching terminal receipt.")
    return text, observations[0]
