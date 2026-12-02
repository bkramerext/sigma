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

from ci_parallel_group_qualification import GROUPS, marker, verify_architecture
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
from ci_serial_cases import verify_session_partition

# Explicit provisional candidates for the isolated matrix comparison only.
# Each uses unittest.main with no module/class fixtures found in source.
# Discovery rejects shared fixtures; a failing or inequivalent arm is ineligible.
# Architecture profiles preserves its native load_tests module boundaries.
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


GROUPED_ARCHITECTURE = "test_rq_architecture_profiles.py"
GROUPED_SESSIONS = frozenset(GROUPS)


def grouped_run(
    command: tuple[str, ...],
    script: str,
    workers: int,
    split: bool,
    output: Path,
    baseline: dict,
) -> tuple[list[Result], dict]:
    """Run one logical unit, with native manifest and original fault caps."""
    output.mkdir(mode=0o700)
    if script == GROUPED_ARCHITECTURE:
        discovery = run_batch([Job(0, (*command, "--ci-groups"))], 1, output)[0]
        inventory = marker(discovery, "SIGMA_SERIAL_GROUPS ")
        if not isinstance(inventory, dict) or len(inventory) != 12:
            raise ValueError("architecture module inventory changed")
        names = list(inventory)
    else:
        inventory = list(GROUPS[script])
        names = inventory
    if split:
        if script not in baseline:
            raise ValueError("missing successful native grouped baseline")
        reference = baseline[script]
        if inventory != reference["inventory"]:
            raise ValueError("group inventory changed since native baseline")
        rows = run_batch(
            [Job(i, (*command, "--ci-group", name)) for i, name in enumerate(names, 1)],
            workers,
            output,
        )
        manifests = [marker(row, "SIGMA_SERIAL_CASES ") for row in rows]
        native = reference["native"]
        if script == GROUPED_ARCHITECTURE:
            if not isinstance(inventory, dict):
                raise ValueError("invalid architecture inventory")
            verify_architecture(inventory, native, manifests)
        else:
            verify_session_partition(native, *manifests)
        return rows, reference
    rows = run_batch([Job(1, (*command, "--ci-group", "all"))], 1, output)
    native = marker(rows[0], "SIGMA_SERIAL_CASES ")
    if script == GROUPED_ARCHITECTURE:
        if not isinstance(inventory, dict):
            raise ValueError("invalid architecture inventory")
        expected = [case for cases in inventory.values() for case in cases]
        if native["group"] != "all" or native["ids"] != expected or native["ran"] != len(expected):
            raise ValueError("native architecture coverage mismatch")
    elif native["group"] != "all" or not native["ids"]:
        raise ValueError("missing native session manifest")
    reference = {"inventory": inventory, "native": native}
    return rows, reference


def grouped_normal(
    normal: list[Job],
    workers: int,
    split: bool,
    output: Path,
    baseline: dict,
) -> tuple[list[Result], list[int], dict]:
    """Preserve each original normal command as a single logical result."""
    from sigma.tooling import _safe_independent_test_step

    results: list[Result] = []
    skipped: list[int] = []
    manifests: dict = {}
    start = 0
    for index, job in enumerate(normal):
        script = Path(job.command[-1]).name
        if (
            job.command != ("uv", "run", "--locked", "--no-sync", "python", f"tests/{script}")
            or script not in GROUPED_SESSIONS
        ):
            continue
        if start < index:
            if any(row.code for row in results):
                # A failed earlier unit must retain native fail-skip semantics.
                for prior in normal[start:index]:
                    if _safe_independent_test_step(list(prior.command)):
                        results.extend(run_batch([prior], 1, output))
                    else:
                        skipped.append(prior.index)
            else:
                rows, omitted = run_normal(normal[start:index], workers, output)
                results.extend(rows)
                skipped.extend(omitted)
        if any(row.code for row in results) and not _safe_independent_test_step(list(job.command)):
            skipped.append(job.index)
        else:
            directory = output / f"group-normal-{job.index:04d}"
            started = time.monotonic()
            try:
                rows, manifest = grouped_run(
                    job.command, script, workers, split, directory, baseline
                )
                manifests[script] = manifest
                code = 0
            except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
                directory.mkdir(exist_ok=True)
                (directory / "failure.log").write_text(str(exc) + "\n")
                code = 1
                rows = []
            report = directory / "group-report.json"
            report.write_text(json.dumps([row.__dict__ for row in rows], indent=2) + "\n")
            results.append(
                Result(
                    job.index,
                    job.command,
                    code,
                    round(time.monotonic() - started, 3),
                    str(report),
                    None,
                )
            )
        start = index + 1
    if start < len(normal):
        if any(row.code for row in results):
            for job in normal[start:]:
                if _safe_independent_test_step(list(job.command)):
                    results.extend(run_batch([job], 1, output))
                else:
                    skipped.append(job.index)
        else:
            rows, omitted = run_normal(normal[start:], workers, output)
            results.extend(rows)
            skipped.extend(omitted)
    return results, skipped, manifests


def run_arm(
    shard: str,
    steps: list[Mandatory],
    workers: int,
    split: bool,
    output: Path,
    case_seconds: dict[str, float],
    grouped_baseline: dict | None = None,
) -> dict[str, object]:
    """One common resource cap; mandatory steps run even after normal failures."""
    output.mkdir(mode=0o700)
    started = time.monotonic()
    cpu_start = resource.getrusage(resource.RUSAGE_CHILDREN)
    normal = normal_plan(shard)
    if grouped_baseline is not None:
        results, skipped, group_manifests = grouped_normal(
            normal, workers, split, output, grouped_baseline
        )
    else:
        results, skipped = run_normal(normal, workers, output)
        group_manifests = {}
    mandatory = []
    index = len(normal)
    for step in steps:
        unit_start = time.monotonic()
        suite = candidate(step)
        manifest = None
        error = None
        rows: list[Result] = []
        jobs: list[Job] = []
        if (
            grouped_baseline is not None
            and step.body == "uv run --locked --no-sync python tests/" + GROUPED_ARCHITECTURE
        ):
            try:
                rows, manifest = grouped_run(
                    tuple(step.body.split()),
                    GROUPED_ARCHITECTURE,
                    workers,
                    split,
                    output / f"group-mandatory-{index:04d}",
                    grouped_baseline,
                )
                group_manifests[GROUPED_ARCHITECTURE] = manifest
            except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
                error = str(exc)
        elif suite:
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
        "group_manifests": group_manifests,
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
        row.get("group_manifests", {}),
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
        for step in mandatory_plan((ROOT / "tests/ci_core_serial_workflow.yml").read_text())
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
    grouped_baseline: dict = {}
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
                if args.shard in ("6", "7"):
                    report = run_arm(
                        args.shard,
                        steps,
                        workers,
                        split,
                        directory,
                        dict(case_seconds),
                        grouped_baseline,
                    )
                else:
                    report = run_arm(
                        args.shard, steps, workers, split, directory, dict(case_seconds)
                    )
            report.update(memory.report())
            (directory / "report.json").write_text(json.dumps(report, indent=2) + "\n")
            if not successful(report):
                print(f"Failed arm: {directory}", flush=True)
                failed.setdefault(label, []).append(repeat)
                continue
            value = signature(report)
            if reference is None and not split:
                reference = value
                manifests = report.get("group_manifests", {})
                if not isinstance(manifests, dict):
                    raise ValueError("invalid grouped baseline report")
                grouped_baseline.update(manifests)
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
                        case_seconds.update(unit["manifest"].get("case_seconds", {}))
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
