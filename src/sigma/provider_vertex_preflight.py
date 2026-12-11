"""Private preflight-to-reservation handoff for a single Vertex attempt.

No default entitlement source exists. A reviewed server-owned source must
supply independently verified generation access; neither countTokens nor
a catalog or OAuth grant may serve as that source.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from sigma.inference_adapter import CredentialLease, WireAdmission
from sigma.provider_pricing import ReviewedBounds, reviewed_vertex_bounds
from sigma.provider_vertex_evidence import VertexEntitlement, evidenced_vertex_bounds

EntitlementSource = Callable[[WireAdmission, CredentialLease], Awaitable[VertexEntitlement]]


def _verify_lease(wire: WireAdmission, lease: CredentialLease, now: int) -> int:
    expires = lease.credential.get("expires_at")
    token = lease.credential.get("access_token")
    if (
        lease.binding != wire.binding
        or type(now) is not int
        or type(expires) is not int
        or expires <= now
        or not isinstance(token, str)
        or not token
    ):
        raise ValueError("Vertex evidence credential unavailable.")
    return expires


@dataclass(frozen=True)
class PreparedVertexEvidence:
    wire: WireAdmission = field(repr=False)
    entitlement: VertexEntitlement
    lease_expires_at: int

    def bounds(self, wire: WireAdmission, *, now: int) -> ReviewedBounds:
        """Pure check for the lock-held policy, before reserve_intent."""
        if wire != self.wire or now >= self.lease_expires_at:
            raise ValueError("Vertex preflight changed or expired.")
        # CountObservation is deliberately not accepted. Reserve full capacity.
        return evidenced_vertex_bounds(wire, self.entitlement, now=now)


async def prepare_vertex_evidence(
    wire: WireAdmission,
    lease: CredentialLease,
    *,
    source: EntitlementSource | None,
    clock: Callable[[], int],
) -> PreparedVertexEvidence:
    """Run the reviewed source outside lifecycle locks, never from an HTTP DTO."""
    reviewed_vertex_bounds(wire)
    expires = _verify_lease(wire, lease, clock())
    if source is None:
        raise ValueError("No reviewed Vertex entitlement source.")
    entitlement = await source(wire, lease)
    now = clock()
    _verify_lease(wire, lease, now)
    if not isinstance(entitlement, VertexEntitlement):
        raise ValueError("Invalid Vertex entitlement source result.")
    prepared = PreparedVertexEvidence(wire, entitlement, expires)
    prepared.bounds(wire, now=now)
    return prepared
