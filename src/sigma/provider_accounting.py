"""Pure B4 rate/usage arithmetic; no funding ledger or dispatch side effects."""

from dataclasses import dataclass
from decimal import Decimal, localcontext

_MILLION = Decimal(1_000_000)


def _tokens(value: int | None) -> bool:
    return type(value) is int and 0 <= value <= 2**53 - 1


@dataclass(frozen=True)
class Tariff:
    """Frozen USD per million inclusive token rates, for one reviewed binding.

    Cached input and reasoning output are subsets, not additional totals.
    None means that rate is unknown, never a free token price.
    """

    revision: str
    input_rate: Decimal
    output_rate: Decimal
    cached_input_rate: Decimal | None = None
    reasoning_output_rate: Decimal | None = None

    def __post_init__(self) -> None:
        if not self.revision:
            raise ValueError("Missing tariff revision")
        for rate in (
            self.input_rate,
            self.output_rate,
            self.cached_input_rate,
            self.reasoning_output_rate,
        ):
            exponent = rate.as_tuple().exponent if isinstance(rate, Decimal) else None
            if rate is not None and (
                not isinstance(rate, Decimal)
                or not rate.is_finite()
                or rate < 0
                or rate > Decimal("1000000")
                or len(rate.as_tuple().digits) > 24
                or not isinstance(exponent, int)
                or exponent < -18
            ):
                raise ValueError("Invalid tariff")
        if self.input_rate is None or self.output_rate is None:
            raise ValueError("Unknown required tariff")


def maximum_liability(
    tariff: Tariff | None,
    input_bound: int,
    output_bound: int,
) -> Decimal:
    """Conservative ceiling without assuming any cache discount."""
    if tariff is None or not _tokens(input_bound) or not _tokens(output_bound):
        raise ValueError("Unknown required liability")
    if output_bound == 0:
        raise ValueError("Missing output bound")
    if tariff.cached_input_rate is None or tariff.reasoning_output_rate is None:
        raise ValueError("Unknown required child tariff")
    input_rate = max(tariff.input_rate, tariff.cached_input_rate)
    output_rate = max(tariff.output_rate, tariff.reasoning_output_rate)
    # Bounded coefficients and token counts make precision 80 exact, even
    # when a caller has changed the ambient Decimal context.
    with localcontext() as context:
        context.prec = 80
        return (input_rate * input_bound + output_rate * output_bound) / _MILLION


def usage_cost(
    tariff: Tariff | None,
    *,
    input_tokens: int | None,
    output_tokens: int | None,
    cached_input_tokens: int | None,
    reasoning_output_tokens: int | None,
    invalid_usage: bool = False,
) -> Decimal | None:
    """Return known cost, or None for missing/invalid usage or unknown rate.

    A missing child count is acceptable only when the child's price is exactly
    the same as its parent. A missing total is never treated as zero.
    """
    if invalid_usage or tariff is None or not _tokens(input_tokens) or not _tokens(output_tokens):
        return None
    assert input_tokens is not None and output_tokens is not None

    def subtotal(total: int, child: int | None, rate: Decimal, child_rate: Decimal | None):
        if child is None:
            return total * rate if child_rate == rate or total == 0 else None
        if not _tokens(child) or child > total:
            return None
        if child and child_rate is None:
            return None
        return (total - child) * rate + child * (child_rate or Decimal(0))

    with localcontext() as context:
        context.prec = 80
        input_cost = subtotal(
            input_tokens, cached_input_tokens, tariff.input_rate, tariff.cached_input_rate
        )
        output_cost = subtotal(
            output_tokens, reasoning_output_tokens, tariff.output_rate, tariff.reasoning_output_rate
        )
        if input_cost is None or output_cost is None:
            return None
        return (input_cost + output_cost) / _MILLION
