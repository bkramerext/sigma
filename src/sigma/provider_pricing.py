"""Conservative reviewed tariff selection, not a new provider price claim.

Existing OpenAI rates originate in the repository's reviewed October table.
Vertex has no approved complete tariff/capability schedule yet. Never infer
prices from a display name or use a previous attempt's tariff for a new one.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, localcontext

from sigma.inference_adapter import WireAdmission
from sigma.provider_accounting import Tariff
from sigma.research_sessions import MODEL_OUTPUT_LIMITS, TOKEN_PRICES_PER_MILLION


@dataclass(frozen=True)
class ReviewedBounds:
    input_tokens: int
    output_tokens: int
    tariff: Tariff | None
    estimate_kind: str


def reviewed_openai_bounds(wire: WireAdmission) -> ReviewedBounds:
    """Preserve existing byte+overhead and long-context conservative bounds.

    Sponsored plan usage is a legacy API-rate-equivalent internal allowance,
    never asserted as actual OpenAI billed spend. The v1 receipt has no cache
    write child; charge uncached input at max(input, cache write) conservatively.
    A caller must identify this as an upper estimate, not exact invoice cost.
    """
    binding = wire.binding
    if binding.family != "openai" or binding.funding not in (
        "personal", "sponsored", "api_key"
    ):
        raise ValueError("No approved complete tariff for this provider.")
    prices = TOKEN_PRICES_PER_MILLION.get(binding.model)
    output_max = MODEL_OUTPUT_LIMITS.get(binding.model)
    if (
        prices is None
        or output_max is None
        or not 0 < wire.output_limit <= output_max
        or not 0 < wire.body_bytes <= 4_000_000
    ):
        raise ValueError("Unreviewed model or wire bounds.")
    input_bound = wire.body_bytes + 8192
    if binding.funding == "personal":
        return ReviewedBounds(input_bound, wire.output_limit, None, "subscription_unmetered")
    with localcontext() as context:
        context.prec = 80
        long_context = input_bound > 272_000
        input_multiplier = Decimal(2 if long_context else 1)
        output_multiplier = Decimal("1.5" if long_context else "1")
        uncached = max(
            Decimal(str(prices["input"])), Decimal(str(prices["cache_write"]))
        ) * input_multiplier
        cached = Decimal(str(prices["cached_input"])) * input_multiplier
        output = Decimal(str(prices["output"])) * output_multiplier
    estimate_kind = (
        "sponsored_api_rate_equivalent_upper_estimate"
        if binding.funding == "sponsored"
        else "metered_upper_estimate"
    )
    tariff = Tariff(
        "openai-reviewed-2026-10-23:upper:" + ("long" if long_context else "short"),
        uncached,
        output,
        cached,
        output,
    )
    return ReviewedBounds(input_bound, wire.output_limit, tariff, estimate_kind)
