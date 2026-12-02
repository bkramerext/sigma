"""Provider-free regression for the full core benchmark plan and equivalence check."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from ci_parallel_benchmark import (
    Mandatory,
    benchmark_arms,
    candidate,
    grouped_run,
    main,
    mandatory_plan,
    run_arm,
    signature,
    successful,
)
from ci_parallel_probe import Job, Result
from ci_parallel_resources import ProcessTreeSampler, tree_rss_bytes

WORKFLOW = """jobs:
  verify:
    steps:
      - name: Mandatory adaptive scheduling boundaries
        if: ${{ always() && matrix.shard == '8' }}
        shell: bash scripts/ci_timed_step.sh default mandatory-adaptive-scheduling-boundaries {0}
        run: uv run --locked --no-sync python tests/test_research_adaptive_schedule.py
      - name: Mandatory combined source and peer context contract
        if: ${{ always() && matrix.shard == '4' }}
        shell: bash scripts/ci_timed_step.sh strict mandatory-combined-source-and-peer-context-contract {0}
        run: |
          uv run --locked --no-sync python -c "assert True"
          uv run --locked --no-sync python tests/test_context_access_wave2.py
      - name: Mandatory offline research architecture profile validation
        if: ${{ always() && matrix.shard == '6' }}
        shell: bash scripts/ci_timed_step.sh default mandatory-offline-research-architecture-profile-validation {0}
        run: uv run --locked --no-sync python tests/test_rq_architecture_profiles.py
      - name: Upload per-shard test timing
        if: always()
        uses: actions/upload-artifact@v4
  real-paper-pdf:
    steps:
      - name: Mandatory ignored other job
"""


def check_benchmark() -> None:
    assert benchmark_arms(1) == [(1, False), (1, True)]
    assert benchmark_arms(3) == [(1, False), (2, True), (3, True)]
    assert benchmark_arms(8) == [(1, False), (2, True), (4, True), (8, True)]
    assert benchmark_arms(12) == [(1, False), (2, True), (4, True), (8, True), (12, True)]
    assert benchmark_arms(16)[-1] == (16, True)
    steps = mandatory_plan(WORKFLOW)
    assert [row.shard for row in steps] == ["8", "4", "6"]
    assert steps[1].body.splitlines() == [
        'uv run --locked --no-sync python -c "assert True"',
        "uv run --locked --no-sync python tests/test_context_access_wave2.py",
    ]
    assert steps[1].strict
    assert candidate(steps[0]) == "adaptive"
    assert candidate(steps[2]) is None
    for filename, suite in (
        ("test_research_obligation_attention.py", "attention"),
        ("test_research_iteration_contracts.py", "iteration"),
        ("test_rq_combined_architecture.py", "combined"),
        ("test_rq_interval_production.py", "finite"),
    ):
        unit = Mandatory(
            "candidate", "1", f"uv run --locked --no-sync python tests/{filename}", False
        )
        assert candidate(unit) == suite
    for unsupported in (
        WORKFLOW.replace("always() && matrix.shard", "success() && matrix.shard"),
        WORKFLOW.replace("Mandatory adaptive", "Unrecognized adaptive"),
        WORKFLOW.replace("        run: |", "        env: {}\n        run: |"),
    ):
        try:
            mandatory_plan(unsupported)
        except ValueError:
            pass
        else:
            raise AssertionError("unsupported mandatory step accepted")
    ids = ["fixture.A.test_one", "fixture.A.test_two"]
    normal = [Job(0, ("normal",))]
    plan = [steps[0], Mandatory("Mandatory final", "8", "final command", False)]
    calls: list[tuple[int, list[str | None]]] = []

    def fake_batch(jobs: list[Job], workers: int, output: Path) -> list[Result]:
        calls.append((workers, [job.case_id for job in jobs]))
        rows = []
        for job in jobs:
            log = output / f"{job.index}.log"
            if job.case_id is None and job.command[-1] == "final command":
                log.write_text("final")
            else:
                actual = [job.case_id] if job.case_id else ids
                record = {
                    "ids": actual,
                    "case_seconds": dict.fromkeys(actual, 1.0),
                    "outcome_ids": {
                        "skipped": [],
                        "failures": [],
                        "errors": [],
                        "expected_failures": [],
                        "unexpected_successes": [],
                    },
                    "ran": len(actual),
                    "skipped": 0,
                    "failures": 0,
                    "errors": 0,
                    "expected_failures": 0,
                    "unexpected_successes": 0,
                }
                log.write_text("SIGMA_PROBE_CASES " + json.dumps(record) + "\n")
            rows.append(Result(job.index, job.command, 0, 1.0, str(log), job.case_id))
        return rows

    with (
        TemporaryDirectory() as tmp,
        patch("ci_parallel_benchmark.normal_plan", return_value=normal),
        patch("ci_parallel_benchmark.run_normal") as run_normal,
        patch("ci_parallel_benchmark.discover", return_value=ids) as discover,
        patch("ci_parallel_benchmark.run_batch", side_effect=fake_batch),
    ):
        root = Path(tmp)
        run_normal.return_value = ([Result(0, ("normal",), 0, 1.0, "", None)], [])
        baseline = run_arm("8", plan, 1, False, root / "serial", {})
        parallel = run_arm("8", plan, 2, True, root / "parallel", {ids[1]: 4.0})
        assert successful(baseline) and successful(parallel)
        assert signature(baseline) == signature(parallel)
        different = json.loads(json.dumps(parallel))
        different["mandatory"][0]["manifest"]["outcome_ids"]["skipped"] = [ids[0]]
        assert signature(baseline) != signature(different)
        different = json.loads(json.dumps(parallel))
        different["mandatory"][0]["manifest"]["case_seconds"][ids[0]] = 99.0
        assert signature(baseline) == signature(different)
        assert calls == [(1, [None]), (1, [None]), (2, ids[::-1]), (1, [None])]
        # Mandatory gates must continue after either a normal failure or split discovery failure.
        run_normal.return_value = ([Result(0, ("normal",), 7, 1.0, "", None)], [])
        discover.side_effect = RuntimeError("discovery failed")
        failure = run_arm("8", plan, 2, True, root / "failure", {})
        assert not successful(failure)
        assert (root / "failure" / "2.log").read_text() == "final"


def check_failed_arm_does_not_abort_comparison() -> None:
    calls = []

    def fake_arm(shard, steps, workers, split, output, case_seconds):
        output.mkdir()
        calls.append((workers, split))
        return {
            "wall_seconds": 10.0 / workers,
            "normal_plan": [["normal"]],
            "normal_results": [{"index": 0, "command": ["normal"], "code": int(workers == 4)}],
            "skipped": [],
            "mandatory": [],
        }

    with TemporaryDirectory() as tmp:
        output = Path(tmp) / "comparison"
        argv = [
            "benchmark",
            "--shard",
            "8",
            "--repeats",
            "2",
            "--execute-isolated-offline",
            "--output",
            str(output),
        ]
        with (
            patch("sys.argv", argv),
            patch("ci_parallel_benchmark.mandatory_plan", return_value=[]),
            patch("ci_parallel_benchmark.capacity", return_value=4),
            patch("ci_parallel_benchmark.run_arm", side_effect=fake_arm),
        ):
            assert main() == 1
        assert sorted(calls) == [(1, False)] * 2 + [(2, True)] * 2 + [(4, True)] * 2
        summary = json.loads((output / "summary.json").read_text())
        assert summary["1-serial"]["eligible"]
        assert summary["2-split"]["eligible"]
        assert not summary["4-split"]["eligible"]
        assert summary["4-split"]["failed_repeats"] == [0, 1]
        assert summary["4-split"]["median"] is None
        assert len(list(output.glob("repeat-*/report.json"))) == 6


def check_resource_sampling() -> None:
    with TemporaryDirectory() as tmp:
        proc = Path(tmp)

        def row(pid: int, parent: int, rss: int) -> None:
            path = proc / str(pid)
            path.mkdir()
            fields = ["S", str(parent), *["0"] * 19, str(rss)]
            (path / "stat").write_text(f"{pid} (name with ) space) " + " ".join(fields))

        row(10, 1, 3)
        row(11, 10, 5)
        row(12, 11, 7)
        row(20, 1, 500)
        (proc / "30").mkdir()  # process disappeared
        assert tree_rss_bytes(proc, 10, 4096) == 15 * 4096
        assert tree_rss_bytes(proc, 99, 4096) is None
    with patch("ci_parallel_resources.tree_rss_bytes", side_effect=[100, 200]):
        with ProcessTreeSampler(interval_seconds=100) as sampler:
            pass
        assert sampler.report()["sampled_peak_tree_rss_bytes"] == 200
        assert sampler.report()["rss_sample_count"] == 2
    with patch("ci_parallel_resources.tree_rss_bytes", return_value=None):
        with ProcessTreeSampler(interval_seconds=100) as sampler:
            pass
        assert sampler.report()["sampled_peak_tree_rss_bytes"] is None
        assert sampler.report()["rss_unavailable_samples"] == 2


def check_grouped_run() -> None:
    command = ("uv", "run", "--locked", "--no-sync", "python", "tests/research_sessions_part3c.py")
    limits = {"session.recovered": 2}
    observed: list[tuple[int, list[str]]] = []
    bad = False

    def fake_batch(jobs: list[Job], workers: int, output: Path) -> list[Result]:
        groups = [job.command[-1] for job in jobs]
        observed.append((workers, groups))
        rows = []
        for job, group in zip(jobs, groups, strict=True):
            ids = {"all": ["a:1", "b:2"], "heavy": ["a:1"], "remaining": ["b:2"]}[group]
            counts = {"session.recovered": 2 if group == "all" else 1}
            record = {
                "group": group,
                "ids": ids,
                "fault_limits": limits,
                "fault_counts": counts,
            }
            if bad and group == "remaining":
                counts["session.recovered"] = 2
            log = output / f"{job.index}.log"
            log.write_text("SIGMA_SERIAL_CASES " + json.dumps(record) + "\n")
            rows.append(Result(job.index, job.command, 0, 1.0, str(log), None))
        return rows

    with (
        TemporaryDirectory() as tmp,
        patch("ci_parallel_benchmark.run_batch", side_effect=fake_batch),
    ):
        root = Path(tmp)
        script = Path(command[-1]).name
        _, manifest = grouped_run(command, script, 1, False, root / "native", {})
        baseline = {script: manifest}
        _, parallel = grouped_run(command, script, 4, True, root / "split", baseline)
        assert manifest == parallel
        assert observed == [(1, ["all"]), (4, ["heavy", "remaining"])]
        bad = True
        for name, reference in (("missing", {}), ("budget", baseline)):
            try:
                grouped_run(command, script, 4, True, root / name, reference)
            except ValueError:
                pass
            else:
                raise AssertionError("invalid grouped arm accepted")


if __name__ == "__main__":
    check_grouped_run()
    check_resource_sampling()
    check_benchmark()
    check_failed_arm_does_not_abort_comparison()
    print("PASS complete mandatory plan parsing, equivalence, scheduling and failure continuation")
