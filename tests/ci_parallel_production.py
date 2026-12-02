"""Required CI entrypoint using the qualified offline process scheduler."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import signal
import time
from pathlib import Path

from ci_parallel_benchmark import GROUPED_ARCHITECTURE, case_manifest, grouped_normal
from ci_parallel_group_qualification import marker, verify_architecture
from ci_parallel_probe import (
    ROOT,
    Job,
    Result,
    _interrupt,
    capacity,
    case_jobs,
    discover,
    normal_plan,
    run_batch,
)

# Round 7 exact native manifests had no non-success outcomes in any selected suite.
OUTCOMES = ("skipped", "failures", "errors", "expected_failures", "unexpected_successes")
# Measured first serial arm weights for the dominant adaptive cases. These are
# scheduling hints only; newly discovered cases still run exactly once.
ADAPTIVE_WEIGHTS = {
    "test_fresh_eight_and_imported_historical_extension_fresh": 44.934548,
    "test_fresh_eight_and_imported_historical_extension_productive": 41.165739,
    "test_fresh_eight_and_imported_historical_extension_scientific_exhaustion": 34.349274,
    "test_fresh_eight_and_imported_historical_extension_all_exhausted": 16.371815,
    "test_extended_budget_stop_recovers_saved_opportunity": 8.783901,
    "test_longitudinal_blocker_does_not_become_feasible_when_retrieval_is_silent": 7.893302,
}
SUITES = ("adaptive", "attention", "iteration", "architecture", "combined", "finite")


def report_results(rows: list[Result]) -> None:
    for row in rows:
        print(f"\n> {shlex.join(row.command)} ({row.seconds:.3f}s, exit {row.code})", flush=True)
        print(Path(row.log).read_text(errors="replace"), flush=True)


def run_suite(suite: str, workers: int, output: Path) -> tuple[list[Result], dict]:
    if suite == "architecture":
        prefix = ("uv", "run", "--locked", "--no-sync", "python", f"tests/{GROUPED_ARCHITECTURE}")
        discovery = run_batch([Job(0, (*prefix, "--ci-groups"))], 1, output)[0]
        inventory = marker(discovery, "SIGMA_SERIAL_GROUPS ")
        if not isinstance(inventory, dict) or len(inventory) != 12:
            raise ValueError("architecture module inventory changed")
        ids = [case for group in inventory.values() for case in group]
        native = {
            "group": "all",
            "ids": ids,
            "ran": len(ids),
            "outcome_ids": {key: [] for key in OUTCOMES},
        }
        rows = run_batch(
            [Job(i, (*prefix, "--ci-group", name)) for i, name in enumerate(inventory, 1)],
            workers,
            output,
        )
        report_results(rows)
        verify_architecture(inventory, native, [marker(row, "SIGMA_SERIAL_CASES ") for row in rows])
        return rows, native
    ids = discover(suite, output)
    jobs = case_jobs(suite, ids, False)
    if suite == "adaptive":
        jobs.sort(key=lambda job: -ADAPTIVE_WEIGHTS.get((job.case_id or "").rsplit(".", 1)[-1], 0))
    rows = run_batch(jobs, workers, output)
    report_results(rows)
    manifest = case_manifest(rows, ids)
    if any(manifest[key] for key in OUTCOMES):
        raise ValueError("selected suite produced a new non-success outcome; review inventory")
    return rows, manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("normal", "suite"))
    parser.add_argument("unit")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if os.getuid() == 0 or os.environ.get("SIGMA_CLOUD_AUTH_ENABLED") != "false":
        raise RuntimeError("CI requires an unprivileged offline worker")
    if any(shutil.which(tool) is None for tool in ("uv", "npm")):
        raise RuntimeError("missing required tooling")
    workers = capacity(None, 1024)
    output = args.output.resolve()
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    print(f"SIGMA_CI_PARALLEL_WORKERS {workers}", flush=True)
    started = time.monotonic()
    rows: list[Result] = []
    skipped: list[int] = []
    manifest: dict = {}
    if args.mode == "normal":
        if args.unit not in tuple(str(i) for i in range(1, 9)):
            parser.error("invalid shard")
        jobs = normal_plan(args.unit)
        baseline = json.loads((ROOT / "tests/ci_parallel_session_baseline.json").read_text())
        rows, skipped, manifest = grouped_normal(jobs, workers, True, output, baseline)
        report_results(rows)
    else:
        if args.unit not in SUITES:
            parser.error("invalid suite")
        rows, manifest = run_suite(args.unit, workers, output)
    elapsed = round(time.monotonic() - started, 3)
    failures = sum(row.code != 0 for row in rows)
    report = {
        "shard": args.unit,
        "workers": workers,
        "duration_seconds": elapsed,
        "failures": failures,
        "skipped": skipped,
        "steps": [
            {
                "command": shlex.join(row.command),
                "duration_seconds": row.seconds,
                "exit_code": row.code,
            }
            for row in rows
        ],
        "manifest": manifest,
    }
    (output / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    if args.mode == "normal":
        (output.parent / "sigma-test-timing.json").write_text(json.dumps(report, indent=2) + "\n")
    return int(bool(failures or skipped))


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, _interrupt)
    raise SystemExit(main())
