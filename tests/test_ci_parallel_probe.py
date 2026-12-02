"""Provider-free regression tests for the opt-in parallel probe."""

import json
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from unittest.mock import patch

from ci_parallel_probe import (
    Job,
    Result,
    capacity,
    case_jobs,
    collect_cases,
    independent,
    isolated_env,
    run_batch,
    run_cases,
    run_normal,
    verify_cases,
)


def check_capacity() -> None:
    # Simulate resource limits independently of the machine running this test.
    files = {
        "/proc/self/cgroup": "0::/",
        "/proc/meminfo": "MemAvailable: 16777216 kB",
        "/sys/fs/cgroup/cpu.max": "max 100000",
    }
    with (
        patch("ci_parallel_probe.os.process_cpu_count", return_value=8, create=True),
        patch("ci_parallel_probe.os.sched_getaffinity", return_value=set(range(8)), create=True),
        patch("ci_parallel_probe._read", side_effect=lambda path: files.get(str(path), "")),
    ):
        assert capacity(None, 1024) == 8
        assert capacity(4, 1024) == 4
        assert capacity(16, 1024) == 8
        files["/sys/fs/cgroup/cpu.max"] = "400000 100000"
        assert capacity(None, 1024) == 4
        files["/sys/fs/cgroup/cpu.max"] = "max 100000"
        files["/sys/fs/cgroup/memory.max"] = str(4 * 1024**3)
        files["/sys/fs/cgroup/memory.current"] = "0"
        assert capacity(None, 1024) == 3
        assert capacity(None, 512) == 7


def check_parallel_probe() -> None:
    check_capacity()
    assert capacity(None, 1024) >= 1
    assert 1 <= capacity(4, 1024) <= 4
    assert capacity(1, 1024) == 1
    prefix = ("uv", "run", "--locked", "--no-sync", "python")
    assert independent(Job(0, (*prefix, "tests/example_math.py")))
    assert independent(Job(0, (*prefix, "tests/make_sample.py")))
    assert independent(Job(0, (*prefix, "tests/crucible_scheduler_evidence.py")))
    assert not independent(Job(0, (*prefix, "tests/deployment_package.py")))
    assert not independent(Job(0, (*prefix, "tests/storage.py")))
    assert not independent(Job(0, (*prefix, "tests/example_math.py", "--extra")))
    if os.name != "posix":
        return
    with TemporaryDirectory(prefix="sigma-parallel-regression-") as directory:
        root = Path(directory)
        cache = root / "uv-cache"
        cache.mkdir()
        with patch.dict(os.environ, {"UV_CACHE_DIR": str(cache), "UV_INDEX_URL": "fixture"}):
            env = isolated_env(root / "cache-check")
            assert env["UV_CACHE_DIR"] == str(cache)
            assert env["UV_OFFLINE"] == "1"
            assert "UV_INDEX_URL" not in env
        with patch.dict(os.environ, {"UV_CACHE_DIR": "relative"}):
            try:
                isolated_env(root / "invalid-cache")
            except ValueError:
                pass
            else:
                raise AssertionError("relative cache accepted")
        # The first job finishes after the second one. Results still retain plan order.
        jobs = [
            Job(0, (sys.executable, "-c", "import time; time.sleep(.08); raise SystemExit(7)")),
            Job(1, (sys.executable, "-c", "raise SystemExit(3)")),
            Job(
                2,
                (
                    sys.executable,
                    "-c",
                    (
                        "import os; print(os.environ['SIGMA_STATE_DIR']); "
                        "assert 'OPENAI_API_KEY' not in os.environ"
                    ),
                ),
            ),
            Job(3, (str(root / "missing-command"),)),
        ]
        with patch.dict(os.environ, {"OPENAI_API_KEY": "fixture-never-forwarded"}):
            results = run_batch(jobs, 2, root, cwd=root)
        assert [row.index for row in results] == [0, 1, 2, 3]
        assert [row.code for row in results] == [7, 3, 0, 2]
        assert (root / "check-0002" / "state").is_dir()
        assert str(root / "check-0002" / "state") in Path(results[2].log).read_text()
        assert "Could not start" in Path(results[3].log).read_text()
        for row in results:
            assert Path(row.log).is_file()
        fixture = root / "case-result.log"
        fixture.write_text('SIGMA_PROBE_CASES {"ids": ["suite.Case.test_one"], "ran": 1}\n')
        case = Result(0, ("test",), 0, 0.0, str(fixture), "suite.Case.test_one")
        verify_cases([case], ["suite.Case.test_one"])
        try:
            verify_cases([case, case], ["suite.Case.test_one"])
        except RuntimeError:
            pass
        else:
            raise AssertionError("duplicate executed case was accepted")
        try:
            verify_cases([case], ["suite.Case.test_other"])
        except RuntimeError:
            pass
        else:
            raise AssertionError("wrong test inventory was accepted")

    # Preserve the normal test plan's post-failure barriers, even in a pool.
    fake_tooling = ModuleType("sigma.tooling")
    fake_tooling._safe_independent_test_step = (  # type: ignore[attr-defined]
        lambda command: command != ["unsafe"]
    )
    seen: list[list[int]] = []

    def fake_batch(batch: list[Job], workers: int, output: Path) -> list[Result]:
        seen.append([job.index for job in batch])
        return [
            Result(job.index, job.command, 7 if job.index == 0 else 0, 0.0, "", None)
            for job in batch
        ]

    with (
        patch.dict(sys.modules, {"sigma.tooling": fake_tooling}),
        patch("ci_parallel_probe.run_batch", side_effect=fake_batch),
    ):
        result, skipped = run_normal(
            [
                Job(0, (*prefix, "tests/example_math.py")),
                Job(1, (*prefix, "tests/closure_basis.py")),
                Job(2, ("unsafe",)),
                Job(3, ("safe-barrier",)),
            ],
            2,
            Path("unused"),
        )
        assert seen == [[0, 1], [3]]
        assert skipped == [2]
        assert [row.code for row in result] == [7, 0, 0]

    class Fixture(unittest.TestCase):
        def test_one(self) -> None:
            self.assertTrue(True)

        def test_two(self) -> None:
            self.assertEqual(1, 1)

    module = ModuleType("parallel_probe_fixture")
    module.Fixture = Fixture  # type: ignore[attr-defined]
    with patch("ci_parallel_probe.importlib.import_module", return_value=module):
        ids = [case.id() for case in collect_cases("adaptive")]
        assert len(ids) == 2 and len(set(ids)) == 2
        assert [job.case_id for job in case_jobs("adaptive", ids, False)] == ids
        assert len(case_jobs("adaptive", ids, True)) == 1
        assert run_cases("adaptive", ids[0]) == 0
        assert run_cases("adaptive", None) == 0
        module.setUpModule = lambda: None  # type: ignore[attr-defined]
        try:
            collect_cases("adaptive")
        except ValueError:
            pass
        else:
            raise AssertionError("shared module fixture was split")


if __name__ == "__main__":
    check_parallel_probe()
    print(json.dumps({"parallel_probe": "passed"}))
