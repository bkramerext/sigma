"""Measure a provider-request JSONL corpus without sending any requests."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from sigma.context_optimization import TokenCounter, _measure_tokens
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
        raise ValueError("Expected a single text context")
    return value


def benchmark(path: Path, tokenizer: TokenCounter | None = None) -> dict[str, Any]:
    results: dict[str, list[dict[str, Any]]] = {key: [] for key in CONFIGURATIONS}
    with path.open(encoding="utf-8") as source:
        for number, line in enumerate(source, start=1):
            if not line.strip():
                continue
            entry = json.loads(line)
            original = _context(entry)
            baseline_tokens = _measure_tokens(tokenizer, original)
            baseline_bytes = len(original.encode("utf-8"))
            stages: dict[str, tuple[int, int | None]] = {}
            for label, (compact, use_toon) in CONFIGURATIONS.items():
                candidate = prepare_candidate(
                    original, compact=compact, use_toon=use_toon, tokenizer=tokenizer
                )
                final_tokens = (
                    baseline_tokens
                    if candidate.text == original
                    else _measure_tokens(tokenizer, candidate.text)
                )
                final_bytes = len(candidate.text.encode("utf-8"))
                stages[label] = (final_bytes, final_tokens)
                prior_bytes, prior_tokens = (
                    stages["100-json"] if compact and use_toon else (baseline_bytes, baseline_tokens)
                )
                json_final_tokens = prior_tokens if use_toon else final_tokens
                results[label].append(
                    {
                        "line": number,
                        "role": entry.get("role"),
                        "baseline_bytes": baseline_bytes,
                        "final_bytes": final_bytes,
                        "json_stage_saved_bytes": baseline_bytes - prior_bytes if use_toon else (
                            baseline_bytes - final_bytes if compact else 0
                        ),
                        "toon_stage_saved_bytes": prior_bytes - final_bytes if use_toon else 0,
                        "json_stage_saved_tokens": (
                            baseline_tokens - json_final_tokens
                            if compact and baseline_tokens is not None
                            and json_final_tokens is not None else None
                        ),
                        "toon_stage_saved_tokens": (
                            prior_tokens - final_tokens if use_toon and prior_tokens is not None
                            and final_tokens is not None else None
                        ),
                        "baseline_tokens": baseline_tokens,
                        "final_tokens": final_tokens,
                        "status": candidate.status,
                        "toon_blocks": candidate.blocks,
                        "codec_version": candidate.codec_version,
                        "elapsed_seconds": candidate.elapsed_seconds,
                    }
                )
    summaries = {}
    for label, rows in results.items():
        measured = [
            row for row in rows
            if row["baseline_tokens"] is not None and row["final_tokens"] is not None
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
            "measured_requests": len(measured),
            "baseline_tokens": token_baseline if measured else None,
            "final_tokens": token_final if measured else None,
            "saved_tokens": token_baseline - token_final if measured else None,
            "toon_applied_requests": sum(row["status"] == "toon_applied" for row in rows),
            "toon_unavailable_requests": sum(
                row["status"] in {"toon_unavailable", "toon_version_mismatch", "toon_initialization_failed"}
                for row in rows
            ),
            "rows": rows,
        }
    return {
        "scope": "context text including mixed-format framing; excludes provider billing",
        "selection_metric": "tokens" if tokenizer is not None else "utf8_bytes",
        "tokenizer": tokenizer.identity if tokenizer is not None else None,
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
