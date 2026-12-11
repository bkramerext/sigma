"""Detached evidence gate for the reviewed Vertex text route.

Only trusted server-side producers may supply evidence. This module does not
discover entitlement, perform a count, or enable any provider.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from sigma.inference_adapter import InferenceBinding, WireAdmission
from sigma.provider_pricing import ReviewedBounds, reviewed_vertex_bounds

_MAX_AGE_SECONDS = 300


@dataclass(frozen=True)
class VertexEntitlement:
    """Evidence from a reviewed producer, not a model listing or OAuth grant."""

    binding: InferenceBinding
    observed_at: int
    expires_at: int


@dataclass(frozen=True)
class VertexInputCount:
    """Complete input count from an independently reviewed counting producer.

    A count covering only contents is not sufficient. The producer must prove
    coverage of the entire admitted generation request, including system
    instructions and structured-output schema. No production producer is
    approved by this module.
    """

    binding: InferenceBinding
    body_sha256: str
    output_limit: int
    input_tokens: int
    observed_at: int
    expires_at: int


def _fresh(observed_at: int, expires_at: int, now: int) -> bool:
    return (
        type(observed_at) is int
        and type(expires_at) is int
        and type(now) is int
        and 0 <= observed_at <= now < expires_at
        and expires_at - observed_at <= _MAX_AGE_SECONDS
    )


def evidenced_vertex_bounds(
    wire: WireAdmission,
    entitlement: VertexEntitlement,
    *,
    now: int,
    count: VertexInputCount | None = None,
) -> ReviewedBounds:
    """Validate trusted evidence at intent time, without I/O under locks.

    An absent complete count retains the reviewed full-capacity bound.
    Invalid supplied evidence fails closed rather than hiding a mismatch.
    Entitlement remains required even when no exact count is available.
    """
    bounds = reviewed_vertex_bounds(wire)
    if entitlement.binding != wire.binding or not _fresh(
        entitlement.observed_at, entitlement.expires_at, now
    ):
        raise ValueError("Missing or stale scoped Vertex entitlement.")
    if count is None:
        return bounds
    if (
        count.binding != wire.binding
        or count.body_sha256 != wire.body_sha256
        or type(count.output_limit) is not int
        or count.output_limit != wire.output_limit
        or type(count.input_tokens) is not int
        or not 0 < count.input_tokens <= bounds.input_tokens
        or not _fresh(count.observed_at, count.expires_at, now)
    ):
        raise ValueError("Invalid or stale exact Vertex input count.")
    return replace(bounds, input_tokens=count.input_tokens)
