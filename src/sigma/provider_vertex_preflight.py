"""Private preflight-to-reservation handoff for a single Vertex attempt.

Legacy independently verified generation evidence remains supported. A
separate bounded-first-call path admits the ordinary operation after a fresh
live grant check, without claiming prior generation success. Catalog metadata
alone never establishes permission or bypasses the claim fence.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace

from sigma.inference_adapter import CredentialLease, WireAdmission
from sigma.provider_accounting import Tariff, ordinary_vertex_settlement_tariff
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
    entitlement: VertexEntitlement | None
    lease_expires_at: int
    live_grant_checked: bool = False

    def bounds(self, wire: WireAdmission, *, now: int) -> ReviewedBounds:
        """Pure check for the lock-held policy, before reserve_intent."""
        if wire != self.wire or now >= self.lease_expires_at:
            raise ValueError("Vertex preflight changed or expired.")
        # CountObservation is deliberately not accepted. Reserve full capacity.
        if self.entitlement is not None and not self.live_grant_checked:
            return evidenced_vertex_bounds(wire, self.entitlement, now=now)
        if self.entitlement is None and self.live_grant_checked:
            bounds = reviewed_vertex_bounds(wire)
            if not isinstance(bounds.tariff, Tariff):
                raise ValueError("Missing reviewed Vertex tariff.")
            return replace(
                bounds,
                tariff=ordinary_vertex_settlement_tariff(wire.binding, bounds.tariff),
            )
        raise ValueError("Invalid Vertex admission evidence kind.")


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
        raise TypeError("Invalid Vertex entitlement source result.")
    prepared = PreparedVertexEvidence(wire, entitlement, expires)
    prepared.bounds(wire, now=now)
    return prepared


def prepare_vertex_grant(
    wire: WireAdmission, lease: CredentialLease, *, now: int
) -> PreparedVertexEvidence:
    """Called only after the concrete authority's live IAM/project check.

    This is admission to a bounded first call, not successful generation
    evidence. The credential, role, selection, scope and cap must still be
    re-fenced through durable reservation.
    """
    expires = _verify_lease(wire, lease, now)
    prepared = PreparedVertexEvidence(wire, None, expires, live_grant_checked=True)
    prepared.bounds(wire, now=now)
    return prepared
