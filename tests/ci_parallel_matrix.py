"""Summarize paired core-pilot reports without accepting incomplete evidence."""

from __future__ import annotations

import argparse
import json
import math
import statistics
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

from ci_parallel_benchmark import signature, successful


def positive(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value > 0
    )


def complete_normal_plan(report: dict) -> bool:
    plan = report["normal_plan"]
    rows = report["normal_results"]
    return bool(plan) and [(r["index"], r["command"]) for r in rows] == list(enumerate(plan))


def read_shard(archive: Path, repeats: int, *, allow_legacy: bool = False) -> dict:
    """Reconcile actual arm reports with summary; never promote failed arms."""
    with ZipFile(archive) as z:
        names = z.namelist()
        if len(names) != len(set(names)):
            raise ValueError("duplicate archive members")
        summaries = [n for n in names if PurePosixPath(n).name == "summary.json"]
        if len(summaries) != 1:
            raise ValueError("expected one comparison summary")
        root = PurePosixPath(summaries[0]).parent
        identity_path = str(root / "identity.json")
        identity = json.loads(z.read(identity_path)) if identity_path in names else None
        if identity is None and not allow_legacy:
            raise ValueError("missing run identity; verify legacy artifact provenance explicitly")
        if identity is not None:
            if set(identity) != {"head_sha", "checkout_sha", "run_id", "attempt", "shard"}:
                raise ValueError("incomplete run identity")
            for key in ("head_sha", "checkout_sha"):
                value = identity[key]
                if (
                    not isinstance(value, str)
                    or len(value) != 40
                    or any(ch not in "0123456789abcdef" for ch in value)
                ):
                    raise ValueError("invalid commit identity")
            for key in ("run_id", "attempt"):
                if type(identity[key]) is not int or identity[key] < 1:
                    raise ValueError("invalid run identity")
            if type(identity["shard"]) is not int or identity["shard"] not in range(1, 9):
                raise ValueError("invalid shard identity")
        summary = json.loads(z.read(summaries[0]))
        if not summary or "1-serial" not in summary:
            raise ValueError("missing serial arm")
        reports = {}
        for name in names:
            path = PurePosixPath(name)
            if path.name != "report.json" or path.parent.parent != root:
                continue
            label = path.parent.name
            if not label.startswith("repeat-"):
                raise ValueError("unrecognized arm report")
            _, repeat, arm = label.split("-", 2)
            key = int(repeat), arm
            if key in reports:
                raise ValueError("duplicate arm report")
            reports[key] = json.loads(z.read(name))
    expected = {(repeat, arm) for repeat in range(repeats) for arm in summary}
    if reports.keys() != expected:
        raise ValueError("missing or extra arm reports")
    base = reports[0, "1-serial"]
    reference = signature(base) if successful(base) and complete_normal_plan(base) else None
    eligible = {}
    rejected = {}
    for arm, row in summary.items():
        workers_text, mode = arm.split("-", 1)
        workers = int(workers_text)
        if workers < 1 or mode not in ("serial", "split") or (mode == "serial" and workers != 1):
            raise ValueError("invalid arm label")
        samples = []
        cpu = []
        rss = []
        for repeat in range(repeats):
            report = reports[repeat, arm]
            if report["workers"] != workers or report["split"] is not (mode == "split"):
                raise ValueError("arm identity mismatch")
            duration = report["wall_seconds"]
            if (
                reference is None
                or not successful(report)
                or not complete_normal_plan(report)
                or signature(report) != reference
                or not positive(duration)
            ):
                continue
            samples.append(duration)
            cpu.append(report.get("reaped_child_cpu_seconds"))
            rss.append(report.get("sampled_peak_tree_rss_bytes"))
        if (
            row.get("eligible") is not True
            or row.get("failed_repeats") != []
            or len(samples) != repeats
            or row.get("samples") != samples
            or row.get("median") != statistics.median(samples)
        ):
            rejected[arm] = "failed, incomplete, inequivalent or inconsistent reports"
            continue
        eligible[arm] = {
            "workers": workers,
            "median_seconds": statistics.median(samples),
            "samples": samples,
            "median_child_cpu_seconds": statistics.median(cpu) if all(map(positive, cpu)) else None,
            "max_sampled_tree_rss_bytes": max(rss) if all(map(positive, rss)) else None,
        }
    return {"identity": identity, "eligible": eligible, "rejected": rejected}


def matrix(shards: dict[int, dict]) -> dict:
    """Compare complete uniform and per-shard plans; exclude fixed overhead."""
    identities = [r["identity"] for r in shards.values()]
    if any(row is not None for row in identities):
        if any(row is None for row in identities):
            raise ValueError("cannot mix legacy and identified artifacts")
        runs = {
            (row["head_sha"], row["checkout_sha"], row["run_id"], row["attempt"])
            for row in identities
        }
        if len(runs) != 1 or any(r["identity"]["shard"] != i for i, r in shards.items()):
            raise ValueError("artifacts are not from the same run and assigned shards")
    provenance_verified = bool(identities) and all(row is not None for row in identities)
    missing = sorted(set(range(1, 9)) - shards.keys())
    invalid = sorted(i for i, r in shards.items() if "1-serial" not in r["eligible"])
    if missing or invalid or set(shards) != set(range(1, 9)):
        return {
            "complete": False,
            "provenance_verified": provenance_verified,
            "missing": missing,
            "invalid_serial": invalid,
            "uniform": {},
        }

    def aggregate(selection: dict[int, str]) -> dict:
        selected = [shards[i]["eligible"][arm] for i, arm in sorted(selection.items())]
        durations = [r["median_seconds"] for r in selected]
        cpu = [r["median_child_cpu_seconds"] for r in selected]
        rss = [r["max_sampled_tree_rss_bytes"] for r in selected]
        return {
            "selection": selection,
            "critical_path_seconds": max(durations),
            "sum_shard_seconds": sum(durations),
            "sum_median_child_cpu_seconds": sum(cpu) if all(map(positive, cpu)) else None,
            "max_sampled_tree_rss_bytes": max(rss) if all(map(positive, rss)) else None,
        }

    common = set.intersection(*(set(r["eligible"]) for r in shards.values()))
    uniform = {arm: aggregate(dict.fromkeys(shards, arm)) for arm in sorted(common)}
    fastest = {
        i: min(
            r["eligible"],
            key=lambda arm: (r["eligible"][arm]["median_seconds"], r["eligible"][arm]["workers"]),
        )
        for i, r in shards.items()
    }
    # This is an optimistic per-shard choice, not a release decision.
    mixed = aggregate(fastest)
    baseline = uniform["1-serial"]["critical_path_seconds"]
    for row in [*uniform.values(), mixed]:
        row["critical_path_reduction"] = 1 - row["critical_path_seconds"] / baseline
    return {
        "complete": True,
        "provenance_verified": provenance_verified,
        "uniform": uniform,
        "fastest_per_shard": mixed,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", action="append", required=True, help="SHARD=ZIP")
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument(
        "--allow-legacy",
        action="store_true",
        help="allow older artifacts only after externally verifying same-run provenance",
    )
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("repeats must be positive")
    shards = {}
    for item in args.artifact:
        shard, archive = item.split("=", 1)
        index = int(shard)
        if index not in range(1, 9) or index in shards:
            parser.error("invalid or duplicate shard")
        shards[index] = read_shard(Path(archive), args.repeats, allow_legacy=args.allow_legacy)
    result = matrix(shards)
    print(json.dumps({"shards": shards, "matrix": result}, indent=2))
    return 0 if result["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
