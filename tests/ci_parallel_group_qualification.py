"""Qualify RED's explicit test groups independently of benchmark timings."""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from pathlib import Path

from ci_parallel_probe import Job, Result, capacity, run_batch
from ci_serial_cases import verify_session_partition

SUITES = {
    "1": ("make_sample.py", "crucible_scheduler_evidence.py"),
    "6": ("research_sessions_part3c.py", "test_rq_architecture_profiles.py"),
    "7": ("research_sessions_part3b.py",),
}
GROUPS = {
    "make_sample.py": ("export", "reliability"),
    "crucible_scheduler_evidence.py": ("legacy", "54-call"),
    "research_sessions_part3b.py": ("heavy", "remaining"),
    "research_sessions_part3c.py": ("heavy", "remaining"),
}


def marker(row: Result, prefix: str):
    if row.code:
        raise ValueError(f"test failed: {row.command}; log {row.log}")
    lines = [
        line.removeprefix(prefix)
        for line in Path(row.log).read_text().splitlines()
        if line.startswith(prefix)
    ]
    if len(lines) != 1:
        raise ValueError(f"missing or duplicate {prefix} in {row.log}")
    return json.loads(lines[0])


def verify_architecture(discovery: dict, baseline: dict, split: list[dict]) -> None:
    expected = [case for group in discovery.values() for case in group]
    if (
        not expected
        or len(set(expected)) != len(expected)
        or baseline["group"] != "all"
        or baseline["ids"] != expected
        or baseline["ran"] != len(expected)
        or [r["group"] for r in split] != list(discovery)
    ):
        raise ValueError("architecture native coverage differs from discovery")
    outcomes = baseline["outcome_ids"]
    for row in split:
        ids = discovery[row["group"]]
        if row["ids"] != ids or row["ran"] != len(ids):
            raise ValueError("architecture group coverage mismatch")
        if row["outcome_ids"].keys() != outcomes.keys():
            raise ValueError("architecture outcome categories differ")
        for entries in row["outcome_ids"].values():
            if len(entries) != len(set(entries)) or not set(entries) <= set(ids):
                raise ValueError("invalid architecture outcome IDs")
    for key, expected_outcomes in outcomes.items():
        actual = Counter(case for row in split for case in row["outcome_ids"][key])
        if actual != Counter(expected_outcomes):
            raise ValueError(f"architecture outcomes differ: {key}")


def qualify(script: str, workers: int, output: Path) -> dict:
    output.mkdir()
    prefix = ("uv", "run", "--locked", "--no-sync", "python", f"tests/{script}")
    discovery = run_batch([Job(0, (*prefix, "--ci-groups"))], 1, output)[0]
    groups = marker(discovery, "SIGMA_SERIAL_GROUPS ")
    architecture = script == "test_rq_architecture_profiles.py"
    if architecture:
        if not isinstance(groups, dict) or len(groups) != 12:
            raise ValueError("architecture group inventory changed")
    elif groups != list(GROUPS[script]):
        raise ValueError("script group inventory changed")
    start = time.monotonic()
    baseline = run_batch([Job(1, (*prefix, "--ci-group", "all"))], 1, output)[0]
    serial_seconds = time.monotonic() - start
    start = time.monotonic()
    rows = run_batch(
        [Job(i, (*prefix, "--ci-group", group)) for i, group in enumerate(groups, 2)],
        workers,
        output,
    )
    parallel_seconds = time.monotonic() - start
    if baseline.code or any(row.code for row in rows):
        raise ValueError(f"native or grouped test failed: {script}")
    if architecture:
        verify_architecture(
            groups,
            marker(baseline, "SIGMA_SERIAL_CASES "),
            [marker(row, "SIGMA_SERIAL_CASES ") for row in rows],
        )
    elif script.startswith("research_sessions_"):
        verify_session_partition(
            marker(baseline, "SIGMA_SERIAL_CASES "),
            *(marker(row, "SIGMA_SERIAL_CASES ") for row in rows),
        )
    # Other scripts are explicit source-reviewed groups; successful exit
    # status alone is not a case-level manifest.
    coverage = (
        "manifest"
        if architecture or script.startswith("research_sessions_")
        else "source-reviewed-groups"
    )
    return {
        "script": script,
        "groups": groups,
        "coverage": coverage,
        "workers": workers,
        "serial_seconds": round(serial_seconds, 3),
        "parallel_seconds": round(parallel_seconds, 3),
        "baseline": baseline.__dict__,
        "split": [row.__dict__ for row in rows],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shard", choices=tuple(SUITES), required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    results = []
    for script in SUITES[args.shard]:
        try:
            results.append(qualify(script, capacity(None, 1024), args.output / script))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            results.append({"script": script, "error": str(exc)})
    (args.output / "qualification.json").write_text(json.dumps(results, indent=2) + "\n")
    print(json.dumps(results, indent=2))
    return int(any("error" in result for result in results))


if __name__ == "__main__":
    raise SystemExit(main())
