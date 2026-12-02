"""Common preparation and source-relative reconstruction of role input text."""

from __future__ import annotations

import json
from typing import Any

from sigma.context_optimization import OptimizationConfig, compact_json, mixed, pipeline, toon
from sigma.context_optimization.tokenization import counter_for_model


def is_mixed(text: str) -> bool:
    return text.startswith(mixed.HEADER)


def decode_context(text: str) -> Any:
    """Decode actual input without consulting preferences or changing its bytes."""
    try:
        if is_mixed(text):
            return mixed.decode(text, toon.codec())
        if pipeline.is_encoded(text):
            return pipeline.decode(text)
        return json.loads(text)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Context representation unavailable or corrupt") from exc


def canonical_text(text: str) -> str:
    return json.dumps(decode_context(text), ensure_ascii=False)


def verify_context(original: str, prepared: str, config: OptimizationConfig) -> None:
    """Independent source-relative verifier, never calls an encoder."""
    if prepared == original:
        return
    if config.version == 3:
        if not config.enabled:
            raise ValueError("Unconfigured context transformation")
        pipeline.verify(original, prepared)
        return
    if is_mixed(prepared):
        if not config.toon or canonical_text(prepared) != original:
            raise ValueError("Mixed context does not reconstruct the canonical input")
        return
    if not config.compact_json:
        raise ValueError("Unconfigured context transformation")
    compact_json.verify_equivalent(original, prepared)


def prepare_input(
    original: str, config: OptimizationConfig, *, model: str, measure: bool
) -> tuple[str, dict[str, Any]]:
    # Token counting is only requested for actual attempt preparation, not
    # ordinary preliminary quotes. Actual admission always uses the saved wire.
    counter = counter_for_model(model) if measure and config.enabled else None
    if config.version == 3:
        result = pipeline.prepare(
            original,
            counter.count if counter else None,
            measure=measure and config.enabled,
        )
        return result.text, {
            **result.metadata,
            "tokenizer": counter.identity if counter else None,
        }
    if not config.toon:
        from sigma.context_optimization import prepare_context

        prepared = prepare_context(original, config, tokenizer=counter)
        return prepared.text, {
            **prepared.measurement.as_metadata(),
            "json_status": prepared.measurement.status,
            "toon_status": "disabled",
            "json_intermediate_bytes": prepared.measurement.final_bytes,
            "json_intermediate_tokens": prepared.measurement.final_tokens,
            "selection_metric": "not_applicable",
        }
    candidate = mixed.prepare_candidate(
        original, compact=config.compact_json, use_toon=True, tokenizer=counter
    )
    stage = candidate.json_measurement
    final_bytes = len(candidate.text.encode("utf-8"))
    baseline_tokens = stage.baseline_tokens
    final_tokens = candidate.final_tokens
    status = (
        "applied"
        if candidate.text != original
        else (
            "fallback"
            if stage.status == "fallback"
            or candidate.toon_status
            in (
                "toon_unavailable",
                "toon_version_mismatch",
                "toon_initialization_failed",
                "toon_fallback",
                "toon_roundtrip_failed",
                "toon_block_integrity_rejected",
            )
            else "unchanged"
        )
    )
    return candidate.text, {
        "status": status,
        "baseline_bytes": stage.baseline_bytes,
        "final_bytes": final_bytes,
        "baseline_tokens": baseline_tokens,
        "final_tokens": final_tokens,
        "saved_tokens": (
            baseline_tokens - final_tokens
            if baseline_tokens is not None and final_tokens is not None
            else None
        ),
        "tokenizer": stage.tokenizer,
        "elapsed_seconds": candidate.elapsed_seconds,
        "json_status": stage.status,
        "toon_status": candidate.toon_status,
        "json_intermediate_bytes": stage.final_bytes,
        "json_intermediate_tokens": stage.final_tokens,
        "toon_codec_version": candidate.codec_version,
        "toon_block_counts": candidate.block_counts,
        "toon_blocks_selected": len(candidate.blocks),
        "selection_metric": "tokens" if counter is not None else "utf8_bytes",
    }
