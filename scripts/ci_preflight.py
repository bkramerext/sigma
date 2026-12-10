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
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--ruff-only", action="store_true", help="Run lint and format checks only.")
    modes.add_argument(
        "--inventory-only", action="store_true", help="Run the exact workflow inventory guard only."
    )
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
    if (args.ruff_only or args.inventory_only) and tests:
        parser.error("--test requires the complete preflight")
    os.environ["SIGMA_CLOUD_AUTH_ENABLED"] = "false"
    os.environ.pop("SIGMA_CLOUD_BOOTSTRAP_ADMIN_EMAIL", None)
    inventory = ["python3", "tests/ci_rebalance_inventory.py"]
    if args.inventory_only:
        return 0 if run(inventory) else 1
    packages = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]
    version = next(p["version"] for p in packages if p["name"] == "ruff")
    prefix = ["uvx", "--from", f"ruff=={version}", "ruff"]
    checks = [
        [*prefix, "check", *RUFF_PATHS],
        [*prefix, "format", "--check", *RUFF_PATHS],
    ]
    if not args.ruff_only:
        checks.insert(0, inventory)
        checks.append(["uv", "run", "--locked", "pyright"])
        checks.extend(["uv", "run", "--locked", "python", path] for path in tests)
    # Evaluate every check even when a previous one fails, for one fix batch.
    results = [run(command) for command in checks]
    print(f"Preflight: {sum(results)}/{len(results)} checks passed.", flush=True)
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
