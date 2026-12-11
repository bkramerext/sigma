"""Prepare and observe Vertex countTokens without granting inference authority.

The public count API represents contents, systemInstruction and generationConfig.
It does not establish generation entitlement or guarantee complete billing-token
coverage for this model. Consequently CountObservation is NOT VertexInputCount.
No production transport or funding-policy registration is provided here.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from sigma.inference_adapter import InferenceBinding, WireAdmission
from sigma.provider_pricing import reviewed_vertex_bounds

_PROJECT = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]")
_MAX_RESPONSE_BYTES = 65_536


@dataclass(frozen=True)
class CountRequest:
    binding: InferenceBinding
    generation_sha256: str
    output_limit: int
    url: str
    body: bytes = field(repr=False)


@dataclass(frozen=True)
class CountObservation:
    binding: InferenceBinding
    generation_sha256: str
    output_limit: int
    reported_tokens: int


def prepare_count(wire: WireAdmission) -> CountRequest:
    """Preserve exact normalized generation bytes or reject unsupported fields."""
    reviewed_vertex_bounds(wire)
    binding = wire.binding
    project = binding.billing_project
    if project is None or not _PROJECT.fullmatch(project):
        raise ValueError("Invalid Vertex count project.")
    body = json.loads(wire.body)
    # Do not silently drop safety configuration or any other generation field
    # unsupported by the documented count request.
    if set(body) - {"contents", "systemInstruction", "generationConfig"}:
        raise ValueError("Generation payload cannot be represented exactly by countTokens.")
    url = (
        f"https://aiplatform.googleapis.com/v1/projects/{project}/locations/global"
        f"/publishers/google/models/{binding.model}:countTokens"
    )
    return CountRequest(binding, wire.body_sha256, wire.output_limit, url, wire.body)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate Vertex count field.")
        result[key] = value
    return result


def observe_count(
    wire: WireAdmission,
    request: CountRequest,
    *,
    status: int,
    response: bytes,
) -> CountObservation:
    """Validate one observed response; it cannot authorize or reduce a reservation."""
    bounds = reviewed_vertex_bounds(wire)
    if request != prepare_count(wire):
        raise ValueError("Vertex count request does not match generation wire.")
    if type(status) is not int or status != 200 or len(response) > _MAX_RESPONSE_BYTES:
        raise ValueError("Vertex count response unavailable.")
    body = json.loads(response, object_pairs_hook=_unique_object)
    if not isinstance(body, dict) or "error" in body:
        raise ValueError("Invalid Vertex count response.")
    tokens = body.get("totalTokens")
    if type(tokens) is not int or not 0 < tokens <= bounds.input_tokens:
        raise ValueError("Invalid Vertex reported token count.")
    return CountObservation(wire.binding, wire.body_sha256, wire.output_limit, tokens)
