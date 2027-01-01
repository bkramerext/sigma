"""Focused browser pilot inventory, admission and matched-evidence controls."""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "browser_parallel_pilot", ROOT / "browser_checks/parallel_pilot.py"
)
assert SPEC is not None and SPEC.loader is not None
pilot = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = pilot
SPEC.loader.exec_module(pilot)


class BrowserParallelPilotTests(unittest.TestCase):
    def test_exact_existing_workflow_inventory(self) -> None:
        raw = pilot.WORKFLOW.read_text(encoding="utf-8")
        fixtures = pilot.inventory(raw)
        self.assertEqual(len(fixtures), 16)
        self.assertEqual(sum(len(row.scripts) for row in fixtures), 31)
        self.assertIn(
            "provider_session_generation.py",
            next(row.scripts for row in fixtures if "model_availability.py" in row.scripts),
        )
        self.assertEqual({row.group for row in fixtures}, {1, 2, 3, 4})
        self.assertIn(
            "paused_session_clarity.py",
            next(row.scripts for row in fixtures if "save_as_contract.py" in row.scripts),
        )
        with self.assertRaises(ValueError):
            pilot.inventory(raw.replace("python browser_checks/save_as_contract.py", "true"))
        with self.assertRaises(ValueError):
            pilot.inventory(raw.replace("matrix.group == '1'", "matrix.group == '2'", 1))
        self.assertIn("trap 'kill", next(row.shell for row in fixtures if len(row.scripts) == 6))

    def test_memory_and_cpu_constraints(self) -> None:
        with (
            patch.object(pilot, "_cgroup_limits", return_value=(4096 * pilot.MIB, 3)),
            patch.object(Path, "read_text", return_value="MemAvailable: 8388608 kB\n"),
            patch.object(os, "sched_getaffinity", return_value=set(range(8)), create=True),
        ):
            result = pilot.capacity(8, memory_per_fixture_mib=1536, reserve_mib=1024)
            self.assertEqual(result["workers"], 2)
            self.assertEqual(result["effective_cpus"], 3)
            self.assertEqual(result["available_mib"], 4096)
            self.assertEqual(
                pilot.capacity(8, memory_per_fixture_mib=4096, reserve_mib=1024)["workers"], 0
            )

    def test_private_environment_and_namespace_command(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            first = pilot._environment(root / "first", root / "browsers", root / "cache")
            second = pilot._environment(root / "second", root / "browsers", root / "cache")
            for key in (
                "HOME",
                "XDG_CACHE_HOME",
                "XDG_CONFIG_HOME",
                "XDG_DATA_HOME",
                "npm_config_cache",
                "GITHUB_STEP_SUMMARY",
            ):
                self.assertNotEqual(first[key], second[key])
            self.assertEqual(first["TMPDIR"], "/tmp")
            self.assertEqual(first["UV_OFFLINE"], "1")
            # The cache is mounted privately at the original absolute path.
            self.assertEqual(first["UV_CACHE_DIR"], str(root / "cache"))
            self.assertEqual(first["UV_CACHE_DIR"], second["UV_CACHE_DIR"])
            self.assertEqual(first["SIGMA_CLOUD_AUTH_ENABLED"], "false")
            self.assertNotIn("OPENAI_API_KEY", first)
            self.assertNotIn("GITHUB_TOKEN", first)
            command = pilot._namespace_command(root, 60)
            for option in ("--mount", "--net", "--ipc", "--pid", "--kill-child=SIGKILL"):
                self.assertIn(option, command)

    def test_compare_rejects_failed_or_incomplete_inventory(self) -> None:
        workflow = pilot.WORKFLOW.read_text(encoding="utf-8")
        fixtures = [item for item in pilot.inventory(workflow) if item.group == 2]
        serial = {
            "group": 2,
            "checkout_sha": "same-exact-head",
            "workflow_sha256": hashlib.sha256(workflow.encode()).hexdigest(),
            "wall_seconds": 100.0,
            "capacity": {"workers": 1},
            "fixtures": [
                {
                    "group": item.group,
                    "name": item.name,
                    "scripts": list(item.scripts),
                    "shell_sha256": hashlib.sha256(item.shell.encode()).hexdigest(),
                    "returncode": 0,
                }
                for item in fixtures
            ],
        }
        parallel = copy.deepcopy(serial)
        parallel["capacity"]["workers"] = 2
        parallel["wall_seconds"] = 60.0
        self.assertAlmostEqual(pilot.compare(serial, parallel)["speedup"], 100 / 60)
        for mutation in (
            "failed",
            "missing",
            "different_recipe",
            "capped_to_serial",
            "different_head",
        ):
            invalid = copy.deepcopy(parallel)
            if mutation == "failed":
                invalid["fixtures"][0]["returncode"] = 1
            elif mutation == "missing":
                invalid["fixtures"].pop()
            elif mutation == "different_recipe":
                invalid["fixtures"][0]["shell_sha256"] = "bad"
            elif mutation == "different_head":
                invalid["checkout_sha"] = "different-head"
            else:
                invalid["capacity"]["workers"] = 1
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                pilot.compare(serial, invalid)


if __name__ == "__main__":
    unittest.main()
