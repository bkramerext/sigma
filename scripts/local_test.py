#!/usr/bin/env python3
"""Trusted local SIGMA test runner. The operator authorizes reviewed code execution."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path, PurePosixPath
from typing import Any

SHA = re.compile(r"[0-9a-f]{40}")
PREFIX = re.compile(r"[0-9a-f]{7,40}")
RUN = re.compile(r"[0-9a-f]{32}")
PLAN_REF = "refs/heads/local-test-plans"
URLS = {
    "https://github.com/bkramerext/sigma.git",
    "https://github.com/bkramerext/sigma",
    "git@github.com:bkramerext/sigma.git",
    "ssh://git@github.com/bkramerext/sigma.git",
}
# Reserved current worker branches. New ownership requires reviewed runner update.
BRANCHES = {
    "BLUE": "blue/1092-checkpoint-advancement",
    "RED": "feature/sm-resume-1099",
    "ORANGE": "pq/orange-1094",
    "CYAN": "fix/cyan-publication-validation-1095",
}
PREREQUISITES = {"python-3.12", "uv", "locked-venv", "node", "npm", "tectonic", "zstd"}
REQUIRED = {"python-3.12", "uv", "locked-venv"}
PYTHON_TESTS = {
    "tests/test_session_observability.py": ("--integrated",),
    "tests/project_evidence.py": ("--integrated",),
    "tests/research_ethos.py": ("--integrated",),
    "tests/supervisor_experiment.py": ("--canonical",),
    **{
        "tests/" + name + ".py": ()
        for name in (
            "test_mid_session_source_resume", "test_mid_session_source_lineage",
            "test_source_quality_projection", "test_research_iteration_contracts",
            "test_research_adaptive_schedule", "test_context_access_wave2",
            "test_context_obligation_combined", "test_rq_combined_architecture",
            "test_rq_interval_production", "test_rq_interval_oracle",
            "test_research_targeted_context", "test_research_evidence_dependencies",
            "test_research_curation_transport", "test_research_curation_funding",
            "test_research_curation_requests", "test_research_obligation_curation",
            "test_research_obligation_attention", "test_rq_architecture_profiles",
            "test_research_adaptive_iteration", "provider_replay",
            "papers_part1", "papers_part2", "paper_scores", "paper_rewind",
            "publication_reference_compiler", "paper_collaboration_acceptance",
            "reference_compiler_integration", "project_transfer", "project_bundle",
            "test_local_test", "deployment_package", "research_supplied_evidence_integration",
        )
    },
}
MAX_PLAN = 64_000
MAX_TESTS = 32
TIMEOUT = 1800


class Blocked(Exception):
    """Only fixed, nonsecret error categories are displayed."""


def exact_keys(value: Any, keys: set[str]) -> bool:
    return isinstance(value, dict) and set(value) == keys


def no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise Blocked("duplicate JSON key")
        value[key] = item
    return value


def decode(raw: bytes) -> Any:
    if len(raw) > MAX_PLAN:
        raise Blocked("metadata size limit")
    try:
        return json.loads(raw, object_pairs_hook=no_duplicates)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise Blocked("invalid metadata JSON") from exc


def encode(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def canonical_path(value: Any) -> str:
    if not isinstance(value, str) or len(value) > 240:
        raise Blocked("invalid test path")
    if not re.fullmatch(
        r"(?:tests|src/sigma|scripts|browser_checks)/(?:[A-Za-z0-9_]+/)*[A-Za-z0-9_-]+\.py",
        value,
    ):
        raise Blocked("invalid test path")
    if PurePosixPath(value).as_posix() != value:
        raise Blocked("noncanonical test path")
    return value


def validate_plan(raw: bytes, sha: str) -> dict[str, Any]:
    plan = decode(raw)
    if not exact_keys(plan, {"schema", "sha", "branch", "owner", "prerequisites", "tests"}):
        raise Blocked("invalid plan fields")
    if type(plan["schema"]) is not int or plan["schema"] != 1 or plan["sha"] != sha:
        raise Blocked("plan SHA/schema mismatch")
    if not isinstance(sha, str) or not SHA.fullmatch(sha) or not isinstance(plan["owner"], str):
        raise Blocked("invalid SHA or owner")
    if BRANCHES.get(plan["owner"]) != plan["branch"] or not isinstance(plan["branch"], str):
        raise Blocked("unapproved owner/branch")
    prereqs = plan["prerequisites"]
    if (
        not isinstance(prereqs, list)
        or not all(isinstance(x, str) and x in PREREQUISITES for x in prereqs)
        or len(set(prereqs)) != len(prereqs)
        or not REQUIRED <= set(prereqs)
    ):
        raise Blocked("invalid prerequisites")
    entries = plan["tests"]
    if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_TESTS:
        raise Blocked("invalid test count")
    for row in entries:
        if not isinstance(row, dict):
            raise Blocked("invalid test entry")
        kind = row.get("kind")
        if kind == "python" and exact_keys(row, {"kind", "path", "args"}):
            path = canonical_path(row["path"])
            if path not in PYTHON_TESTS or row["args"] != list(PYTHON_TESTS[path]):
                raise Blocked("unapproved native test or arguments")
        elif kind in ("ruff", "pyright") and exact_keys(row, {"kind", "paths"}):
            paths = row["paths"]
            if not isinstance(paths, list) or not 1 <= len(paths) <= 32:
                raise Blocked("invalid lint path count")
            for path in paths:
                canonical_path(path)
        elif kind == "shard" and exact_keys(row, {"kind", "number"}):
            if type(row["number"]) is not int or not 1 <= row["number"] <= 8:
                raise Blocked("invalid shard")
        else:
            raise Blocked("unapproved command")
    return plan


class Git:
    def __init__(self, root: Path, *, fixture: bool = False):
        self.root = root.resolve()
        self.fixture = fixture
        self.namespace = "refs/local-test/" + uuid.uuid4().hex
        self.refs: list[str] = []
        if self.run("rev-parse", "--show-toplevel").decode().strip() != str(self.root):
            raise Blocked("run from SIGMA clone root")
        self.verify_remote()

    def run(
        self, *args: str, data: bytes | None = None, env: dict[str, str] | None = None
    ) -> bytes:
        # Trusted parent Git only. Never give its authentication environment to tests.
        cmd = [
            "git", "-C", str(self.root), "-c", "core.hooksPath=/dev/null",
            "-c", "protocol.ext.allow=never", *args,
        ]
        try:
            result = subprocess.run(
                cmd, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env=env, timeout=120, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Blocked("Git unavailable or timed out") from exc
        if result.returncode:
            raise Blocked("Git operation failed: " + args[0])
        return result.stdout

    def verify_remote(self) -> None:
        fetch = self.run("remote", "get-url", "--all", "origin").decode().splitlines()
        push = self.run("remote", "get-url", "--push", "--all", "origin").decode().splitlines()
        if len(fetch) != 1 or fetch != push:
            raise Blocked("ambiguous remote identity")
        if not self.fixture and fetch[0] not in URLS:
            raise Blocked("origin is not the approved SIGMA repository")

    def fetch(self, branch: str, label: str) -> str:
        self.verify_remote()
        ref = self.namespace + "/" + label
        if ref not in self.refs:
            self.refs.append(ref)
        # Only a unique private local ref moves; no checkout, index or remote ref change.
        self.run("fetch", "--no-tags", "--no-write-fetch-head", "origin", f"+{branch}:{ref}")
        sha = self.run("rev-parse", "--verify", ref + "^{commit}").decode().strip()
        if not SHA.fullmatch(sha):
            raise Blocked("invalid remote commit")
        return sha

    def close(self) -> None:
        for ref in self.refs:
            try:
                self.run("update-ref", "-d", ref)
            except Blocked:
                pass

    def ancestor(self, older: str, newer: str) -> bool:
        try:
            self.run("merge-base", "--is-ancestor", older, newer)
        except Blocked:
            return False
        return True

    def plan(self, prefix: str) -> tuple[dict[str, Any], bytes]:
        if not isinstance(prefix, str) or not PREFIX.fullmatch(prefix):
            raise Blocked("expected 7–40 lowercase hexadecimal characters")
        head = self.fetch(PLAN_REF, "plans")
        names = self.run("ls-tree", "--name-only", f"{head}:local-tests/plans").decode()
        matches = [
            name[:-5] for name in names.splitlines()
            if name.endswith(".json") and SHA.fullmatch(name[:-5]) and name.startswith(prefix)
        ]
        if len(matches) != 1:
            raise Blocked("missing or ambiguous exact-SHA plan")
        sha = matches[0]
        path = f"local-tests/plans/{sha}.json"
        # A plan must have one introduction, with no subsequent edits.
        revisions = self.run("log", "--format=%H", head, "--", path).splitlines()
        if len(revisions) != 1:
            raise Blocked("plan was changed after publication")
        entry = self.run("ls-tree", head, "--", path).decode()
        if not entry.startswith("100644 blob "):
            raise Blocked("plan is not a regular metadata file")
        raw = self.run("show", f"{head}:{path}")
        plan = validate_plan(raw, sha)
        tip = self.fetch("refs/heads/" + plan["branch"], "worker")
        if not self.ancestor(sha, tip):
            raise Blocked("tested commit is not on owning branch")
        matches = self.run("rev-parse", "--disambiguate=" + prefix).decode().splitlines()
        if len(matches) != 1 or matches[0] != sha:
            raise Blocked("Git SHA prefix ambiguous or missing")
        return plan, raw

    def upload(self, plan: dict[str, Any], receipt: dict[str, Any]) -> str:
        sha, branch, run_id = plan["sha"], plan["branch"], receipt["run_id"]
        if not RUN.fullmatch(run_id):
            raise Blocked("invalid run ID")
        path = f"local-tests/results/{sha}/{run_id}.json"
        payload = encode(receipt)
        if len(payload) > MAX_PLAN:
            raise Blocked("receipt size limit")
        for _ in range(3):
            tip = self.fetch("refs/heads/" + branch, "worker")
            if not self.ancestor(sha, tip):
                raise Blocked("owning branch no longer contains tested SHA")
            existing = self.run("ls-tree", tip, "--", path)
            if existing:
                if self.run("show", f"{tip}:{path}") == payload:
                    return tip
                raise Blocked("result path collision")
            # Append to the latest containing head; result explicitly names the
            # tested SHA and never asserts the upload parent passed the tests.
            # Use an independent index and plumbing, with fixed nonprivate author.
            with tempfile.TemporaryDirectory(prefix="sigma-test-index-") as directory:
                env = {
                    **os.environ,
                    "GIT_INDEX_FILE": str(Path(directory) / "index"),
                    "GIT_AUTHOR_NAME": "SIGMA local test",
                    "GIT_AUTHOR_EMAIL": "local-test@users.noreply.github.com",
                    "GIT_COMMITTER_NAME": "SIGMA local test",
                    "GIT_COMMITTER_EMAIL": "local-test@users.noreply.github.com",
                }
                blob = self.run("hash-object", "-w", "--stdin", data=payload).decode().strip()
                self.run("read-tree", tip, env=env)
                self.run("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", env=env)
                tree = self.run("write-tree", env=env).decode().strip()
                commit = self.run(
                    "commit-tree", tree, "-p", tip, "-m", f"Local test receipt {sha[:12]}",
                    env=env,
                ).decode().strip()
            delta = self.run("diff-tree", "--no-commit-id", "--name-only", "-r", tip, commit)
            if delta.decode().splitlines() != [path]:
                raise Blocked("result commit is not receipt-only")
            try:
                self.verify_remote()
                self.run(
                    "push", "--porcelain", "--no-verify", "origin", f"{commit}:refs/heads/{branch}"
                )
                return commit
            except Blocked:
                # Fetch again; normal non-force push rejects divergent races.
                continue
        raise Blocked("result push failed; receipt retained for retry")


def safe_file(root: Path, path: str) -> Path:
    target = root / canonical_path(path)
    for parent in (target, *target.parents):
        if parent == root:
            break
        if parent.is_symlink():
            raise Blocked("symlink in test path")
    if not target.is_file() or not target.resolve().is_relative_to(root):
        raise Blocked("test file missing or outside checkout")
    return target


def test_env(root: Path, private: Path, venv: Path, uv: str) -> dict[str, str]:
    for name in ("home", "state", "projects", "auth", "tmp", "cache"):
        (private / name).mkdir(mode=0o700)
    # No inherited environment other than PATH; no Git, provider, cloud or
    # dotenv credentials. This is process isolation, NOT an OS sandbox.
    path = os.pathsep.join(
        [str(venv / "bin"), str(Path(uv).parent), "/usr/bin", "/bin", "/usr/local/bin",
         "/opt/homebrew/bin", "/opt/homebrew/sbin"]
    )
    return {
        "PATH": path,
        "HOME": str(private / "home"),
        "XDG_CONFIG_HOME": str(private / "home"),
        "XDG_CACHE_HOME": str(private / "cache"),
        "TMPDIR": str(private / "tmp"),
        "SIGMA_STATE_DIR": str(private / "state"),
        "SIGMA_PROJECTS_ROOT": str(private / "projects"),
        "SIGMA_AUTH_HOME": str(private / "auth"),
        "SIGMA_CLOUD_AUTH_ENABLED": "false",
        "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
        "CI": "true",
        "UV_PROJECT_ENVIRONMENT": str(venv),
        "UV_NO_ENV_FILE": "1",
        "UV_OFFLINE": "1",
        "UV_NO_SYNC": "1",
        "UV_LOCKED": "1",
        "UV_PYTHON_DOWNLOADS": "never",
        "PYTHONPATH": str(root / "src"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
    }


def commands(entry: dict[str, Any], root: Path, uv: str) -> list[list[str]]:
    prefix = [uv, "run", "--locked", "--offline", "--no-sync"]
    if entry["kind"] == "python":
        safe_file(root, entry["path"])
        return [prefix + ["python", entry["path"], *entry["args"]]]
    if entry["kind"] in ("ruff", "pyright"):
        for path in entry["paths"]:
            safe_file(root, path)
        paths = entry["paths"]
        if entry["kind"] == "ruff":
            return [
                prefix + ["ruff", "check", *paths],
                prefix + ["ruff", "format", "--check", *paths],
            ]
        return [prefix + ["pyright", *paths]]
    return [prefix + ["python", "sigma", "test"]]


def safe_diagnostics(raw: bytes, allowed_paths: set[str] | None = None) -> list[str]:
    # Default deny: only known fixed exception categories and canonical
    # repository-relative locations, never raw traceback messages or URLs.
    text = raw.decode("utf-8", errors="replace")
    found: list[str] = []
    for kind in (
        "AssertionError", "ModuleNotFoundError", "ImportError", "TimeoutError",
        "ReplayMismatch", "SyntaxError", "TypeError", "ValueError", "PermissionError",
    ):
        if re.search(r"\b" + kind + r"\b", text):
            found.append(kind)
    allowed = set(PYTHON_TESTS) | (allowed_paths or set())
    for match in re.finditer(
        r"(?:tests|src/sigma|scripts|browser_checks)/[A-Za-z0-9_/.-]+\.py(?::\d{1,6})?", text
    ):
        value = match.group()
        try:
            canonical_path(value.split(":")[0])
        except Blocked:
            continue
        if value.split(":")[0] in allowed and value not in found:
            found.append(value)
        if len(found) >= 16:
            break
    return found[:16]


def execute(
    argv: list[str], root: Path, env: dict[str, str], allowed_paths: set[str] | None = None
) -> dict[str, Any]:
    start = time.monotonic()
    with tempfile.TemporaryFile() as output:
        try:
            result = subprocess.run(
                argv, cwd=root, env=env, stdout=output, stderr=subprocess.STDOUT,
                timeout=TIMEOUT, check=False, stdin=subprocess.DEVNULL,
            )
            code = result.returncode
            status = "PASS" if code == 0 else "FAIL"
        except subprocess.TimeoutExpired:
            code, status = None, "FAIL"
        except OSError:
            code, status = None, "BLOCKED"
        output.seek(0, os.SEEK_END)
        size = output.tell()
        output.seek(max(0, size - 64_000))
        diagnostic = safe_diagnostics(output.read(64_000), allowed_paths)
    return {
        "status": status, "exit_code": code,
        "duration_seconds": round(time.monotonic() - start, 3),
        "diagnostics": diagnostic,
    }


def run_tests(git: Git, plan: dict[str, Any], receipt: dict[str, Any]) -> None:
    with tempfile.TemporaryDirectory(prefix="sigma-local-test-") as directory:
        private = Path(directory)
        root = private / "checkout"
        venv = git.root / ".venv"
        uv = shutil.which("uv")
        if uv is None or not (venv / "bin/python").is_file():
            raise Blocked("prerequisite: existing locked .venv and uv")
        for name in plan["prerequisites"]:
            if name not in REQUIRED and shutil.which(name) is None:
                raise Blocked("prerequisite missing: " + name)
        for name in ("uv.lock", "pyproject.toml"):
            if (git.root / name).read_bytes() != git.run("show", f"{plan['sha']}:{name}"):
                raise Blocked("prerequisite: matching locked environment")
        # Separate repository, no shared .git/config, hooks, remote or index.
        clean_git = {
            "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
            "HOME": str(private),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
        }
        for argv in (
            ["git", "init", "-q", str(root)],
            ["git", "-C", str(root), "-c", "protocol.file.allow=always", "fetch",
             "--no-tags", str(git.root), plan["sha"]],
            ["git", "-C", str(root), "-c", "core.hooksPath=/dev/null", "checkout",
             "--detach", "--quiet", plan["sha"]],
        ):
            result = subprocess.run(
                argv, env=clean_git, capture_output=True, timeout=120, check=False
            )
            if result.returncode:
                raise Blocked("isolated checkout failed")
        actual = subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", "HEAD"], env=clean_git, timeout=30
        ).decode().strip()
        if actual != plan["sha"]:
            raise Blocked("isolated checkout SHA mismatch")
        if (root / ".env").exists() or (root / ".venv").exists():
            raise Blocked("unexpected tracked environment")
        env = test_env(root, private, venv, uv)
        version = subprocess.run(
            [str(venv / "bin/python"), "-I", "-c",
             "import sys; print('.'.join(map(str,sys.version_info[:3])))"],
            env=env, cwd=root, capture_output=True, timeout=30, check=False,
        )
        value = version.stdout.decode().strip()
        if version.returncode or not re.fullmatch(r"3\.12\.\d+", value):
            raise Blocked("prerequisite: Python 3.12 in locked .venv")
        receipt["versions"]["python"] = value
        uv_version = subprocess.run(
            [uv, "--version"], env=env, cwd=root, capture_output=True, timeout=30, check=False
        ).stdout.decode().strip()
        uv_match = re.match(r"uv \d+\.\d+\.\d+\b", uv_version)
        receipt["versions"]["uv"] = uv_match.group() if uv_match else "unknown"
        check = subprocess.run(
            [uv, "pip", "check", "--python", str(venv / "bin/python")],
            cwd=root, env=env, capture_output=True, timeout=60, check=False,
        )
        if check.returncode:
            raise Blocked("prerequisite: installed environment failed dependency consistency check")
        # Validate all paths before running any test.
        prepared = [(entry, commands(entry, root, uv)) for entry in plan["tests"]]
        for entry, argv_list in prepared:
            step_env = dict(env)
            if entry["kind"] == "shard":
                step_env["SIGMA_CI_TEST_SHARD"] = str(entry["number"])
            for number, argv in enumerate(argv_list):
                result = execute(argv, root, step_env, set(entry.get("paths", [])))
                result.update(test=entry, command_index=number)
                receipt["commands"].append(result)
                print(f"{entry['kind']} [{number}]: {result['status']}", flush=True)


def spool() -> Path:
    root = Path.home() / ".local" / "state" / "sigma-local-test"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if root.is_symlink() or root.stat().st_mode & 0o077:
        raise Blocked("receipt directory must be private")
    return root


def persist(receipt: dict[str, Any]) -> Path:
    root = spool()
    target = root / (receipt["run_id"] + ".json")
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(encode(receipt))
        handle.flush()
        os.fsync(handle.fileno())
    return target


def new_receipt(plan: dict[str, Any], raw: bytes) -> dict[str, Any]:
    return {
        "schema": 1, "run_id": uuid.uuid4().hex, "tested_sha": plan["sha"],
        "plan_sha256": hashlib.sha256(raw).hexdigest(), "owner": plan["owner"],
        "branch": plan["branch"], "commands": [], "overall": "BLOCKED",
        "versions": {"platform": platform.system(), "machine": platform.machine()},
        "qualification": "Local evidence for tested_sha only; not CI or current-head clearance.",
    }


def run_local(git: Git, prefix: str) -> int:
    plan, raw = git.plan(prefix)
    receipt = new_receipt(plan, raw)
    try:
        run_tests(git, plan, receipt)
        statuses = {item["status"] for item in receipt["commands"]}
        receipt["overall"] = (
            "FAIL" if "FAIL" in statuses else "BLOCKED" if "BLOCKED" in statuses else "PASS"
        )
    except (Blocked, OSError, subprocess.SubprocessError) as exc:
        receipt["overall"] = "BLOCKED"
        receipt["blocker"] = (
            str(exc) if isinstance(exc, Blocked) else "local prerequisite or process failure"
        )
    except KeyboardInterrupt:
        receipt["overall"] = "BLOCKED"
        receipt["blocker"] = "operator interrupted execution"
    persist(receipt)
    try:
        uploaded = git.upload(plan, receipt)
        print(f"{receipt['overall']} {plan['sha']} receipt committed: {uploaded}")
    except (Blocked, KeyboardInterrupt):
        print(
            f"{receipt['overall']} {plan['sha']} receipt retained; "
            f"retry: $HOME/.local/bin/sigma-local-test --retry {receipt['run_id']}"
        )
        return 3
    return {"PASS": 0, "FAIL": 1, "BLOCKED": 2}[receipt["overall"]]


def retry(git: Git, run_id: str) -> int:
    if not RUN.fullmatch(run_id):
        raise Blocked("invalid receipt ID")
    receipt = decode((spool() / (run_id + ".json")).read_bytes())
    if not isinstance(receipt, dict) or receipt.get("run_id") != run_id:
        raise Blocked("invalid saved receipt")
    plan, raw = git.plan(receipt["tested_sha"])
    if (
        receipt.get("plan_sha256") != hashlib.sha256(raw).hexdigest()
        or receipt.get("owner") != plan["owner"]
        or receipt.get("branch") != plan["branch"]
        or receipt.get("overall") not in {"PASS", "FAIL", "BLOCKED"}
    ):
        raise Blocked("receipt plan identity mismatch")
    commit = git.upload(plan, receipt)
    print(f"Receipt uploaded: {commit}")
    return {"PASS": 0, "FAIL": 1, "BLOCKED": 2}[receipt["overall"]]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sha", nargs="?")
    parser.add_argument("--retry")
    args = parser.parse_args()
    git = None
    try:
        if bool(args.sha) == bool(args.retry):
            raise Blocked("supply SHA or --retry RUN_ID")
        git = Git(Path.cwd())
        return retry(git, args.retry) if args.retry else run_local(git, args.sha)
    except (Blocked, OSError, subprocess.SubprocessError, KeyError, TypeError) as exc:
        print("BLOCKED:", str(exc) if isinstance(exc, Blocked) else "local prerequisite failure")
        return 2
    finally:
        if git is not None:
            git.close()


if __name__ == "__main__":
    sys.exit(main())
