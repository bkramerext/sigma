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
        type(value) in (int, float)
        and math.isfinite(value)
        and value > 0
    )


def complete_normal_plan(report: dict) -> bool:
    plan = report["normal_plan"]
    rows = report["normal_results"]
    return bool(plan) and [(r["index"], r["command"]) for r in rows] == list(enumerate(plan))


def read_shard(archive: Path, repeats: int) -> dict:
    """Reconcile actual arm reports with summary; never promote failed arms."""
    with ZipFile(archive) as z:
        names = z.namelist()
        if len(names) != len(set(names)):
            raise ValueError("duplicate archive members")
        summaries = [n for n in names if PurePosixPath(n).name == "summary.json"]
        if len(summaries) != 1:
            raise ValueError("expected one comparison summary")
        root = PurePosixPath(summaries[0]).parent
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
    return {"eligible": eligible, "rejected": rejected}


def matrix(shards: dict[int, dict]) -> dict:
    """Compare complete uniform and per-shard plans; exclude fixed overhead."""
    missing = sorted(set(range(1, 9)) - shards.keys())
    invalid = sorted(i for i, r in shards.items() if "1-serial" not in r["eligible"])
    if missing or invalid or set(shards) != set(range(1, 9)):
        return {"complete": False, "missing": missing, "invalid_serial": invalid, "uniform": {}}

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
    return {"complete": True, "uniform": uniform, "fastest_per_shard": mixed}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", action="append", required=True, help="SHARD=ZIP")
    parser.add_argument("--repeats", type=int, default=2)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("repeats must be positive")
    shards = {}
    for item in args.artifact:
        shard, archive = item.split("=", 1)
        index = int(shard)
        if index not in range(1, 9) or index in shards:
            parser.error("invalid or duplicate shard")
        shards[index] = read_shard(Path(archive), args.repeats)
    result = matrix(shards)
    print(json.dumps({"shards": shards, "matrix": result}, indent=2))
    return 0 if result["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
