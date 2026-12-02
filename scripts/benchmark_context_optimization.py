"""Measure a provider-request JSONL corpus without sending any requests."""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from sigma.context_optimization import OptimizationConfig, TokenCounter, prepare_context


def _context(row: dict[str, Any]) -> str:
    value = row["body"]["input"]
    if isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict):
        value = value[0].get("content")
    if not isinstance(value, str):
        raise ValueError("Expected a single text context")
    return value


def benchmark(path: Path, tokenizer: TokenCounter | None = None) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as source:
        for number, line in enumerate(source, start=1):
            if not line.strip():
                continue
            entry = json.loads(line)
            result = prepare_context(
                _context(entry), OptimizationConfig(compact_json=True), tokenizer=tokenizer
            )
            rows.append({"line": number, "role": entry.get("role"), **asdict(result.measurement)})
    measured = [
        row for row in rows if row["baseline_tokens"] is not None and row["final_tokens"] is not None
    ]
    baseline = sum(row["baseline_bytes"] for row in rows)
    final = sum(row["final_bytes"] for row in rows)
    token_baseline = sum(row["baseline_tokens"] for row in measured)
    token_final = sum(row["final_tokens"] for row in measured)
    return {
        "scope": "context text only; excludes provider framing and billing",
        "requests": len(rows),
        "baseline_bytes": baseline,
        "final_bytes": final,
        "saved_bytes": baseline - final,
        "measured_requests": len(measured),
        "baseline_tokens": token_baseline if measured else None,
        "final_tokens": token_final if measured else None,
        "saved_tokens": token_baseline - token_final if measured else None,
        "rows": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path)
    parser.add_argument("--encoding", help="Explicit optional tiktoken encoding; may fetch vocab")
    args = parser.parse_args()
    tokenizer = None
    if args.encoding:
        # No default dependency or model-to-tokenizer assumption. This explicit
        # offline-benchmark option can fetch a vocabulary, never call an LLM.
        import tiktoken  # type: ignore[import-not-found]

        encoding = tiktoken.get_encoding(args.encoding)
        tokenizer = TokenCounter(
            f"tiktoken/{tiktoken.__version__}/{encoding.name}",
            lambda value: len(encoding.encode_ordinary(value)),
        )
    print(json.dumps(benchmark(args.corpus, tokenizer), indent=2))


if __name__ == "__main__":
    main()
