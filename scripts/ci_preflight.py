"""Fast local preflight using the same pinned tools and lint scope as CI."""

import argparse
import os
import subprocess
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUFF_PATHS = ("src", "tests", "sigma", "deploy", "browser_checks", "scripts", "docs/evaluations")


def run(command: list[str]) -> bool:
    print("+ " + " ".join(command), flush=True)
    try:
        return subprocess.run(command, cwd=ROOT, check=False).returncode == 0
    except OSError as exc:
        print(f"Cannot execute {command[0]}: {exc}", flush=True)
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ruff-only", action="store_true", help="Run lint and format checks only.")
    parser.add_argument(
        "--test",
        action="append",
        default=[],
        metavar="TEST.py",
        help="Run an explicitly selected, already verified offline test entrypoint; repeatable.",
    )
    args = parser.parse_args()
    tests = []
    for name in args.test:
        path = (ROOT / name).resolve()
        if not path.is_relative_to(ROOT / "tests") or path.suffix != ".py" or not path.is_file():
            parser.error(f"Expected an existing Python test under tests/: {name}")
        tests.append(str(path.relative_to(ROOT)))
    if args.ruff_only and tests:
        parser.error("--ruff-only cannot be combined with --test")
    packages = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]
    version = next(p["version"] for p in packages if p["name"] == "ruff")
    prefix = ["uvx", "--from", f"ruff=={version}", "ruff"]
    checks = [
        [*prefix, "check", *RUFF_PATHS],
        [*prefix, "format", "--check", *RUFF_PATHS],
    ]
    if not args.ruff_only:
        checks.append(["uv", "run", "--locked", "pyright"])
        checks.extend(["uv", "run", "--locked", "python", path] for path in tests)
    os.environ["SIGMA_CLOUD_AUTH_ENABLED"] = "false"
    # Evaluate every check even when a previous one fails, for one fix batch.
    results = [run(command) for command in checks]
    print(f"Preflight: {sum(results)}/{len(results)} checks passed.", flush=True)
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
