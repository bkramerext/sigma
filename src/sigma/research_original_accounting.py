"""Minimized passive accounting projection, independent of current provider selection."""

from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sigma.provider_settlement_proof import OriginalRunProof


def settlement_projection(proof: OriginalRunProof | None) -> dict[str, Any]:
    """A missing or unresolved proof never implies zero historical charges.

    Only the authorized read boundary may supply a reconciled original proof.
    No owner, credentials, claim identifiers, or wire digests are exported.
    Metered amounts are original ledger estimates, not provider invoices.
    Summed reservations are historical per-attempt maxima, not concurrent holds.
    """
    result: dict[str, Any] = {
        "status": "unverified",
        "basis": "saved_record_only",
        "attempts": [],
        "verified_metered_estimate_usd": None,
        "sum_original_metered_reservations_usd": None,
        "subscription_monetary_cost_usd": None,
    }
    if proof is None or not proof.clean:
        return result

    from sigma.cloud_research import USD_UNITS

    attempts = []
    charges = []
    liabilities = []
    for attempt in proof.attempts:
        settlement = attempt.settlement
        assert settlement is not None
        units = settlement.charged_units
        liability = getattr(settlement, "reserved_liability_units", None)
        if settlement.funding != "personal":
            charges.append(units)
            liabilities.append(liability)
        attempts.append(
            {
                "attempt_id": settlement.attempt_id,
                "provider": settlement.family,
                "model": settlement.model,
                "reasoning_effort": settlement.effort,
                "funding": settlement.funding,
                "usage": asdict(settlement.usage),
                "original_metered_estimate_usd": units / USD_UNITS if units is not None else None,
                "original_maximum_liability_usd": (
                    liability / USD_UNITS if liability is not None else None
                ),
                "auxiliary_purpose": attempt.auxiliary_purpose,
            }
        )
    result.update(
        status="verified",
        basis="original_settled_ledger",
        attempts=attempts,
        verified_metered_estimate_usd=(
            sum(value for value in charges if value is not None) / USD_UNITS
            if charges and all(value is not None for value in charges)
            else None
        ),
        sum_original_metered_reservations_usd=(
            sum(value for value in liabilities if value is not None) / USD_UNITS
            if liabilities and all(value is not None for value in liabilities)
            else None
        ),
    )
    return result
