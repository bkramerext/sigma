"""Reviewed global standard text-only Vertex compatibility.

This registry is not a model entitlement or list of models accessible to any
account. Exact publisher metadata must intersect it before selection.
Source reviewed 2026-12-12:
https://docs.cloud.google.com/gemini/platform/models/guides/gemini-3-6-flash
https://docs.cloud.google.com/gemini/platform/models/guides/gemini-3-7-flash
https://docs.cloud.google.com/gemini/platform/models/guides/gemini-3-8-flash
https://docs.cloud.google.com/gemini/platform/models/capabilities/thinking
https://docs.cloud.google.com/gemini/platform/models/guides/gemini-4-argon
https://docs.cloud.google.com/gemini/platform/models/guides/gemini-4-neon
https://docs.cloud.google.com/gemini/platform/models/guides/gemini-4-carbon
https://docs.cloud.google.com/gemini/platform/models/guides/gemini-4-hydrogen
https://cloud.google.com/model-garden/pricing
"""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from sigma.provider_accounting import Tariff, usage_cost


@dataclass(frozen=True)
class VertexModel:
    model: str
    label: str
    efforts: tuple[str, ...]
    input_tokens: int
    output_tokens: int
    tariff: Tariff


def _flash(version: str, efforts: tuple[str, ...], output_rate: str) -> VertexModel:
    model = f"gemini-{version}-flash"
    return VertexModel(
        model,
        f"Gemini {version} Flash",
        efforts,
        1_048_576,
        65_536,
        Tariff(
            f"vertex-standard-{version}-flash-global-2026-12-12-upper",
            Decimal("1.50"),
            Decimal(output_rate),
            Decimal("0.15"),
            Decimal(output_rate),
        ),
    )


def _four(
    name: str, input_rate: str, output_rate: str, cache_rate: str, *, xhigh: bool
) -> VertexModel:
    model = f"gemini-4-{name}"
    return VertexModel(
        model,
        f"Gemini 4 {name.capitalize()}",
        ("low", "medium", "high", "xhigh") if xhigh else ("low", "medium", "high"),
        1_048_576,
        # Single ordinary request only, no long decode continuation.
        32_768,
        Tariff(
            f"vertex-standard-4-{name}-global-2026-12-12-upper",
            Decimal(input_rate),
            Decimal(output_rate),
            Decimal(cache_rate),
            Decimal(output_rate),
        ),
    )


# Use the published post-promotion standard rates for the conservative
# estimate; do not count credits or December discounts as durable headroom.
VERTEX_MODELS = {
    item.model: item
    for item in (
        _flash("3.5", ("minimal", "low", "medium", "high"), "9.00"),
        _flash("3.6", ("minimal", "low", "medium", "high"), "7.50"),
        _flash("3.7", ("low", "medium", "high"), "7.50"),
        _flash("3.8", ("low", "medium", "high"), "7.50"),
        _four("argon", "4.00", "20.00", "0.20", xhigh=False),
        _four("carbon", "4.00", "20.00", "0.20", xhigh=False),
        _four("neon", "3.00", "15.00", "0.15", xhigh=True),
        _four("hydrogen", "1.50", "7.50", "0.075", xhigh=True),
    )
}


def vertex_rate_equivalent(model: str, usage: Mapping[str, int | None]) -> Decimal | None:
    """Advisory standard-rate equivalent, not historical settlement or an invoice.

    Use the dated reviewed global tariff. Never apply OpenAI context tiers.
    Missing cache usage produces a conservative upper estimate, not measured
    zero cache usage. This function cannot authorize a call or release a hold.
    """
    reviewed = VERTEX_MODELS.get(model)
    if reviewed is None or usage.get("invalid", False) is not False:
        return None
    tariff = reviewed.tariff
    incoming, outgoing = usage.get("input_tokens"), usage.get("output_tokens")
    cached = usage.get("cached_input_tokens")
    reasoning = usage.get("reasoning_tokens")
    if cached is None and type(incoming) is int:
        if tariff.cached_input_rate is None:
            return None
        cached = incoming if tariff.cached_input_rate > tariff.input_rate else 0
    return usage_cost(
        tariff,
        input_tokens=incoming,
        output_tokens=outgoing,
        cached_input_tokens=cached,
        reasoning_output_tokens=reasoning,
    )
