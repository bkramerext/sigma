"""Replay the production v3 compressor offline; output numeric data only."""

from __future__ import annotations

import argparse
import json
import resource
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sigma.context_optimization import headroom_codec, pipeline, structural
from sigma.context_optimization.tokenization import counter_for_model


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("paths", type=Path, nargs="+")
    parser.add_argument("--workers", type=int, default=1, choices=(1, 4, 8, 16, 32))
    parser.add_argument("--require-headroom", action="store_true")
    args = parser.parse_args()

    def guard(event, _args):
        if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
            raise RuntimeError("Replay network prohibited")

    sys.addaudithook(guard)
    counter = counter_for_model("gpt-6-luna")
    if counter is None:
        raise RuntimeError("Pinned local token proxy unavailable")
    control_input = None
    if args.require_headroom:
        import tiktoken

        upstream = tiktoken.get_encoding("o200k_base")
        for sample in (
            "",
            "English contractions: don't, we're, I'LL",
            "λ 日本語 العربية हिन्दी 👩‍🔬",
            "1234567890 -1.25e-100",
            "  \t\r\n\n whitespace / path",
            '{"key": [true, null, 1], "marker": "<|endoftext|>"}',
        ):
            if counter.count(sample) != len(upstream.encode_ordinary(sample)):
                raise RuntimeError("Pinned local proxy differs from upstream encoding")
        codec = headroom_codec.load_codec()
        probe = structural.compact(
            [
                {
                    "status": "complete",
                    "description": "A repeated descriptive string.",
                    "sequence": i,
                }
                for i in range(100)
            ]
        )
        original = structural.compact({"rows": json.loads(probe)})
        candidate = headroom_codec.encode(original, counter.count, codec=codec)
        if candidate == original:
            raise RuntimeError("Headroom positive-control compression failed")
        pipeline.verify(original, pipeline.HEADER + candidate)
        control_input = original
        print("Headroom direct codec positive control passed", file=sys.stderr)

    def evaluate(line: str) -> dict:
        row = json.loads(line)
        text = row["body"]["input"]
        if isinstance(text, list) and len(text) == 1:
            text = text[0]["content"]
        if not isinstance(text, str):
            raise TypeError("Unexpected historical request shape")
        start = time.perf_counter()
        result = pipeline.prepare(text, counter.count, measure=True)
        pipeline.verify(text, result.text)
        data = result.metadata
        if data["baseline_tokens"] is None or data["final_tokens"] is None:
            raise ValueError("Missing replay token measurement")
        if (
            data["baseline_tokens"] != counter.count(text)
            or data["final_tokens"] != counter.count(result.text)
            or data["baseline_bytes"] != len(text.encode("utf-8"))
            or data["final_bytes"] != len(result.text.encode("utf-8"))
        ):
            raise ValueError("Baseline/final accounting mismatch")
        if data["final_tokens"] > data["baseline_tokens"]:
            raise ValueError("Negative token savings")
        previous_bytes = data["baseline_bytes"]
        previous_tokens = data["baseline_tokens"]
        wires = pipeline.stage_wires(text, result.text)
        if len(wires) != len(data["stages"]):
            raise ValueError("Stage coverage mismatch")
        for (name, wire), stage in zip(wires, data["stages"], strict=True):
            if (
                stage["name"] != name
                or stage["before_tokens"] != previous_tokens
                or stage["after_tokens"] != counter.count(wire)
                or stage["before_bytes"] != previous_bytes
                or stage["after_bytes"] != len(wire.encode("utf-8"))
            ):
                raise ValueError("Stage accounting mismatch")
            previous_tokens = stage["after_tokens"]
            previous_bytes = stage["after_bytes"]
        if previous_tokens != data["final_tokens"] or previous_bytes != data["final_bytes"]:
            raise ValueError("Final accounting mismatch")
        return {
            **data,
            "elapsed_seconds": time.perf_counter() - start,
        }

    # The fixed synthetic table already passed the real direct codec control.
    # Exercise the unchanged production pipeline on it as well, including all
    # framing, verification and marginal byte/token guards. This is a codec
    # qualification, not part of the historical corpus or its measured totals.
    positive_control = (
        evaluate(json.dumps({"body": {"input": control_input}}))
        if control_input is not None
        else None
    )
    if positive_control is not None:
        headroom_stages = [
            stage for stage in positive_control["stages"] if stage["name"] == "headroom"
        ]
        if (
            positive_control["stage_statuses"]["headroom"] != "applied"
            or len(headroom_stages) != 1
            or headroom_stages[0]["before_tokens"] <= headroom_stages[0]["after_tokens"]
        ):
            print(json.dumps({"headroom_positive_control": positive_control}), file=sys.stderr)
            raise ValueError("Real pipeline did not realize positive Headroom control savings")
        print("Headroom production pipeline positive control passed", file=sys.stderr)

    totals = Counter()
    statuses = Counter()
    latency = []
    projects = {}
    start = time.perf_counter()
    cpu = time.process_time()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for path in args.paths:
            stats = Counter()
            with path.open(encoding="utf-8") as source:
                # Bound queued input and live intermediate allocations.
                while True:
                    batch = []
                    for _ in range(args.workers):
                        line = source.readline()
                        if not line:
                            break
                        if line.strip():
                            batch.append(line)
                    if not batch:
                        if not line:
                            break
                        continue
                    for row in pool.map(evaluate, batch):
                        stats["requests"] += 1
                        stats["baseline_tokens"] += row["baseline_tokens"]
                        stats["final_tokens"] += row["final_tokens"]
                        stats["baseline_bytes"] += row["baseline_bytes"]
                        stats["final_bytes"] += row["final_bytes"]
                        latency.append(row["elapsed_seconds"])
                        for name, status in row["stage_statuses"].items():
                            statuses[f"{name}:{status}"] += 1
                        for stage in row["stages"]:
                            name = stage["name"]
                            stats[f"{name}_applied"] += 1
                            stats[f"{name}_saved_tokens"] += (
                                stage["before_tokens"] - stage["after_tokens"]
                            )
            totals.update(stats)
            projects[path.stem] = dict(stats)
    if not totals["requests"]:
        raise ValueError("No replay rows")
    # Marginal savings on an arbitrary historical corpus may legitimately be
    # zero after structural compression. Keep that result visible, not a gate.
    for name in ("structural", "headroom", "json"):
        totals.setdefault(f"{name}_applied", 0)
        totals.setdefault(f"{name}_saved_tokens", 0)
    saved = totals["baseline_tokens"] - totals["final_tokens"]
    if sum(totals[f"{name}_saved_tokens"] for name in ("structural", "headroom", "json")) != saved:
        raise ValueError("Aggregate stage accounting mismatch")
    latency.sort()
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print(
        json.dumps(
            {
                "tokenizer": counter.identity,
                "headroom_positive_control": positive_control,
                "workers": args.workers,
                "totals": dict(totals),
                "saved_tokens": saved,
                "saved_percent": 100 * saved / totals["baseline_tokens"],
                "stage_statuses": dict(statuses),
                "projects": projects,
                "elapsed_seconds": time.perf_counter() - start,
                "cpu_seconds": time.process_time() - cpu,
                "p95_request_seconds": latency[int(0.95 * (len(latency) - 1))],
                "peak_rss_mib": rss / (1024**2 if sys.platform == "darwin" else 1024),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
