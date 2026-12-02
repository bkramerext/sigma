"""Compare full core test plans offline, including always-run workflow checks.

This experiment never replaces the required workflow or activates parallel CI.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import resource
import statistics
import time
from dataclasses import dataclass, replace
from pathlib import Path

from ci_parallel_probe import (
    ROOT,
    Job,
    Result,
    capacity,
    case_jobs,
    discover,
    normal_plan,
    run_batch,
    run_normal,
    verify_cases,
)
from ci_parallel_resources import ProcessTreeSampler

# Explicit provisional candidates for the isolated matrix comparison only.
# Each uses unittest.main with no module/class fixtures found in source.
# Discovery rejects shared fixtures; a failing or inequivalent arm is ineligible.
# Architecture profiles uses load_tests; keep its original command indivisible.
SPLIT_CANDIDATES = {
    "test_research_adaptive_schedule.py": "adaptive",
    "test_research_obligation_attention.py": "attention",
    "test_research_iteration_contracts.py": "iteration",
    "test_rq_combined_architecture.py": "combined",
    "test_rq_interval_production.py": "finite",
}


@dataclass(frozen=True)
class Mandatory:
    name: str
    shard: str
    body: str
    strict: bool


_STEP = re.compile(r"^      - name: (.+)$", re.MULTILINE)
_IF = re.compile(
    r"^        if: \$\{\{ always\(\) && matrix\.shard == '([1-8])' \}\}$", re.MULTILINE
)
_SHELL = re.compile(
    r"^        shell: bash scripts/ci_timed_step\.sh (default|strict) \S+ \{0\}$", re.MULTILINE
)
_RUN = re.compile(r"^        run: (.+)$", re.MULTILINE)


def mandatory_plan(workflow: str) -> list[Mandatory]:
    """Fail closed if a mandatory step changes to an unsupported YAML shape."""
    # Stop before the next job. Only the verify matrix has mandatory steps.
    body = workflow.split("  real-paper-pdf:", 1)[0]
    matches = list(_STEP.finditer(body))
    steps: list[Mandatory] = []
    for index, match in enumerate(matches):
        name = match.group(1)
        end = matches[index + 1].start() if index + 1 < len(matches) else len(body)
        block = body[match.end() : end]
        if not name.startswith("Mandatory "):
            if "always() && matrix.shard" in block:
                raise ValueError(f"unrecognized mandatory step: {name}")
            continue
        owner, shell, run = _IF.search(block), _SHELL.search(block), _RUN.search(block)
        if not owner or not shell or not run:
            raise ValueError(f"unsupported mandatory step: {name}")
        if run.group(1) == "|":
            lines = []
            for line in block[run.end() :].splitlines()[1:]:
                if line.startswith("          "):
                    lines.append(line[10:])
                elif line.strip():
                    break
            script = "\n".join(lines)
        else:
            script = run.group(1)
        if not script.startswith("uv run --locked --no-sync python "):
            raise ValueError(f"unsupported mandatory command: {name}")
        # No Actions interpolation or new environment/working directory policy
        # may be silently discarded by the standalone experiment.
        if "${{" in script or re.search(r"^        (env|working-directory):", block, re.MULTILINE):
            raise ValueError(f"unsupported mandatory environment: {name}")
        steps.append(Mandatory(name, owner.group(1), script, shell.group(1) == "strict"))
    if not steps or len({step.name for step in steps}) != len(steps):
        raise ValueError("missing or duplicate mandatory inventory")
    return steps


def candidate(step: Mandatory) -> str | None:
    prefix = "uv run --locked --no-sync python tests/"
    if step.body.startswith(prefix):
        return SPLIT_CANDIDATES.get(step.body.removeprefix(prefix))
    return None


def shell_job(index: int, step: Mandatory) -> Job:
    flags = ("--noprofile", "--norc", "-e", "-o", "pipefail") if step.strict else ("-e",)
    return Job(index, ("bash", *flags, "-c", step.body))


def case_manifest(results: list[Result], expected: list[str]) -> dict[str, object]:
    verify_cases(results, expected)
    totals = dict.fromkeys(
        ("ran", "skipped", "failures", "errors", "expected_failures", "unexpected_successes"), 0
    )
    durations: dict[str, float] = {}
    outcomes: dict[str, list[str]] = {key: [] for key in totals if key != "ran"}
    for result in results:
        line = next(
            row.removeprefix("SIGMA_PROBE_CASES ")
            for row in Path(result.log).read_text().splitlines()
            if row.startswith("SIGMA_PROBE_CASES ")
        )
        record = json.loads(line)
        for key in totals:
            totals[key] += record[key]
        measured = record["case_seconds"]
        if set(measured) != set(record["ids"]) or set(measured) & durations.keys():
            raise ValueError("missing or duplicated case timings")
        durations.update(measured)
        for key, entries in outcomes.items():
            actual = record["outcome_ids"][key]
            if len(actual) != record[key]:
                raise ValueError(f"case outcome count mismatch: {key}")
            entries.extend(actual)
    return {
        "ids": sorted(expected),
        **totals,
        "case_seconds": durations,
        "outcome_ids": {key: sorted(entries) for key, entries in outcomes.items()},
    }


def run_arm(
    shard: str,
    steps: list[Mandatory],
    workers: int,
    split: bool,
    output: Path,
    case_seconds: dict[str, float],
) -> dict[str, object]:
    """One common resource cap; mandatory steps run even after normal failures."""
    output.mkdir(mode=0o700)
    started = time.monotonic()
    cpu_start = resource.getrusage(resource.RUSAGE_CHILDREN)
    normal = normal_plan(shard)
    results, skipped = run_normal(normal, workers, output)
    mandatory = []
    index = len(normal)
    for step in steps:
        unit_start = time.monotonic()
        suite = candidate(step)
        manifest = None
        error = None
        rows: list[Result] = []
        jobs: list[Job] = []
        if suite:
            discovery = output / f"suite-{index:04d}"
            discovery.mkdir(mode=0o700)
            try:
                ids = discover(suite, discovery)
                jobs = [
                    replace(job, index=index + job.index)
                    for job in case_jobs(suite, ids, not split)
                ]
                # Historical measurements determine launch order, never membership.
                if split:
                    jobs.sort(key=lambda job: -case_seconds.get(job.case_id or "", 0.0))
                rows = run_batch(jobs, workers, output)
                rows.sort(key=lambda row: row.index)
                manifest = case_manifest(rows, ids)
            except (OSError, RuntimeError, ValueError, KeyError, StopIteration) as exc:
                error = str(exc)
            if split:
                for row in rows:
                    if row.case_id is not None:
                        case_seconds[row.case_id] = row.seconds
        else:
            jobs = [shell_job(index, step)]
            rows = run_batch(jobs, 1, output)
        index += max(1, len(jobs))
        mandatory.append(
            {
                "name": step.name,
                "body": step.body,
                "code": next((row.code for row in rows if row.code), 2 if error else 0),
                "error": error,
                "seconds": round(time.monotonic() - unit_start, 3),
                "manifest": manifest,
                "results": [row.__dict__ for row in rows],
            }
        )
    cpu_end = resource.getrusage(resource.RUSAGE_CHILDREN)
    return {
        "wall_seconds": round(time.monotonic() - started, 3),
        "reaped_child_cpu_seconds": round(
            cpu_end.ru_utime + cpu_end.ru_stime - cpu_start.ru_utime - cpu_start.ru_stime, 3
        ),
        "workers": workers,
        "split": split,
        "normal_plan": [list(job.command) for job in normal],
        "normal_results": [row.__dict__ for row in results],
        "skipped": skipped,
        "mandatory": mandatory,
    }


def signature(report: dict[str, object]) -> object:
    """Ignore durations and launch order; compare observable outcomes and coverage."""
    # Reports are JSON-compatible dictionaries by construction. Validate through
    # the JSON representation instead of relying on dynamic object attributes.
    row = json.loads(json.dumps(report))
    return (
        row["normal_plan"],
        [(r["index"], r["command"], r["code"]) for r in row["normal_results"]],
        row["skipped"],
        [
            (
                r["name"],
                r["body"],
                r["code"],
                None
                if r["manifest"] is None
                else {key: value for key, value in r["manifest"].items() if key != "case_seconds"},
            )
            for r in row["mandatory"]
        ],
    )


def successful(report: dict[str, object]) -> bool:
    row = json.loads(json.dumps(report))
    return (
        not row["skipped"]
        and all(r["code"] == 0 for r in row["normal_results"])
        and all(r["code"] == 0 for r in row["mandatory"])
    )


def benchmark_arms(cap: int) -> list[tuple[int, bool]]:
    """Serial baseline, powers of two, and the actual resource ceiling."""
    if cap < 1:
        raise ValueError("worker ceiling must be positive")
    levels = {cap}
    workers = 2
    while workers <= cap:
        levels.add(workers)
        workers *= 2
    return [(1, False), *((n, True) for n in sorted(levels))]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shard", required=True, choices=tuple(str(i) for i in range(1, 9)))
    parser.add_argument("--workers", type=int, help="optional upper bound; default: auto")
    parser.add_argument("--memory-per-worker-mib", type=int, default=1024)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--seed", type=int, default=1108)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--execute-isolated-offline", action="store_true")
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("repeats must be positive")
    steps = [
        step
        for step in mandatory_plan((ROOT / ".github/workflows/verify.yml").read_text())
        if step.shard == args.shard
    ]
    cap = capacity(args.workers, args.memory_per_worker_mib)
    arms = benchmark_arms(cap)
    print(f"SIGMA_PARALLEL_CAPACITY workers={cap} arms={arms}", flush=True)
    if not args.execute_isolated_offline:
        print(json.dumps({"arms": arms, "mandatory": [step.__dict__ for step in steps]}, indent=2))
        return 0
    if args.output is None:
        parser.error("execution requires a new output directory")
    output = args.output.resolve()
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    rng = random.Random(args.seed)
    scores: dict[str, list[float]] = {}
    failed: dict[str, list[int]] = {}
    case_seconds: dict[str, float] = {}
    reference = None
    # First serial arm calibrates case-level longest-first scheduling. Reverse
    # the arm order on alternating repetitions so each configuration changes
    # its position relative to baseline. Freeze weights after first calibration.
    parallel_arms = arms[1:]
    rng.shuffle(parallel_arms)
    forward = [arms[0], *parallel_arms]
    for repeat in range(args.repeats):
        order = forward if repeat % 2 == 0 else list(reversed(forward))
        for workers, split in order:
            label = f"{workers}-{'split' if split else 'serial'}"
            directory = output / f"repeat-{repeat:02d}-{label}"
            with ProcessTreeSampler() as memory:
                report = run_arm(args.shard, steps, workers, split, directory, dict(case_seconds))
            report.update(memory.report())
            (directory / "report.json").write_text(json.dumps(report, indent=2) + "\n")
            if not successful(report):
                print(f"Failed arm: {directory}", flush=True)
                failed.setdefault(label, []).append(repeat)
                continue
            value = signature(report)
            if reference is None and not split:
                reference = value
            if reference is None or reference != value:
                print(f"Serial/parallel equivalence failed: {directory}", flush=True)
                failed.setdefault(label, []).append(repeat)
                continue
            duration = float(json.loads(json.dumps(report))["wall_seconds"])
            scores.setdefault(label, []).append(duration)
            print(f"SIGMA_PARALLEL_PILOT arm={label} seconds={duration:.3f}", flush=True)
            if repeat == 0 and not split:
                for unit in json.loads(json.dumps(report))["mandatory"]:
                    if unit["manifest"] is not None:
                        case_seconds.update(unit["manifest"]["case_seconds"])
    summary = {}
    for workers, split in arms:
        name = f"{workers}-{'split' if split else 'serial'}"
        values = scores.get(name, [])
        failures = failed.get(name, [])
        summary[name] = {
            "samples": values,
            "median": statistics.median(values) if values else None,
            "failed_repeats": failures,
            "eligible": not failures and len(values) == args.repeats,
        }
    (output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
