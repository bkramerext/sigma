"""Measure a provider-request JSONL corpus without sending any requests."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

from sigma.context_optimization import TokenCounter
from sigma.context_optimization.mixed import prepare_candidate

CONFIGURATIONS = {
    "000-baseline": (False, False),
    "100-json": (True, False),
    "010-toon": (False, True),
    "110-json-toon": (True, True),
}


def _context(row: dict[str, Any]) -> str:
    value = row["body"]["input"]
    if isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict):
        value = value[0].get("content")
    if not isinstance(value, str):
        raise TypeError("Expected a single text context")
    return value


def benchmark(path: Path, tokenizer: TokenCounter | None = None) -> dict[str, Any]:
    results: dict[str, list[dict[str, Any]]] = {key: [] for key in CONFIGURATIONS}
    with path.open(encoding="utf-8") as source:
        for number, line in enumerate(source, start=1):
            if not line.strip():
                continue
            entry = json.loads(line)
            original = _context(entry)
            # Per-request cache includes unknown counts, so identical text
            # never gets contradictory measurements across stages/arms.
            token_cache: dict[str, int | None] = {}

            def cached_count(value: str, token_cache=token_cache) -> int:
                if value not in token_cache:
                    from sigma.context_optimization import _measure_tokens

                    token_cache[value] = _measure_tokens(tokenizer, value)
                count = token_cache[value]
                if count is None:
                    raise ValueError("Token count unavailable")
                return count

            counter = TokenCounter(tokenizer.identity, cached_count) if tokenizer else None
            for label, (compact, use_toon) in CONFIGURATIONS.items():
                candidate = prepare_candidate(
                    original, compact=compact, use_toon=use_toon, tokenizer=counter
                )

                stage = candidate.json_measurement
                baseline_bytes = stage.baseline_bytes
                final_bytes = len(candidate.text.encode("utf-8"))
                baseline_tokens = stage.baseline_tokens
                prior_tokens = stage.final_tokens
                final_tokens = candidate.final_tokens
                results[label].append(
                    {
                        "line": number,
                        "context_sha256": hashlib.sha256(original.encode("utf-8")).hexdigest(),
                        "role": entry.get("role"),
                        "baseline_bytes": baseline_bytes,
                        "json_intermediate_bytes": stage.final_bytes,
                        "final_bytes": final_bytes,
                        "json_stage_saved_bytes": baseline_bytes - stage.final_bytes,
                        "toon_stage_saved_bytes": stage.final_bytes - final_bytes,
                        "json_stage_saved_tokens": stage.saved_tokens,
                        "toon_stage_saved_tokens": (
                            prior_tokens - final_tokens
                            if prior_tokens is not None and final_tokens is not None
                            else None
                        ),
                        "baseline_tokens": baseline_tokens,
                        "json_intermediate_tokens": prior_tokens,
                        "final_tokens": final_tokens,
                        "json_status": stage.status,
                        "toon_status": candidate.toon_status,
                        "status": candidate.status,
                        "toon_blocks": candidate.blocks,
                        "toon_block_counts": candidate.block_counts,
                        "codec_version": candidate.codec_version,
                        "elapsed_seconds": candidate.elapsed_seconds,
                    }
                )
    # Rank realized savings only on the intersection of requests whose
    # entire stage chain is measured in every arm. Keep arm-local coverage
    # visible separately; do not mistake a failed candidate measurement for
    # evidence that the unavailable candidate cannot save tokens.
    def measured_keys(rows: list[dict[str, Any]]) -> set[tuple[int, str]]:
        return {
            (row["line"], row["context_sha256"])
            for row in rows
            if all(
                row[key] is not None
                for key in ("baseline_tokens", "json_intermediate_tokens", "final_tokens")
            )
        }

    matched = set.intersection(*(measured_keys(rows) for rows in results.values()))
    summaries = {}
    for label, rows in results.items():
        measured = [
            row
            for row in rows
            if all(
                row[key] is not None
                for key in ("baseline_tokens", "json_intermediate_tokens", "final_tokens")
            )
        ]
        comparable = [
            row for row in measured if (row["line"], row["context_sha256"]) in matched
        ]
        baseline = sum(row["baseline_bytes"] for row in rows)
        final = sum(row["final_bytes"] for row in rows)
        token_baseline = sum(row["baseline_tokens"] for row in measured)
        token_final = sum(row["final_tokens"] for row in measured)
        summaries[label] = {
            "requests": len(rows),
            "baseline_bytes": baseline,
            "final_bytes": final,
            "saved_bytes": baseline - final,
            "json_stage_saved_bytes": sum(row["json_stage_saved_bytes"] for row in rows),
            "toon_stage_saved_bytes": sum(row["toon_stage_saved_bytes"] for row in rows),
            "measured_requests": len(measured),
            "matched_measured_requests": len(comparable),
            "matched_baseline_tokens": (
                sum(row["baseline_tokens"] for row in comparable) if comparable else None
            ),
            "matched_final_tokens": (
                sum(row["final_tokens"] for row in comparable) if comparable else None
            ),
            "matched_saved_tokens": (
                sum(row["baseline_tokens"] - row["final_tokens"] for row in comparable)
                if comparable
                else None
            ),
            "matched_json_stage_saved_tokens": (
                sum(row["json_stage_saved_tokens"] for row in comparable) if comparable else None
            ),
            "matched_toon_stage_saved_tokens": (
                sum(row["toon_stage_saved_tokens"] for row in comparable) if comparable else None
            ),
            "toon_measurement_incomplete_requests": sum(
                row["toon_status"] == "toon_token_count_unavailable"
                or row["toon_block_counts"]["token_count_unavailable"] > 0
                for row in rows
            ),
            "json_stage_saved_tokens": (
                sum(row["json_stage_saved_tokens"] for row in measured) if measured else None
            ),
            "toon_stage_saved_tokens": (
                sum(row["toon_stage_saved_tokens"] for row in measured) if measured else None
            ),
            "baseline_tokens": token_baseline if measured else None,
            "final_tokens": token_final if measured else None,
            "saved_tokens": token_baseline - token_final if measured else None,
            "toon_applied_requests": sum(row["status"] == "toon_applied" for row in rows),
            "toon_unavailable_requests": sum(
                row["status"]
                in {"toon_unavailable", "toon_version_mismatch", "toon_initialization_failed"}
                for row in rows
            ),
            "rows": rows,
        }
    return {
        "scope": "context text including mixed-format framing; excludes provider billing",
        "selection_metric": "tokens" if tokenizer is not None else "utf8_bytes",
        "tokenizer": tokenizer.identity if tokenizer is not None else None,
        "comparative_token_coverage": {
            "matched_requests": len(matched),
            "total_requests": len(results["000-baseline"]),
            "ranking_basis": "matched_saved_tokens" if matched else None,
            "qualification": "Realized savings only; unmeasured candidate benefit remains unknown.",
        },
        "configurations": summaries,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path)
    parser.add_argument("--encoding", help="Explicit optional tiktoken encoding; may fetch vocab")
    args = parser.parse_args()
    tokenizer = None
    if args.encoding:
        import tiktoken  # type: ignore[import-not-found]

        encoding = tiktoken.get_encoding(args.encoding)
        tokenizer = TokenCounter(
            f"tiktoken/{tiktoken.__version__}/{encoding.name}",
            lambda value: len(encoding.encode_ordinary(value)),
        )
    print(json.dumps(benchmark(args.corpus, tokenizer), indent=2))


if __name__ == "__main__":
    main()
