"""Conservative reviewed tariff selection, not a new provider price claim.

Existing OpenAI rates originate in the repository's reviewed October table.
The detached Vertex candidate covers one exact documented standard text route.
It is not a release gate or proof of account access. Never infer prices from
a display name or use a previous attempt's tariff for a new one.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal, localcontext

from sigma.inference_adapter import Limits, WireAdmission
from sigma.provider_accounting import CandidateTariffs, Tariff, maximum_liability
from sigma.provider_vertex_models import VERTEX_MODELS
from sigma.research_sessions import MODEL_OUTPUT_LIMITS, TOKEN_PRICES_PER_MILLION


@dataclass(frozen=True)
class ReviewedBounds:
    input_tokens: int
    output_tokens: int
    tariff: Tariff | CandidateTariffs | None
    estimate_kind: str


def reviewed_openai_bounds(wire: WireAdmission) -> ReviewedBounds:
    """Preserve existing byte+overhead and long-context conservative bounds.

    Sponsored plan usage is a legacy API-rate-equivalent internal allowance,
    never asserted as actual OpenAI billed spend. The v1 receipt has no cache
    write child; charge uncached input at max(input, cache write) conservatively.
    A caller must identify this as an upper estimate, not exact invoice cost.
    """
    binding = wire.binding
    if binding.family != "openai" or binding.funding not in ("personal", "sponsored", "api_key"):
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
    estimate_kind = (
        "sponsored_api_rate_equivalent_upper_estimate"
        if binding.funding == "sponsored"
        else "metered_upper_estimate"
    )
    tariff = _openai_tariff(prices, input_bound)
    return ReviewedBounds(input_bound, wire.output_limit, tariff, estimate_kind)


def reviewed_gateway_bounds(
    wire: WireAdmission, tariffs: CandidateTariffs, *, input_bound: int | None = None
) -> ReviewedBounds:
    """Freeze all-candidate liability for an explicit registered gateway attempt."""
    binding = wire.binding
    if (
        binding.family != "gateway"
        or binding.kind != "gateway"
        or binding.funding != "api_key"
        or not binding.candidate_models
        or binding.default_candidate_model not in binding.candidate_models
        or {row.model for row in tariffs.candidates} != set(binding.candidate_models)
        or (
            binding.candidate_models == (binding.model,)
            and (
                len(tariffs.candidates) != 1 or tariffs.candidates[0].effort != binding.effort
            )
        )
        or any(
            row.tariff.cache_write_input_rate is None
            or any(band.cache_write_input_rate is None for band in row.tariff.context_bands)
            for row in tariffs.candidates
        )
        or not 0 < wire.body_bytes <= 4_000_000
        or wire.body_bytes != len(wire.body)
        or hashlib.sha256(wire.body).hexdigest() != wire.body_sha256
        or type(wire.output_limit) is not int
        or wire.output_limit <= 0
    ):
        raise ValueError("Unreviewed gateway candidate or wire bounds.")
    bound = wire.body_bytes + 8192 if input_bound is None else input_bound
    if type(bound) is not int or bound < wire.body_bytes:
        raise ValueError("Unreviewed gateway input bound.")
    return ReviewedBounds(
        bound,
        wire.output_limit,
        tariffs,
        "gateway_candidate_upper_bound",
    )


def _openai_tariff(prices: dict[str, float], input_bound: int) -> Tariff:
    with localcontext() as context:
        context.prec = 80
        long_context = input_bound > 272_000
        input_multiplier = Decimal(2 if long_context else 1)
        output_multiplier = Decimal("1.5" if long_context else "1")
        uncached = (
            max(Decimal(str(prices["input"])), Decimal(str(prices["cache_write"])))
            * input_multiplier
        )
        cached = Decimal(str(prices["cached_input"])) * input_multiplier
        output = Decimal(str(prices["output"])) * output_multiplier
    return Tariff(
        "openai-reviewed-2026-10-23:upper:" + ("long" if long_context else "short"),
        uncached,
        output,
        cached,
        output,
    )


# Sources reviewed 2026-12-10:
# https://cloud.google.com/model-garden/pricing (Gemini 3 / Standard / 3.5 Flash)
# https://docs.cloud.google.com/gemini/platform/models/gemini/3-5-flash
# https://docs.cloud.google.com/gemini/platform/models/capabilities/content-generation-parameters
# Global standard text rates are identical above/below the 200K tier.
# Cached input is a subset; output includes response and thinking.
_VERTEX_TARIFF = Tariff(
    "vertex-standard-3.5-flash-global-2026-12-10",
    Decimal("1.50"),
    Decimal("9.00"),
    Decimal("0.15"),
    Decimal("9.00"),
)
_VERTEX_INPUT_MAX = 1_048_576
_VERTEX_OUTPUT_MAX = 65_536


def research_headroom_upper_bound(
    limits: Limits,
    *,
    vertex_enabled: bool,
    gateway_tariffs: CandidateTariffs | None = None,
    gateway_input_capacity: int | None = None,
) -> tuple[int, Decimal]:
    """Worst single claim across registered route families, without selecting one.

    Use server wire limits, the same pricing tiers and full Vertex capacity.
    Personal may consume the same token envelope; its unknown subscription
    dollars are not estimated. Reserve metered headroom for a future payer
    switch. This is a ceiling, never entitlement or send permission.
    """
    input_bound = min(limits.max_request_bytes, 4_000_000) + 8192
    candidates = []
    for model, prices in TOKEN_PRICES_PER_MILLION.items():
        output_bound = min(limits.output_tokens, MODEL_OUTPUT_LIMITS[model])
        candidates.append(
            (
                input_bound + output_bound,
                maximum_liability(_openai_tariff(prices, input_bound), input_bound, output_bound),
            )
        )
    if vertex_enabled:
        for model in VERTEX_MODELS.values():
            output_bound = min(limits.output_tokens, model.output_tokens)
            candidates.append(
                (
                    model.input_tokens + output_bound,
                    maximum_liability(model.tariff, model.input_tokens, output_bound),
                )
            )
    if gateway_tariffs is not None:
        # Candidate limits are adapter-enforced at dispatch. Using the full
        # configured output limit here is deliberately conservative across
        # every frozen gateway (model, effort) tariff pair.
        gateway_bound = input_bound if gateway_input_capacity is None else gateway_input_capacity
        candidates.append(
            (
                gateway_bound + limits.output_tokens,
                maximum_liability(gateway_tariffs, gateway_bound, limits.output_tokens),
            )
        )
    return max(item[0] for item in candidates), max(item[1] for item in candidates)


def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate Vertex wire field.")
        result[key] = value
    return result


def _text_parts(content: object) -> bool:
    if not isinstance(content, dict) or set(content) - {"role", "parts"}:
        return False
    parts = content.get("parts")
    return (
        isinstance(parts, list)
        and bool(parts)
        and all(
            isinstance(part, dict) and set(part) == {"text"} and isinstance(part["text"], str)
            for part in parts
        )
    )


def reviewed_vertex_bounds(wire: WireAdmission) -> ReviewedBounds:
    """Detached conservative bound for one ordinary global text request.

    Use the whole documented input capacity until a reviewed exact scoped
    token-count contract exists; bytes/4 is not a hard bound. The documented
    maxOutputTokens includes reasoning and visible output. Explicit caches,
    tools, multimodal input, extra candidates and alternate service tiers
    require separate billable-category review. Never make this a fallback.
    """
    binding = wire.binding
    model = VERTEX_MODELS.get(binding.model)
    if (
        model is None
        or binding.family != "vertex"
        or binding.kind != "gemini"
        or binding.funding != "google_project"
        or binding.location != "global"
        or binding.effort not in model.efforts
        or type(wire.output_limit) is not int
        or not 0 < wire.output_limit <= model.output_tokens
        or not 0 < wire.body_bytes <= 4_000_000
        or wire.body_bytes != len(wire.body)
        or wire.body_sha256 != hashlib.sha256(wire.body).hexdigest()
    ):
        raise ValueError("Unreviewed Vertex model or wire bounds.")
    try:
        body = json.loads(wire.body, object_pairs_hook=_unique_json_object)
    except (ValueError, UnicodeError):
        raise ValueError("Invalid Vertex wire.") from None
    if not isinstance(body, dict) or set(body) - {
        "contents",
        "systemInstruction",
        "generationConfig",
        "safetySettings",
    }:
        raise ValueError("Unreviewed Vertex billable category.")
    contents = body.get("contents")
    if (
        not isinstance(contents, list)
        or not contents
        or not all(
            _text_parts(content) and content.get("role") in {"user", "model"}
            for content in contents
        )
        or ("systemInstruction" in body and not _text_parts(body["systemInstruction"]))
    ):
        raise ValueError("Unreviewed Vertex content.")
    config = body.get("generationConfig")
    if not isinstance(config, dict) or set(config) - {
        "maxOutputTokens",
        "thinkingConfig",
        "responseMimeType",
        "responseSchema",
        "responseJsonSchema",
        "responseModalities",
        "candidateCount",
        "temperature",
        "topP",
        "topK",
        "stopSequences",
        "seed",
    }:
        raise ValueError("Unreviewed Vertex generation configuration.")
    if (
        type(config.get("maxOutputTokens")) is not int
        or config["maxOutputTokens"] != wire.output_limit
        or config.get("thinkingConfig") != {"thinkingLevel": binding.effort.upper()}
        or type(config.get("candidateCount", 1)) is not int
        or config.get("candidateCount", 1) != 1
        or config.get("responseModalities", ["TEXT"]) != ["TEXT"]
        or config.get("responseMimeType") not in (None, "text/plain", "application/json")
    ):
        raise ValueError("Unreviewed Vertex generation bounds.")
    return ReviewedBounds(
        model.input_tokens,
        wire.output_limit,
        _VERTEX_TARIFF if binding.model == "gemini-3.5-flash" else model.tariff,
        "google_project_standard_text_upper_estimate",
    )
