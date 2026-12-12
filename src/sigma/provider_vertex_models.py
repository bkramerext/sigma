"""Reviewed global standard text-only Vertex compatibility.

This registry is not a model entitlement or list of models accessible to any
account. Exact publisher metadata must intersect it before selection.
Source reviewed 2026-12-12:
https://docs.cloud.google.com/gemini/platform/models/guides/gemini-3-6-flash
https://docs.cloud.google.com/gemini/platform/models/guides/gemini-3-7-flash
https://docs.cloud.google.com/gemini/platform/models/guides/gemini-3-8-flash
https://cloud.google.com/model-garden/pricing
"""

from dataclasses import dataclass
from decimal import Decimal

from sigma.provider_accounting import Tariff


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


# Use the published post-promotion standard rates for the conservative
# estimate; do not count credits or December discounts as durable headroom.
VERTEX_MODELS = {
    item.model: item
    for item in (
        _flash("3.5", ("minimal", "low", "medium", "high"), "9.00"),
        _flash("3.6", ("minimal", "low", "medium", "high"), "7.50"),
        _flash("3.7", ("low", "medium", "high"), "7.50"),
        _flash("3.8", ("low", "medium", "high"), "7.50"),
    )
}
