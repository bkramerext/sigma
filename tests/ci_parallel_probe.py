"""Opt-in, offline CI process experiment; never used by the required workflows."""

from __future__ import annotations

import argparse
import importlib
import json
import os
import signal
import subprocess
import sys
import time
import unittest
from contextlib import redirect_stdout, suppress
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SUITES = {
    "adaptive": "test_research_adaptive_schedule",
    "attention": "test_research_obligation_attention",
    "iteration": "test_research_iteration_contracts",
    "architecture": "test_rq_architecture_profiles",
    "combined": "test_rq_combined_architecture",
    "finite": "test_rq_interval_production",
}
# Explicit provisional offline candidates; unknown checks remain serial barriers.
# Part 1's first block uses private project/state/auth roots and mocked providers.
# Concurrent safety must still be established by successful repeated pilot arms.
INDEPENDENT = frozenset(
    {
        "tests/example_math.py",
        "tests/increment13_integrity.py",
        "tests/increment14_protocol.py",
        "tests/increment14_audit.py",
        "tests/t114_cumulative_dry_run.py",
        "tests/closure_basis.py",
        "tests/sovereign_cost_model.py",
        "tests/mindrouter_empirical_envelope.py",
        "tests/test_paper_preview_markdown.py",
        "tests/test_paper_math_typesetting.py",
        "tests/research_feedback.py",
        "tests/cloud_acceptance.py",
        "tests/lifecycle.py",
        "tests/project_bundle.py",
        "tests/make_sample.py",
        "tests/research_ethos.py",
        "tests/model_connection.py",
        "tests/agentic.py",
        "tests/crucible_scheduler_evidence.py",
        "tests/research_batch.py",
    }
)


def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def capacity(requested: int | None, memory_mib: int) -> int:
    """Conservative logical CPU/visible cgroup limits; explicit lower caps win."""
    if (requested is not None and requested < 1) or memory_mib < 1:
        raise ValueError("worker and memory limits must be positive")
    process_count = getattr(os, "process_cpu_count", os.cpu_count)
    cpu = process_count() or 1
    affinity = getattr(os, "sched_getaffinity", None)
    if affinity is not None:
        with suppress(OSError):
            cpu = min(cpu, len(affinity(0)))
    # Inspect the process's v2 cgroup and its visible ancestors, not host nproc.
    root = Path("/sys/fs/cgroup")
    relative = next(
        (row[3:] for row in _read(Path("/proc/self/cgroup")).splitlines() if row.startswith("0::")),
        "/",
    )
    group = root / relative.lstrip("/")
    groups = [root, *(p for p in (group, *group.parents) if root in p.parents)]
    available: list[int] = []
    for directory in groups:
        quota = _read(directory / "cpu.max").split()
        if len(quota) == 2 and quota[0].isdigit() and quota[1].isdigit() and int(quota[1]):
            cpu = min(cpu, max(1, int(quota[0]) // int(quota[1])))
        limit = _read(directory / "memory.max")
        usage = _read(directory / "memory.current")
        if limit.isdigit() and usage.isdigit():
            available.append(max(0, int(limit) - int(usage)))
    # v1 fallback for older Linux runners with conventional controller mounts.
    quota = _read(root / "cpu/cpu.cfs_quota_us")
    period = _read(root / "cpu/cpu.cfs_period_us")
    if quota.isdigit() and period.isdigit() and int(period):
        cpu = min(cpu, max(1, int(quota) // int(period)))
    limit = _read(root / "memory/memory.limit_in_bytes")
    usage = _read(root / "memory/memory.usage_in_bytes")
    if limit.isdigit() and usage.isdigit():
        available.append(max(0, int(limit) - int(usage)))
    for row in _read(Path("/proc/meminfo")).splitlines():
        if row.startswith("MemAvailable:"):
            available.append(int(row.split()[1]) * 1024)
    if available:
        # Reserve 512 MiB for the supervisor and shared runtime/cache overhead.
        memory_workers = (min(available) - 512 * 1024**2) // (memory_mib * 1024**2)
        cpu = min(cpu, max(1, memory_workers))
    else:
        # Unknown memory capacity must not authorize aggressive parallelism.
        cpu = min(cpu, 2)
    return max(1, cpu if requested is None else min(cpu, requested))


@dataclass(frozen=True)
class Job:
    index: int
    command: tuple[str, ...]
    case_id: str | None = None


@dataclass(frozen=True)
class Result:
    index: int
    command: tuple[str, ...]
    code: int
    seconds: float
    log: str
    case_id: str | None


@dataclass
class Running:
    job: Job
    process: subprocess.Popen[bytes]
    started: float
    log: Path


def isolated_env(directory: Path) -> dict[str, str]:
    # No inherited provider credentials, SSH agent, user config or auth state.
    keys = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "CI", "GITHUB_SHA", "SYSTEMROOT")
    env = {key: os.environ[key] for key in keys if key in os.environ}
    for variable, name in (
        ("HOME", "home"),
        ("TMPDIR", "tmp"),
        ("SIGMA_STATE_DIR", "state"),
        ("SIGMA_PROJECTS_ROOT", "projects"),
        ("SIGMA_AUTH_HOME", "auth"),
    ):
        path = directory / name
        path.mkdir(mode=0o700, parents=True)
        env[variable] = str(path)
    # UV build isolation needs its prewarmed dependency cache. Do not derive
    # this from the original HOME or inherit unrelated UV configuration.
    cache = os.environ.get("UV_CACHE_DIR")
    if cache:
        cache_path = Path(cache)
        if not cache_path.is_absolute() or not cache_path.is_dir():
            raise ValueError("UV_CACHE_DIR must identify a prewarmed absolute directory")
        env["UV_CACHE_DIR"] = str(cache_path)
    env.update(SIGMA_CLOUD_AUTH_ENABLED="false", UV_OFFLINE="1", PIP_NO_INDEX="1")
    return env


def _signal_group(process: subprocess.Popen[bytes], sig: int) -> None:
    with suppress(ProcessLookupError):
        os.killpg(process.pid, sig)


def _stop(active: list[Running]) -> None:
    for row in active:
        _signal_group(row.process, signal.SIGTERM)
    until = time.monotonic() + 2
    while any(row.process.poll() is None for row in active) and time.monotonic() < until:
        time.sleep(0.02)
    for row in active:
        _signal_group(row.process, signal.SIGKILL)
        row.process.wait()


def run_batch(jobs: list[Job], workers: int, output: Path, cwd: Path = ROOT) -> list[Result]:
    """Bounded process groups, private state, ordered results and durable logs."""
    if os.name != "posix" or workers < 1:
        raise ValueError("the probe requires POSIX process groups and a positive worker count")
    active: list[Running] = []
    completed: dict[int, Result] = {}
    pending = iter(jobs)
    exhausted = False
    if len({job.index for job in jobs}) != len(jobs):
        raise ValueError("duplicate job index")
    try:
        while active or not exhausted:
            while not exhausted and len(active) < workers:
                job = next(pending, None)
                if job is None:
                    exhausted = True
                    break
                directory = output / f"check-{job.index:04d}"
                directory.mkdir(mode=0o700)
                log = directory / "output.log"
                started = time.monotonic()
                env = isolated_env(directory)
                with log.open("wb") as stream:
                    try:
                        process = subprocess.Popen(
                            job.command,
                            cwd=cwd,
                            env=env,
                            stdout=stream,
                            stderr=subprocess.STDOUT,
                            start_new_session=True,
                        )
                    except OSError as exc:
                        stream.write(f"Could not start: {exc}\n".encode())
                        completed[job.index] = Result(
                            job.index, job.command, 2, 0.0, str(log), job.case_id
                        )
                    else:
                        active.append(Running(job, process, started, log))
            for row in list(active):
                code = row.process.poll()
                if code is None:
                    continue
                # A finished leader must not leave child servers or browser processes behind.
                try:
                    os.killpg(row.process.pid, 0)
                except ProcessLookupError:
                    pass
                else:
                    _signal_group(row.process, signal.SIGKILL)
                    with row.log.open("ab") as stream:
                        stream.write(b"Leaked subprocess group after command exit\n")
                    code = code or 1
                job = row.job
                completed[job.index] = Result(
                    job.index,
                    job.command,
                    code if code >= 0 else 1,
                    round(time.monotonic() - row.started, 3),
                    str(row.log),
                    job.case_id,
                )
                active.remove(row)
            if active:
                time.sleep(0.02)
    finally:
        _stop(active)
    return [completed[job.index] for job in jobs]


def normal_plan(shard: str) -> list[Job]:
    """Use the same captured plan as tooling's exhaustive/disjoint regression."""
    from sigma.tooling import run_tooling

    with (
        patch.dict(os.environ, {"SIGMA_CI_TEST_SHARD": shard, "SIGMA_CI_SEPARATE_RUFF": "1"}),
        patch("sigma.tooling.shutil.which", return_value="tool"),
        patch(
            "sigma.tooling.subprocess.run", return_value=subprocess.CompletedProcess([], 0)
        ) as run,
        redirect_stdout(StringIO()),
    ):
        os.environ.pop("SIGMA_CI_TIMINGS_FILE", None)
        if run_tooling("test") != 0:
            raise RuntimeError("cannot capture normal test plan")
        return [Job(index, tuple(call.args[0])) for index, call in enumerate(run.call_args_list)]


def independent(job: Job) -> bool:
    return (
        len(job.command) == 6
        and job.command[:5] == ("uv", "run", "--locked", "--no-sync", "python")
        and job.command[5] in INDEPENDENT
    )


def run_normal(jobs: list[Job], workers: int, output: Path) -> tuple[list[Result], list[int]]:
    from sigma.tooling import _safe_independent_test_step

    results: list[Result] = []
    skipped: list[int] = []
    index = 0
    while index < len(jobs):
        job = jobs[index]
        if independent(job):
            end = index + 1
            while end < len(jobs) and independent(jobs[end]):
                end += 1
            results.extend(run_batch(jobs[index:end], workers, output))
            index = end
        else:
            if any(row.code for row in results) and not _safe_independent_test_step(
                list(job.command)
            ):
                skipped.append(job.index)
            else:
                results.extend(run_batch([job], 1, output))
            index += 1
    return results, skipped


def collect_cases(suite: str) -> list[unittest.TestCase]:
    module = importlib.import_module(SUITES[suite])
    if any(hasattr(module, name) for name in ("load_tests", "setUpModule", "tearDownModule")):
        raise ValueError("custom module fixtures require an indivisible suite")

    def flatten(group: unittest.TestSuite) -> list[unittest.TestCase]:
        cases: list[unittest.TestCase] = []
        for item in group:
            if isinstance(item, unittest.TestSuite):
                cases.extend(flatten(item))
            elif isinstance(item, unittest.TestCase):
                cases.append(item)
            else:
                raise TypeError("unsupported test node")
        return cases

    loader = unittest.TestLoader()
    cases = flatten(loader.loadTestsFromModule(module))
    ids = [case.id() for case in cases]
    if not cases or len(set(ids)) != len(ids) or loader.errors:
        raise ValueError("unittest discovery incomplete or ambiguous")
    for case in cases:
        for cls in type(case).__mro__:
            if cls.__module__.startswith("unittest"):
                continue
            if any(name in cls.__dict__ for name in ("setUpClass", "tearDownClass")):
                raise ValueError("custom class fixtures require an indivisible group")
    return cases


def run_cases(suite: str, selected: str | None) -> int:
    cases = collect_cases(suite)
    if selected is not None:
        cases = [case for case in cases if case.id() == selected]
        if len(cases) != 1:
            raise ValueError("unknown or ambiguous case ID")
    actual_ids: list[str] = []
    case_started: dict[str, float] = {}
    case_seconds: dict[str, float] = {}

    class RecordingResult(unittest.TextTestResult):
        def startTest(self, test: unittest.TestCase) -> None:
            actual_ids.append(test.id())
            case_started[test.id()] = time.monotonic()
            super().startTest(test)

        def stopTest(self, test: unittest.TestCase) -> None:
            case_seconds[test.id()] = round(time.monotonic() - case_started[test.id()], 6)
            super().stopTest(test)

    class RecordingRunner(unittest.TextTestRunner):
        def _makeResult(self) -> RecordingResult:
            return RecordingResult(self.stream, self.descriptions, self.verbosity)

    result = RecordingRunner(verbosity=2).run(unittest.TestSuite(cases))
    print(
        "SIGMA_PROBE_CASES "
        + json.dumps(
            {
                "ids": actual_ids,
                "case_seconds": case_seconds,
                "outcome_ids": {
                    "skipped": sorted(test.id() for test, _ in result.skipped),
                    "failures": sorted(test.id() for test, _ in result.failures),
                    "errors": sorted(test.id() for test, _ in result.errors),
                    "expected_failures": sorted(test.id() for test, _ in result.expectedFailures),
                    "unexpected_successes": sorted(
                        test.id() for test in result.unexpectedSuccesses
                    ),
                },
                "ran": result.testsRun,
                "skipped": len(result.skipped),
                "failures": len(result.failures),
                "errors": len(result.errors),
                "expected_failures": len(result.expectedFailures),
                "unexpected_successes": len(result.unexpectedSuccesses),
            }
        ),
        flush=True,
    )
    return 0 if result.wasSuccessful() and actual_ids == [case.id() for case in cases] else 1


def discover(suite: str, output: Path) -> list[str]:
    directory = output / "discovery"
    directory.mkdir(mode=0o700)
    command = [sys.executable, str(Path(__file__).resolve()), "--internal-list", suite]
    result = subprocess.run(
        command, cwd=ROOT, env=isolated_env(directory), capture_output=True, text=True, check=False
    )
    (directory / "output.log").write_text(result.stdout + result.stderr)
    if result.returncode:
        raise RuntimeError("suite discovery failed; inspect discovery/output.log")
    records = [
        line.removeprefix("SIGMA_PROBE_IDS ")
        for line in result.stdout.splitlines()
        if line.startswith("SIGMA_PROBE_IDS ")
    ]
    if len(records) != 1:
        raise ValueError("missing unique discovery manifest")
    ids = json.loads(records[0])
    if not isinstance(ids, list) or not ids or not all(isinstance(x, str) for x in ids):
        raise ValueError("invalid discovery manifest")
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate test IDs")
    return ids


def case_jobs(suite: str, ids: list[str], unsplit: bool) -> list[Job]:
    prefix = (sys.executable, str(Path(__file__).resolve()), "--internal-run", suite)
    if unsplit:
        return [Job(0, prefix)]
    return [Job(index, (*prefix, "--case", case), case) for index, case in enumerate(ids)]


def verify_cases(results: list[Result], expected: list[str]) -> None:
    actual: list[str] = []
    for row in results:
        records = [
            line.removeprefix("SIGMA_PROBE_CASES ")
            for line in Path(row.log).read_text(errors="replace").splitlines()
            if line.startswith("SIGMA_PROBE_CASES ")
        ]
        if len(records) != 1:
            raise RuntimeError(f"missing test result manifest: {row.log}")
        value = json.loads(records[0])
        ids = value["ids"]
        if value["ran"] != len(ids) or (row.case_id is not None and ids != [row.case_id]):
            raise RuntimeError(f"test count or identity mismatch: {row.log}")
        actual.extend(ids)
    if sorted(actual) != sorted(expected):
        raise RuntimeError("executed test inventory differs from discovery")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--shard", choices=tuple(str(i) for i in range(1, 9)))
    mode.add_argument("--suite", choices=tuple(SUITES))
    mode.add_argument("--internal-list", choices=tuple(SUITES), help=argparse.SUPPRESS)
    mode.add_argument("--internal-run", choices=tuple(SUITES), help=argparse.SUPPRESS)
    parser.add_argument("--case", help=argparse.SUPPRESS)
    parser.add_argument("--workers", type=int, help="optional upper bound; default: auto")
    parser.add_argument("--memory-per-worker-mib", type=int, default=1024)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--execute-isolated-offline", action="store_true")
    parser.add_argument("--unsplit", action="store_true", help="single-process suite baseline")
    args = parser.parse_args()
    if args.internal_list:
        print(
            "SIGMA_PROBE_IDS "
            + json.dumps([case.id() for case in collect_cases(args.internal_list)])
        )
        return 0
    if args.internal_run:
        return run_cases(args.internal_run, args.case)
    if args.unsplit and not args.suite:
        parser.error("--unsplit requires --suite")
    workers = capacity(args.workers, args.memory_per_worker_mib)
    if not args.execute_isolated_offline:
        if args.shard:
            for job in normal_plan(args.shard):
                print(json.dumps({"command": job.command, "parallel_candidate": independent(job)}))
        print(f"Effective worker cap: {workers}; no tests executed")
        return 0
    if args.output is None:
        parser.error("execution requires a new --output directory")
    output = args.output.resolve()
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    started = time.monotonic()
    skipped: list[int] = []
    inventory_error = None
    if args.shard:
        jobs = normal_plan(args.shard)
        results, skipped = run_normal(jobs, workers, output)
    else:
        ids = discover(args.suite, output)
        jobs = case_jobs(args.suite, ids, args.unsplit)
        results = run_batch(jobs, workers, output)
        try:
            verify_cases(results, ids)
        except (RuntimeError, ValueError, KeyError) as exc:
            inventory_error = str(exc)
    report = {
        "requested_workers": args.workers,
        "effective_workers": workers,
        "wall_seconds": round(time.monotonic() - started, 3),
        "shard": args.shard,
        "suite": args.suite,
        "unsplit": args.unsplit,
        "planned": [job.__dict__ for job in jobs],
        "results": [row.__dict__ for row in results],
        "skipped_indices": skipped,
        "inventory_error": inventory_error,
    }
    (output / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    return next((row.code for row in results if row.code), int(inventory_error is not None))


def _interrupt(_signum: int, _frame: object) -> None:
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, _interrupt)
    raise SystemExit(main())
