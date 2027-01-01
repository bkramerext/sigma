"""Isolated browser fixtures used by required CI and paired benchmarks.

Linux hosted runner only. Run after the workflow's dependency/Chromium warmup:
  python browser_checks/parallel_pilot.py --probe --workers 2 --output "$RUNNER_TEMP/bp-probe"
  python browser_checks/parallel_pilot.py --group 2 --workers 1 --output "$RUNNER_TEMP/bp-serial"
  python browser_checks/parallel_pilot.py --group 2 --workers 2 --output "$RUNNER_TEMP/bp-parallel"

Each original workflow shell block remains one fixture (including its shared
server lifecycle and ordered scripts). No live network, no fallback to a shared
namespace, and no performance claim for failed/incomplete fixture inventories.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "tests/ci_browser_serial_workflow.yml"
MIB = 1024 * 1024
# Deliberately explicit inventory. A workflow change must be reconciled, not
# silently dropped or regrouped. Preserve shared-server order within each block.
EXPECTED = {
    1: (
        ("collaboration_local_accounts.py",),
        ("save_as_contract.py", "paused_session_clarity.py"),
    ),
    2: (
        ("persistent_source_quality.py",),
        ("combined_research_disclosures.py",),
        (
            "project_types_436.py",
            "text_action_appearance.py",
            "transcript_reconciliation.py",
            "dual_pmt_transcript.py",
            "project_email.py",
            "collaboration_settings.py",
        ),
    ),
    3: (
        ("issue525_project_diagnostics.py",),
        ("t47_conclusion.py",),
        ("research_qa.py",),
        ("t201_overflow.py", "t81_public_legal_pages.py"),
        ("t92_recent_running.py",),
    ),
    4: (
        ("persistent_research_knowledge.py",),
        ("hosted_sponsored_connection.py",),
        ("guest_samples.py",),
        ("session_label_hovertext.py",),
        ("about_backdrop.py", "about_dialog_acceptance.py"),
        (
            "model_availability.py",
            "project_title_hover.py",
            "pane_collapse_autosave.py",
            "provider_session_generation.py",
            "dual_pmt_settings.py",
            "direct_key_settings_1576.py",
            "provider_key_draft_dialog_1586.py",
            "gemini_recovery.py",
        ),
    ),
}


@dataclass(frozen=True)
class Fixture:
    group: int
    name: str
    scripts: tuple[str, ...]
    shell: str


def inventory(workflow: str) -> list[Fixture]:
    fixtures = []
    blocks = re.split(r"(?m)^      - name: ", workflow)[1:]
    for block in blocks:
        group = re.search(r"matrix\.group == '([1-4])'", block)
        if group is None:
            continue
        lines = block.splitlines()
        try:
            start = lines.index("        run: |") + 1
        except ValueError as exc:
            raise ValueError("Browser fixture has no supported literal shell block") from exc
        body = []
        for line in lines[start:]:
            if line and not line.startswith("          "):
                break
            body.append(line[10:])
        shell = "\n".join(body).rstrip() + "\n"
        scripts = tuple(re.findall(r"\bpython browser_checks/([A-Za-z0-9_]+\.py)\b", shell))
        if not scripts or not shell.startswith("set -euo pipefail\n"):
            raise ValueError(f"Unsupported browser fixture: {lines[0]}")
        fixtures.append(Fixture(int(group[1]), lines[0], scripts, shell))
    actual = {
        group: tuple(item.scripts for item in fixtures if item.group == group) for group in EXPECTED
    }
    if actual != EXPECTED or len(fixtures) != 16:
        raise ValueError("Browser inventory changed: reconcile all fixture groups/scripts first")
    if len({script for item in fixtures for script in item.scripts}) != 31:
        raise ValueError("Browser script inventory is not exactly 31 unique scripts")
    return fixtures


def _cgroup_limits() -> tuple[int | None, int | None]:
    """Read v2 constraints along the current process's ancestor hierarchy."""
    base = Path("/sys/fs/cgroup")
    try:
        relative = next(
            line[3:].lstrip("/")
            for line in Path("/proc/self/cgroup").read_text().splitlines()
            if line.startswith("0::")
        )
    except (OSError, StopIteration):
        return None, None
    leaf = base / relative
    # A container may expose its own cgroup as the filesystem root.
    if not leaf.is_dir():
        leaf = base
    memory, cpus = [], []
    for path in (leaf, *leaf.parents):
        if not path.is_relative_to(base):
            break
        try:
            limit = (path / "memory.max").read_text().strip()
            if limit != "max":
                memory.append(max(0, int(limit) - int((path / "memory.current").read_text())))
        except (OSError, ValueError):
            pass
        try:
            quota, period = (path / "cpu.max").read_text().split()
            if quota != "max":
                cpus.append(max(1, int(quota) // int(period)))
        except (OSError, ValueError, ZeroDivisionError):
            pass
    return min(memory, default=None), min(cpus, default=None)


def capacity(requested: int, *, memory_per_fixture_mib: int, reserve_mib: int) -> dict[str, int]:
    if min(requested, memory_per_fixture_mib) < 1 or reserve_mib < 0:
        raise ValueError("Invalid resource limits")
    available = next(
        int(line.split()[1]) * 1024
        for line in Path("/proc/meminfo").read_text().splitlines()
        if line.startswith("MemAvailable:")
    )
    cgroup_memory, cgroup_cpus = _cgroup_limits()
    if cgroup_memory is not None:
        available = min(available, cgroup_memory)
    cpus = len(os.sched_getaffinity(0))
    if cgroup_cpus is not None:
        cpus = min(cpus, cgroup_cpus)
    memory_slots = max(0, (available // MIB - reserve_mib) // memory_per_fixture_mib)
    return {
        "requested": requested,
        "available_mib": available // MIB,
        "effective_cpus": cpus,
        "memory_slots": memory_slots,
        "memory_per_fixture_mib": memory_per_fixture_mib,
        "reserve_mib": reserve_mib,
        "workers": min(requested, cpus, memory_slots),
    }


def _checked(*command: str) -> None:
    subprocess.run(command, check=True)


def _overlay(lower: Path, upper: Path, work: Path, target: Path) -> None:
    paths = (lower, upper, work, target)
    if any(any(char in str(path) for char in ",:\n\\") for path in paths):
        raise ValueError("Unsupported overlay path")
    _checked(
        "mount",
        "-t",
        "overlay",
        "overlay",
        "-o",
        f"lowerdir={lower},upperdir={upper},workdir={work}",
        str(target),
    )


def _child(task: Path) -> int:
    """PID 1 in a private namespace. Privilege is used only for setup."""
    spec = json.loads((task / "spec.json").read_text())
    repo = Path(spec["repo"])
    cache = Path(spec["uv_cache"])
    browsers = Path(spec["browsers"])
    _checked("mount", "--make-rprivate", "/")
    _checked("ip", "link", "set", "lo", "up")
    links = json.loads(subprocess.check_output(["ip", "-json", "link", "show"]))
    if {link["ifname"] for link in links} != {"lo"}:
        raise RuntimeError("Unexpected network interface in browser fixture")
    if subprocess.check_output(["ip", "route", "show", "default"]).strip():
        raise RuntimeError("Unexpected external default route")
    # The checkout is overlaid at its original absolute path, retaining venv
    # shebangs, editable installs, npm paths and Vite configuration. All writes
    # copy up into the fixture's own upper layer.
    _overlay(repo, task / "upper", task / "work", repo)
    # Keep absolute paths inside warmed uv environments private as well.
    _overlay(cache, task / "uv-upper", task / "uv-work", cache)
    _checked("mount", "--bind", str(task / "tmp"), "/tmp")
    _checked("mount", "-t", "tmpfs", "-o", "mode=1777,size=1G", "tmpfs", "/dev/shm")
    _checked("mount", "--bind", str(browsers), str(browsers))
    _checked("mount", "-o", "remount,bind,ro", str(browsers))
    # The shell and its application/Chromium descendants must never run as root.
    command = [
        "/usr/bin/setpriv",
        "--reuid",
        str(spec["uid"]),
        "--regid",
        str(spec["gid"]),
        "--init-groups",
        "--no-new-privs",
        "/bin/bash",
        "--noprofile",
        "--norc",
        str(task / "fixture.sh"),
    ]
    try:
        result = subprocess.run(
            command, cwd=repo, env=spec["environment"], timeout=spec["timeout"], check=False
        )
        return result.returncode
    except subprocess.TimeoutExpired:
        print("Browser fixture timed out", file=sys.stderr)
        return 124
    # On exit, the PID namespace kills every surviving descendant, including
    # uvicorn/Vite/Chromium processes that escaped the fixture's shell trap.


def _environment(task: Path, browsers: Path, cache: Path) -> dict[str, str]:
    env = {
        key: os.environ[key]
        for key in ("PATH", "LANG", "LC_ALL", "TZ", "LD_LIBRARY_PATH")
        if key in os.environ
    }
    env.update(
        CI="true",
        HOME=str(task / "home"),
        XDG_CACHE_HOME=str(task / "xdg-cache"),
        XDG_CONFIG_HOME=str(task / "xdg-config"),
        XDG_DATA_HOME=str(task / "xdg-data"),
        TMPDIR="/tmp",
        UV_CACHE_DIR=str(cache),
        UV_OFFLINE="1",
        UV_LINK_MODE="copy",
        npm_config_cache=str(task / "npm-cache"),
        npm_config_offline="true",
        PLAYWRIGHT_BROWSERS_PATH=str(browsers),
        SIGMA_CLOUD_AUTH_ENABLED="false",
        SIGMA_T201_INFO="/tmp/sigma-t201-info.json",
        SIGMA_OUTCOME_SCREENSHOT_DIR="/tmp/sigma-outcome-acceptance",
        GITHUB_RUN_ID=os.environ.get("GITHUB_RUN_ID", "local"),
        GITHUB_RUN_ATTEMPT=os.environ.get("GITHUB_RUN_ATTEMPT", "1"),
        GITHUB_STEP_SUMMARY=str(task / "step-summary.md"),
    )
    return env


def _prepare(task: Path, fixture: Fixture, cache: Path, browsers: Path, timeout: int) -> None:
    task.mkdir(mode=0o700)
    for name in (
        "upper",
        "work",
        "uv-upper",
        "uv-work",
        "tmp",
        "home",
        "xdg-cache",
        "xdg-config",
        "xdg-data",
        "npm-cache",
    ):
        (task / name).mkdir(mode=0o700)
    (task / "fixture.sh").write_text(fixture.shell, encoding="utf-8")
    (task / "spec.json").write_text(
        json.dumps(
            {
                "repo": str(ROOT),
                "uv_cache": str(cache),
                "browsers": str(browsers),
                "uid": os.getuid(),
                "gid": os.getgid(),
                "timeout": timeout,
                "environment": _environment(task, browsers, cache),
            }
        ),
        encoding="utf-8",
    )


def _namespace_command(task: Path, timeout: int) -> list[str]:
    return [
        "sudo",
        "-n",
        "timeout",
        "--signal=TERM",
        "--kill-after=10s",
        str(timeout + 60),
        "unshare",
        "--mount",
        "--net",
        "--ipc",
        "--pid",
        "--fork",
        "--kill-child=SIGKILL",
        "--mount-proc",
        sys.executable,
        str(Path(__file__).resolve()),
        "--namespace-child",
        str(task),
    ]


def _collect_evidence(task: Path) -> None:
    # Retain existing workflow evidence paths from the private mounts; no
    # unrelated auth/session/cache contents are copied to the evidence folder.
    patterns = {
        "tmp": (
            "sigma-about-acceptance/**/*",
            "sigma-outcome-acceptance/sigma-increment13-*.png",
            "sigma-t201-recovery.png",
            "sigma-t201-info.json",
            "t201-*.log",
            "project-types-*.log",
            "collaboration-local-accounts.log",
            "research-qa-*.log",
            "t200-*.log",
            "t92-*.log",
            "save-as-*.log",
        ),
        "upper": ("docs/evaluations/research_qa/*.png",),
    }
    for source, globs in patterns.items():
        root = task / source
        for pattern in globs:
            for path in root.glob(pattern):
                if path.is_file() and not path.is_symlink():
                    dest = task / "evidence" / source / path.relative_to(root)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, dest)


def _execute(
    task: Path, fixture: Fixture, cache: Path, browsers: Path, timeout: int
) -> dict[str, Any]:
    _prepare(task, fixture, cache, browsers, timeout)
    start = time.monotonic()
    with (task / "output.log").open("wb") as log:
        try:
            result = subprocess.run(
                _namespace_command(task, timeout), stdout=log, stderr=subprocess.STDOUT, check=False
            )
            returncode = result.returncode
        except OSError as exc:
            log.write(f"Namespace infrastructure failure: {exc}\n".encode())
            returncode = 125
    elapsed = time.monotonic() - start
    _collect_evidence(task)
    # Overlay mounts have disappeared with the namespace. Remove writable
    # layers/caches, keeping only fixture recipe, report, log and named evidence.
    for name in (
        "upper",
        "work",
        "uv-upper",
        "uv-work",
        "tmp",
        "home",
        "xdg-cache",
        "xdg-config",
        "xdg-data",
        "npm-cache",
    ):
        _checked("sudo", "-n", "rm", "-rf", "--", str(task / name))
    return {
        "group": fixture.group,
        "name": fixture.name,
        "scripts": list(fixture.scripts),
        "shell_sha256": hashlib.sha256(fixture.shell.encode()).hexdigest(),
        "returncode": returncode,
        "seconds": elapsed,
        "output": task.name + "/output.log",
    }


def compare(serial: dict[str, Any], parallel: dict[str, Any]) -> dict[str, float]:
    def identity(report: dict[str, Any]) -> list[tuple]:
        if not report["fixtures"] or any(row["returncode"] != 0 for row in report["fixtures"]):
            raise ValueError("Failed or incomplete browser arm")
        expected = EXPECTED[report["group"]]
        actual = tuple(tuple(row["scripts"]) for row in report["fixtures"])
        if actual != expected:
            raise ValueError("Browser arm does not cover the exact original inventory")
        return [
            (row["group"], row["name"], tuple(row["scripts"]), row["shell_sha256"])
            for row in report["fixtures"]
        ]

    if (
        serial["checkout_sha"] != parallel["checkout_sha"]
        or serial["workflow_sha256"] != parallel["workflow_sha256"]
        or serial["group"] != parallel["group"]
        or serial["capacity"]["workers"] != 1
        or parallel["capacity"]["workers"] < 2
        or identity(serial) != identity(parallel)
        or min(serial["wall_seconds"], parallel["wall_seconds"]) <= 0
    ):
        raise ValueError("Browser arms are not comparable")
    return {
        "serial_seconds": serial["wall_seconds"],
        "parallel_seconds": parallel["wall_seconds"],
        "speedup": serial["wall_seconds"] / parallel["wall_seconds"],
    }


# Run two real namespace workers against deliberately identical port/path names.
# The shared ready files form a barrier outside the isolation boundary only in
# this smoke test, so both listeners must coexist rather than run sequentially.
PROBE_NAME = ".sigma-browser-parallel-probe"
PROBE_SHELL = """set -euo pipefail
python - <<'PY'
import os
import socket
import time
from pathlib import Path

task = Path(os.environ["GITHUB_STEP_SUMMARY"]).parent
marker = task.name
paths = [
    Path("/tmp/.sigma-browser-parallel-probe"),
    Path.home() / ".sigma-browser-parallel-probe",
    Path(".sigma-browser-parallel-probe"),
    Path(os.environ["UV_CACHE_DIR"]) / ".sigma-browser-parallel-probe",
    Path(os.environ["XDG_CACHE_HOME"]) / ".sigma-browser-parallel-probe",
]
for path in paths:
    with path.open("x") as file:
        file.write(marker)
with socket.socket() as listener:
    listener.bind(("127.0.0.1", 5173))
    listener.listen()
    (task / "probe-ready").write_text(marker)
    deadline = time.monotonic() + 30
    while len(list(task.parent.glob("fixture-*/probe-ready"))) != 2:
        if time.monotonic() >= deadline:
            raise RuntimeError("Two isolated listeners did not overlap")
        time.sleep(0.05)
    for path in paths:
        assert path.read_text() == marker
    with socket.create_connection(("127.0.0.1", 5173), timeout=5) as client:
        connection, _ = listener.accept()
        with connection:
            connection.sendall(marker.encode())
        assert client.recv(128).decode() == marker
    (task / "probe-checked").write_text(marker)
    while len(list(task.parent.glob("fixture-*/probe-checked"))) != 2:
        if time.monotonic() >= deadline:
            raise RuntimeError("Peer failed isolated path or port check")
        time.sleep(0.05)
print("Concurrent private port/cache/home/checkout/tmp probe passed")
PY
"""


def _run(args: argparse.Namespace) -> int:
    if sys.platform != "linux" or os.getuid() == 0:
        raise RuntimeError("Pilot requires an unprivileged Linux runner with noninteractive sudo")
    if args.timeout < 1:
        raise ValueError("Invalid fixture timeout")
    # Require all isolation primitives. No shared-port or live-network fallback.
    for command in ("sudo", "unshare", "mount", "ip", "setpriv", "timeout", "uv", "git"):
        if shutil.which(command) is None:
            raise RuntimeError(f"Missing browser isolation prerequisite: {command}")
    _checked("sudo", "-n", "true")
    output = args.output.resolve()
    if output.is_relative_to(ROOT) or output.is_relative_to(Path("/tmp")):
        raise ValueError("Output must be outside checkout and /tmp (use RUNNER_TEMP)")
    cache = Path(subprocess.check_output(["uv", "cache", "dir"], text=True).strip()).resolve()
    browsers = Path(
        os.environ.get("PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright"))
    ).resolve()
    if not cache.is_dir() or not browsers.is_dir() or not any(browsers.iterdir()):
        raise RuntimeError("Warm locked uv/Playwright and Chromium caches before the pilot")
    if any(output.is_relative_to(path) for path in (cache, browsers)):
        raise ValueError("Output must not be inside a shared dependency cache")
    checkout = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if subprocess.check_output(
        ["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT, text=True
    ).strip():
        raise RuntimeError("Browser pilot requires a clean tracked checkout")
    workflow = WORKFLOW.read_text(encoding="utf-8")
    all_fixtures = inventory(workflow)
    if args.probe:
        fixtures = [Fixture(0, f"isolation-probe-{index}", (), PROBE_SHELL) for index in range(2)]
        host_markers = [
            Path("/tmp") / PROBE_NAME,
            Path.home() / PROBE_NAME,
            ROOT / PROBE_NAME,
            cache / PROBE_NAME,
        ]
        if any(path.exists() or path.is_symlink() for path in host_markers):
            raise RuntimeError("Existing host probe marker; refusing to overwrite")
    else:
        fixtures = [item for item in all_fixtures if item.group == args.group]
        host_markers = []
    limits = capacity(
        args.workers,
        memory_per_fixture_mib=args.memory_per_fixture_mib,
        reserve_mib=args.reserve_mib,
    )
    limits["workers"] = min(limits["workers"], len(fixtures))
    if not limits["workers"]:
        raise RuntimeError("Insufficient memory for even one isolated browser fixture")
    if args.probe and limits["workers"] < 2:
        raise RuntimeError("Isolation probe requires two memory/CPU-qualified workers")
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=limits["workers"]) as pool:
        futures = [
            pool.submit(
                _execute, output / f"fixture-{index:02}", item, cache, browsers, args.timeout
            )
            for index, item in enumerate(fixtures)
        ]
        # Preserve original inventory order in evidence, not completion order.
        rows = [future.result() for future in futures]
    if any(path.exists() or path.is_symlink() for path in host_markers):
        raise RuntimeError("Isolation probe leaked a host marker; do not run browser pilot")
    report = {
        "schema": 1,
        "probe": args.probe,
        "group": args.group,
        "checkout_sha": checkout,
        "workflow_sha256": hashlib.sha256(workflow.encode()).hexdigest(),
        "capacity": limits,
        "wall_seconds": time.monotonic() - start,
        "fixtures": rows,
    }
    (output / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return int(any(row["returncode"] != 0 for row in rows))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--namespace-child", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--group", type=int, choices=EXPECTED)
    parser.add_argument("--probe", action="store_true", help="Require actual concurrent isolation")
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--memory-per-fixture-mib", type=int, default=1536)
    parser.add_argument("--reserve-mib", type=int, default=1024)
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--compare", nargs=2, type=Path, metavar=("SERIAL", "PARALLEL"))
    args = parser.parse_args()
    if args.namespace_child is not None:
        return _child(args.namespace_child)
    if args.compare:
        serial, parallel = (json.loads(path.read_text()) for path in args.compare)
        print(json.dumps(compare(serial, parallel), indent=2))
        return 0
    if args.output is None or (args.group is None and not args.probe):
        parser.error("--output and either --group or --probe are required")
    if args.probe and args.group is not None:
        parser.error("--probe and --group are mutually exclusive")
    return _run(args)


if __name__ == "__main__":
    sys.exit(main())
