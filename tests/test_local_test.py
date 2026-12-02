"""Provider-free tests of the trusted local dispatcher with a bare fixture remote."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/local_test.py"
spec = importlib.util.spec_from_file_location("local_test", SCRIPT)
assert spec is not None and spec.loader is not None
local = importlib.util.module_from_spec(spec)
spec.loader.exec_module(local)


def git(root, *args):
    return subprocess.check_output(
        ["git", "-C", str(root), *args], stderr=subprocess.DEVNULL
    ).decode().strip()


def rejected(fn):
    try:
        fn()
    except local.Blocked:
        return
    raise AssertionError("Expected rejection")


def run():
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        remote = root / "remote.git"
        clone = root / "clone"
        subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
        subprocess.run(["git", "init", "-b", "main", str(clone)], check=True, capture_output=True)
        git(clone, "config", "user.email", "fixture@example.invalid")
        git(clone, "config", "user.name", "Fixture")
        git(clone, "remote", "add", "origin", str(remote))
        (clone / "original").write_text("original")
        git(clone, "add", "original")
        git(clone, "commit", "-m", "fixture")
        sha = git(clone, "rev-parse", "HEAD")
        branch = local.BRANCHES["BLUE"]
        git(clone, "push", "origin", f"{sha}:refs/heads/{branch}")
        plan = {
            "schema": 1, "sha": sha, "owner": "BLUE", "branch": branch,
            "prerequisites": sorted(local.REQUIRED),
            "tests": [{"kind": "python", "path": "tests/test_session_observability.py",
                       "args": ["--integrated"]}],
        }
        raw = local.encode(plan)
        assert local.validate_plan(raw, sha) == plan
        for bad in (
            {**plan, "branch": "main"},
            {**plan, "owner": "RED"},
            {**plan, "schema": True},
            {**plan, "extra": "arbitrary"},
            {**plan, "tests": [{"kind": "shell", "command": "echo hi"}]},
            {**plan, "tests": [{"kind": "python", "path": "tests/../evil.py", "args": []}]},
            {**plan, "tests": [{"kind": "python", "path": "tests/test_session_observability.py",
                                "args": ["--live"]}]},
        ):
            rejected(lambda bad=bad: local.validate_plan(local.encode(bad), sha))
        rejected(lambda: local.decode(b'{"x":1,"x":2}'))
        git(clone, "checkout", "-b", "plans")
        directory = clone / "local-tests/plans"
        directory.mkdir(parents=True)
        (directory / (sha + ".json")).write_bytes(raw)
        git(clone, "add", ".")
        git(clone, "commit", "-m", "plan")
        git(clone, "push", "origin", "HEAD:refs/heads/local-test-plans")
        git(clone, "checkout", "main")
        (clone / "original").write_text("staged")
        git(clone, "add", "original")
        (clone / "original").write_text("unstaged")
        initial = git(clone, "status", "--porcelain")
        initial_index = git(clone, "diff", "--cached")
        rejected(lambda: local.Git(clone))
        adapter = local.Git(clone, fixture=True)
        try:
            actual, actual_raw = adapter.plan(sha[:12])
            assert actual == plan and actual_raw == raw
            for status in ("PASS", "FAIL", "BLOCKED"):
                receipt = local.new_receipt(plan, raw)
                receipt["overall"] = status
                tip = adapter.upload(plan, receipt)
                path = f"local-tests/results/{sha}/{receipt['run_id']}.json"
                assert json.loads(git(clone, "show", f"{tip}:{path}")) == receipt
                assert git(clone, "diff-tree", "--no-commit-id", "--name-only", "-r", tip) == path
                assert adapter.upload(plan, receipt) == tip
                assert git(clone, "status", "--porcelain") == initial
                assert git(clone, "diff", "--cached") == initial_index
                assert git(clone, "rev-parse", "HEAD") == sha
            # Inject a push failure. Durable receipt remains independent of rerun.
            receipt = local.new_receipt(plan, raw)
            receipt["overall"] = "FAIL"
            original_run = adapter.run

            def fail_push(*args, **kwargs):
                if args[0] == "push":
                    raise local.Blocked("fixture upload failure")
                return original_run(*args, **kwargs)

            with patch.object(adapter, "run", side_effect=fail_push):
                rejected(lambda: adapter.upload(plan, receipt))
            tip = adapter.upload(plan, receipt)
            # Inject a competing non-result commit immediately before push.
            # The receipt must retain its old tested SHA and attach only to
            # the newest ancestor-compatible branch, without overwriting code.
            race = local.new_receipt(plan, raw)
            raced = False

            def race_push(*args, **kwargs):
                nonlocal raced
                if args[0] == "push" and not raced:
                    raced = True
                    git(clone, "stash", "push", "-m", "fixture only")
                    git(clone, "checkout", "-b", "racing-worker", tip)
                    (clone / "race-code").write_text("unrelated newer code")
                    git(clone, "add", "race-code")
                    git(clone, "commit", "-m", "competing worker")
                    git(clone, "push", "origin", f"HEAD:refs/heads/{branch}")
                    git(clone, "checkout", "main")
                    git(clone, "stash", "pop", "--index")
                return original_run(*args, **kwargs)

            with patch.object(adapter, "run", side_effect=race_push):
                raced_tip = adapter.upload(plan, race)
            assert raced
            assert git(clone, "show", f"{raced_tip}:race-code") == "unrelated newer code"
            race_path = f"local-tests/results/{sha}/{race['run_id']}.json"
            assert json.loads(git(clone, "show", f"{raced_tip}:{race_path}"))["tested_sha"] == sha
            assert git(clone, "status", "--porcelain") == initial
            assert git(clone, "diff", "--cached") == initial_index
            # Same plan prefix with a second matching filename must fail closed.
            git(clone, "stash", "push", "-m", "fixture only")
            git(clone, "checkout", "plans")
            collision = sha[:7] + ("0" * 33 if sha[7:] != "0" * 33 else "1" * 33)
            (directory / (collision + ".json")).write_bytes(raw)
            git(clone, "add", ".")
            git(clone, "commit", "-m", "ambiguous fixture")
            git(clone, "push", "origin", "HEAD:refs/heads/local-test-plans")
            rejected(lambda: adapter.plan(sha[:7]))
            assert adapter.plan(sha)[0] == plan
        finally:
            adapter.close()
        private = root / "private"
        private.mkdir()
        with patch.dict(os.environ, {"OPENAI_API_KEY": "SECRET", "GIT_ASKPASS": "secret"}):
            env = local.test_env(clone, private, Path(sys.executable).parent.parent, "/usr/bin/uv")
        assert "OPENAI_API_KEY" not in env and "GIT_ASKPASS" not in env
        assert env["SIGMA_CLOUD_AUTH_ENABLED"] == "false"
        diagnostics = local.safe_diagnostics(
            b"AssertionError: sk-private-secret /Users/private/name https://private.invalid "
            b"tests/test_session_observability.py:12"
        )
        assert diagnostics == ["AssertionError", "tests/test_session_observability.py:12"]
        assert local.execute([sys.executable, "-c", "pass"], clone, env)["status"] == "PASS"
        assert (
            local.execute([sys.executable, "-c", "raise AssertionError"], clone, env)["status"]
            == "FAIL"
        )
        assert local.execute(["/nonexistent/fixture"], clone, env)["status"] == "BLOCKED"
        test_dir = clone / "tests"
        test_dir.mkdir(exist_ok=True)
        (test_dir / "escape.py").symlink_to(root / "outside.py")
        rejected(lambda: local.safe_file(clone, "tests/escape.py"))
    print("PASS local test plan, exact SHA, receipt-only Git, retry, environment and redaction")


if __name__ == "__main__":
    run()
