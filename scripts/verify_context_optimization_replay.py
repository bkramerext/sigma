"""Validate provider-free benchmark coverage; never infer research quality."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


def verify(report: dict[str, Any]) -> None:
    arms = report["configurations"]
    if set(arms) != {"000-baseline", "100-json", "010-toon", "110-json-toon"}:
        raise ValueError("Incomplete four-arm replay")
    total = report["comparative_token_coverage"]["total_requests"]
    if type(total) is not int or total <= 0:
        raise ValueError("Empty historical corpus")
    if report["selection_metric"] != "tokens" or not report["tokenizer"]:
        raise ValueError("Token counting not exercised")
    if report["comparative_token_coverage"]["matched_requests"] != total:
        raise ValueError("Unmatched historical token coverage")
    identities = None
    for label, arm in arms.items():
        if arm["requests"] != total or arm["matched_measured_requests"] != total:
            raise ValueError(f"Incomplete replay arm: {label}")
        if arm["toon_unavailable_requests"]:
            raise ValueError(f"Official codec unavailable: {label}")
        if arm["toon_measurement_incomplete_requests"]:
            raise ValueError(f"Incomplete candidate measurement: {label}")
        rows = arm["rows"]
        keys = [(row["line"], row["context_sha256"]) for row in rows]
        if len(keys) != total or len(set(keys)) != total:
            raise ValueError("Duplicate or missing historical requests")
        if identities is not None and keys != identities:
            raise ValueError("Replay request identity mismatch")
        identities = keys
        for row in rows:
            if (
                row["json_stage_saved_bytes"] + row["toon_stage_saved_bytes"]
                != row["baseline_bytes"] - row["final_bytes"]
                or row["json_stage_saved_tokens"] + row["toon_stage_saved_tokens"]
                != row["baseline_tokens"] - row["final_tokens"]
            ):
                raise ValueError(f"Stage accounting mismatch: {label}")
        if (
            arm["matched_json_stage_saved_tokens"] + arm["matched_toon_stage_saved_tokens"]
            != arm["matched_saved_tokens"]
        ):
            raise ValueError(f"Aggregate accounting mismatch: {label}")
    if arms["000-baseline"]["matched_saved_tokens"] != 0:
        raise ValueError("Baseline changed")
    # A measured zero-benefit candidate is a valid outcome. Qualification
    # requires actual savings, but the replay itself must report that outcome.
    for label, arm in arms.items():
        print(
            f"{label}: {arm['matched_saved_tokens']} estimated context tokens saved, "
            f"{arm['toon_applied_requests']}/{total} TOON applications"
        )


if __name__ == "__main__":
    verify(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
