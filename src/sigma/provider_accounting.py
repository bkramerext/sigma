"""Pure B4 rate/usage arithmetic; no funding ledger or dispatch side effects."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sigma.inference_adapter import AttemptReceipt, InferenceBinding

_MILLION = Decimal(1_000_000)


def _tokens(value: int | None) -> bool:
    return type(value) is int and 0 <= value <= 2**53 - 1


@dataclass(frozen=True)
class ContextRateBand:
    """A reviewed pricing tier beginning at this inclusive input-token count."""

    min_input_tokens: int
    input_rate: Decimal
    output_rate: Decimal
    cached_input_rate: Decimal
    reasoning_output_rate: Decimal
    cache_write_input_rate: Decimal

    def __post_init__(self) -> None:
        if type(self.min_input_tokens) is not int or not 0 < self.min_input_tokens < 2**53:
            raise ValueError("Invalid context pricing threshold")
        for rate in (
            self.input_rate,
            self.output_rate,
            self.cached_input_rate,
            self.reasoning_output_rate,
            self.cache_write_input_rate,
        ):
            _require_rate(rate)


def _require_rate(rate: Decimal) -> None:
    exponent = rate.as_tuple().exponent if isinstance(rate, Decimal) else None
    if (
        not isinstance(rate, Decimal)
        or not rate.is_finite()
        or rate < 0
        or rate > Decimal(1000000)
        or len(rate.as_tuple().digits) > 24
        or not isinstance(exponent, int)
        or exponent < -18
    ):
        raise ValueError("Invalid tariff")


@dataclass(frozen=True)
class Tariff:
    """Frozen USD per million inclusive tokens and optional disjoint cache writes.

    Cached reads/writes are disjoint subsets of input; reasoning is a subset
    of output. Historical five-field Tariff serialization remains unchanged.
    """

    revision: str
    input_rate: Decimal
    output_rate: Decimal
    cached_input_rate: Decimal | None = None
    reasoning_output_rate: Decimal | None = None
    cache_write_input_rate: Decimal | None = None
    context_bands: tuple[ContextRateBand, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.revision, str) or not self.revision:
            raise ValueError("Missing tariff revision")
        if self.input_rate is None or self.output_rate is None:
            raise ValueError("Unknown required tariff")
        for rate in (
            self.input_rate,
            self.output_rate,
            self.cached_input_rate,
            self.reasoning_output_rate,
            self.cache_write_input_rate,
        ):
            if rate is not None:
                _require_rate(rate)
        if not isinstance(self.context_bands, tuple):
            raise TypeError("Invalid context pricing bands")
        prior = 0
        for band in self.context_bands:
            if not isinstance(band, ContextRateBand) or band.min_input_tokens <= prior:
                raise ValueError("Unordered context pricing bands")
            prior = band.min_input_tokens


@dataclass(frozen=True)
class CandidateTariff:
    model: str
    effort: str
    tariff: Tariff

    def __post_init__(self) -> None:
        if (
            not isinstance(self.model, str)
            or not self.model.strip()
            or self.model.strip() != self.model
            or not isinstance(self.effort, str)
            or not self.effort.strip()
            or not isinstance(self.tariff, Tariff)
        ):
            raise ValueError("Invalid candidate tariff")


@dataclass(frozen=True)
class CandidateTariffs:
    """One frozen reviewed rate universe for an authorized gateway candidate set."""

    revision: str
    candidates: tuple[CandidateTariff, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.revision, str) or not self.revision or not self.candidates:
            raise ValueError("Missing candidate tariff evidence")
        if not isinstance(self.candidates, tuple) or any(
            not isinstance(row, CandidateTariff) for row in self.candidates
        ):
            raise ValueError("Invalid candidate tariff evidence")
        identities = [(row.model, row.effort) for row in self.candidates]
        if len(set(identities)) != len(identities):
            raise ValueError("Duplicate candidate tariff evidence")


def covers_requested_cost(ceiling: Decimal | None, requested: object) -> bool:
    """An explicit dollar cap requires a finite, no-larger all-payer ceiling.

    The caller must supply None for a metered-only (subscription-excluding)
    budget. This is a comparison of already-authorized ceilings, not funding.
    """
    if requested is None:
        return True
    if type(requested) not in (int, float) or not isinstance(ceiling, Decimal):
        return False
    requested_decimal = Decimal(str(requested))
    return (
        requested_decimal.is_finite()
        and requested_decimal > 0
        and ceiling.is_finite()
        and 0 < ceiling <= requested_decimal
    )


def _rate_profile(tariff: Tariff, input_count: int) -> Tariff | ContextRateBand:
    profile: Tariff | ContextRateBand = tariff
    for band in tariff.context_bands:
        if input_count < band.min_input_tokens:
            break
        profile = band
    return profile


def maximum_liability(
    tariff: Tariff | CandidateTariffs | None,
    input_bound: int,
    output_bound: int,
) -> Decimal:
    """Conservative bound across applicable bands, cached writes and candidates."""
    if isinstance(tariff, CandidateTariffs):
        return max(
            maximum_liability(row.tariff, input_bound, output_bound) for row in tariff.candidates
        )
    if tariff is None or not _tokens(input_bound) or not _tokens(output_bound):
        raise ValueError("Unknown required liability")
    if output_bound == 0:
        raise ValueError("Missing output bound")
    eligible: tuple[Tariff | ContextRateBand, ...] = (
        tariff,
        *(band for band in tariff.context_bands if band.min_input_tokens <= input_bound),
    )
    with localcontext() as context:
        context.prec = 80
        amounts: list[Decimal] = []
        for profile in eligible:
            if profile.cached_input_rate is None or profile.reasoning_output_rate is None:
                raise ValueError("Unknown required child tariff")
            input_rate = max(
                rate
                for rate in (
                    profile.input_rate,
                    profile.cached_input_rate,
                    profile.cache_write_input_rate,
                )
                if rate is not None
            )
            output_rate = max(profile.output_rate, profile.reasoning_output_rate)
            amounts.append((input_rate * input_bound + output_rate * output_bound) / _MILLION)
        return max(amounts)


def usage_cost(
    tariff: Tariff | None,
    *,
    input_tokens: int | None,
    output_tokens: int | None,
    cached_input_tokens: int | None,
    reasoning_output_tokens: int | None,
    invalid_usage: bool = False,
    cache_write_input_tokens: int | None = None,
) -> Decimal | None:
    """Exact billable input/read/write and inclusive output when evidence suffices.

    An unobserved child is harmless only when its price equals the parent
    price (or no parent tokens exist). Never imply that missing means zero.
    """
    if invalid_usage or tariff is None or not _tokens(input_tokens) or not _tokens(output_tokens):
        return None
    assert input_tokens is not None and output_tokens is not None
    profile = _rate_profile(tariff, input_tokens)

    def known_bucket(
        total: int, count: int | None, parent_rate: Decimal, child_rate: Decimal | None
    ) -> int | None:
        if count is None:
            return 0 if child_rate == parent_rate or total == 0 else None
        if not _tokens(count) or count > total or (count > 0 and child_rate is None):
            return None
        return count

    read = known_bucket(
        input_tokens, cached_input_tokens, profile.input_rate, profile.cached_input_rate
    )
    write = (
        0
        if profile.cache_write_input_rate is None and cache_write_input_tokens is None
        else known_bucket(
            input_tokens,
            cache_write_input_tokens,
            profile.input_rate,
            profile.cache_write_input_rate,
        )
    )
    thinking = known_bucket(
        output_tokens,
        reasoning_output_tokens,
        profile.output_rate,
        profile.reasoning_output_rate,
    )
    if read is None or write is None or thinking is None or read + write > input_tokens:
        return None
    with localcontext() as context:
        context.prec = 80
        input_cost = (
            (input_tokens - read - write) * profile.input_rate
            + read * (profile.cached_input_rate or Decimal(0))
            + write * (profile.cache_write_input_rate or Decimal(0))
        )
        output_cost = (output_tokens - thinking) * profile.output_rate + thinking * (
            profile.reasoning_output_rate or Decimal(0)
        )
        return (input_cost + output_cost) / _MILLION


# Reviewed 2026-12-13, Vertex context caching limits and UsageMetadata:
# https://docs.cloud.google.com/gemini/platform/models/capabilities/context-caching
# https://docs.cloud.google.com/gemini-enterprise-agent-platform/reference/rest/v1beta1/GenerateContentResponse
# Keep exact reviewed model IDs and limits stable for historical proof.
# Do not guess from model-name prefixes or apply a default to new models.
_VERTEX_CACHE_MINIMUM = {
    "gemini-3.5-flash": 4096,
    "gemini-3.6-flash": 4096,
    "gemini-3.7-flash": 6144,
    "gemini-3.8-flash": 6144,
    "gemini-4-argon": 4096,
    "gemini-4-carbon": 4096,
    "gemini-4-neon": 4096,
    "gemini-4-hydrogen": 4096,
}


def settlement_cache_tokens(binding: InferenceBinding, receipt: AttemptReceipt) -> int | None:
    """Use an observed count, or derive zero for a proven ineligible prompt.

    This is a billing derivation, not a modification of provider evidence.
    Raw observations and their digests must retain the original absent count.
    """
    usage = receipt.usage
    minimum = _VERTEX_CACHE_MINIMUM.get(binding.model)
    if (
        usage.cached_input_tokens is None
        and binding.family == "vertex"
        and binding.location == "global"
        and minimum is not None
        and receipt.state == "terminal"
        and receipt.http_status == 200
        and not usage.invalid
        and _tokens(usage.input_tokens)
        and _tokens(usage.output_tokens)
        and usage.input_tokens is not None
        and usage.input_tokens < minimum
    ):
        return 0
    return usage.cached_input_tokens


# The revision is part of the immutable per-attempt tariff snapshot. It opts
# new reviewed ordinary Vertex attempts into a conservative cost estimate
# when cache eligibility does not establish an exact child count. Historical
# attempts do not silently inherit this policy, and usage evidence is unchanged.
_VERTEX_CACHE_UPPER_V1 = ":cache-unknown-upper-v1"


def _vertex_cache_upper_revision(binding: InferenceBinding) -> str | None:
    if (
        binding.family != "vertex"
        or binding.kind != "gemini"
        or binding.funding != "google_project"
        or binding.location != "global"
        or binding.model not in _VERTEX_CACHE_MINIMUM
    ):
        return None
    if binding.model == "gemini-3.5-flash":
        return "vertex-standard-3.5-flash-global-2026-12-10"
    return f"vertex-standard-{binding.model.removeprefix('gemini-')}-global-2026-12-12-upper"


def ordinary_vertex_settlement_tariff(binding: InferenceBinding, tariff: Tariff) -> Tariff:
    """Version the upper-estimate policy at admission, never at replay."""
    expected = _vertex_cache_upper_revision(binding)
    if expected is None or tariff.revision != expected:
        raise ValueError("Unreviewed ordinary Vertex settlement tariff.")
    return Tariff(
        tariff.revision + _VERTEX_CACHE_UPPER_V1,
        tariff.input_rate,
        tariff.output_rate,
        tariff.cached_input_rate,
        tariff.reasoning_output_rate,
    )


def receipt_usage_cost(
    tariff: Tariff | CandidateTariffs | None, binding: InferenceBinding, receipt: AttemptReceipt
) -> Decimal | None:
    """Reproduce the immutable tariff's receipt-based estimated liability.

    Unknown cache usage is never represented as a measured zero. On a newly
    admitted, reviewed ordinary Vertex attempt only, valid terminal totals
    suffice to bound the cost using the more expensive possible cache split.
    This is a local budget estimate, not Google's invoice or a new charge.
    """
    if receipt.state != "terminal":
        return None
    if binding.family == "gateway":
        usage = receipt.usage
        if (
            receipt.http_status != 200
            or usage.invalid
            or not binding.permits_served_model(receipt.observed_served_model)
        ):
            return None
        selected: Tariff | None
        if isinstance(tariff, CandidateTariffs):
            if not binding.candidate_models or {row.model for row in tariff.candidates} != set(
                binding.candidate_models
            ):
                return None
            choices = [
                row
                for row in tariff.candidates
                if row.model == receipt.observed_served_model
                and (
                    receipt.observed_served_effort is None
                    or row.effort == receipt.observed_served_effort
                )
            ]
            if len(choices) != 1:
                return None
            selected = choices[0].tariff
        else:
            if binding.candidate_models:
                return None
            if receipt.observed_served_effort not in (None, binding.effort):
                return None
            selected = tariff
        if (
            selected is None
            or selected.cache_write_input_rate is None
            or any(band.cache_write_input_rate is None for band in selected.context_bands)
        ):
            return None
        return usage_cost(
            selected,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cached_input_tokens=usage.cached_input_tokens,
            cache_write_input_tokens=usage.cache_write_input_tokens,
            reasoning_output_tokens=usage.reasoning_output_tokens,
            invalid_usage=usage.invalid,
        )
    if isinstance(tariff, CandidateTariffs):
        return None
    expected = _vertex_cache_upper_revision(binding)
    if (
        tariff is not None
        and tariff.revision.endswith(_VERTEX_CACHE_UPPER_V1)
        and (
            expected is None
            or tariff.revision != expected + _VERTEX_CACHE_UPPER_V1
            or receipt.http_status != 200
            or tariff.cached_input_rate is None
            or tariff.reasoning_output_rate is None
        )
    ):
        return None
    usage = receipt.usage
    cached = settlement_cache_tokens(binding, receipt)
    measured = usage_cost(
        tariff,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cached_input_tokens=cached,
        reasoning_output_tokens=usage.reasoning_output_tokens,
        invalid_usage=usage.invalid,
    )
    if measured is not None:
        return measured
    if (
        tariff is None
        or expected is None
        or tariff.revision != expected + _VERTEX_CACHE_UPPER_V1
        or receipt.http_status != 200
        or usage.invalid
        or cached is not None
        or not _tokens(usage.input_tokens)
        or not _tokens(usage.output_tokens)
        or tariff.cached_input_rate is None
        or tariff.reasoning_output_rate is None
    ):
        return None
    # This split is a mathematical maximum over all possible cached counts,
    # not a provider observation. Output still requires independently
    # sufficient evidence for its tariff; missing/invalid totals never settle.
    worst_cache_split = usage.input_tokens if tariff.cached_input_rate > tariff.input_rate else 0
    return usage_cost(
        tariff,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cached_input_tokens=worst_cache_split,
        reasoning_output_tokens=usage.reasoning_output_tokens,
        invalid_usage=usage.invalid,
    )
