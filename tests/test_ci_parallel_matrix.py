"""Synthetic matrix-selection controls; no provider or runner dependency."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from ci_parallel_matrix import matrix, read_shard


def check_matrix() -> None:
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "fixture.zip"

        def write_archive(fail: bool = False, missing: bool = False) -> None:
            summary = {}
            with ZipFile(path, "w") as z:
                for label, workers, seconds in (("1-serial", 1, 10), ("4-split", 4, 6)):
                    failed = fail and workers == 4
                    summary[label] = {
                        "eligible": not failed,
                        "failed_repeats": [0, 1] if failed else [],
                        "median": None if failed else seconds,
                        "samples": [] if failed else [seconds, seconds],
                    }
                    for repeat in range(2):
                        if missing and repeat == 1 and workers == 4:
                            continue
                        report = {
                            "normal_plan": [["test"]],
                            "normal_results": [
                                {"index": 0, "command": ["test"], "code": int(failed)}
                            ],
                            "skipped": [],
                            "mandatory": [],
                            "workers": workers,
                            "split": workers != 1,
                            "wall_seconds": seconds,
                            "reaped_child_cpu_seconds": 9,
                        }
                        z.writestr(
                            f"root/repeat-{repeat:02d}-{label}/report.json", json.dumps(report)
                        )
                z.writestr("root/summary.json", json.dumps(summary))

        write_archive()
        try:
            read_shard(path, 2)
        except ValueError:
            pass
        else:
            raise AssertionError("unidentified archive accepted by default")
        valid = read_shard(path, 2, allow_legacy=True)
        assert valid["eligible"]["4-split"]["median_seconds"] == 6
        assert valid["eligible"]["4-split"]["max_sampled_tree_rss_bytes"] is None
        assert not matrix({1: valid})["complete"]
        full = matrix(dict.fromkeys(range(1, 9), valid))
        assert full["complete"]
        assert not full["provenance_verified"]
        identified = {
            i: {
                **valid,
                "identity": {
                    "head_sha": "a" * 40,
                    "checkout_sha": "b" * 40,
                    "run_id": 1,
                    "attempt": 1,
                    "shard": i,
                },
            }
            for i in range(1, 9)
        }
        assert matrix(identified)["provenance_verified"]
        identified[8]["identity"]["run_id"] = 2
        try:
            matrix(identified)
        except ValueError:
            pass
        else:
            raise AssertionError("mixed workflow runs accepted")
        assert full["uniform"]["4-split"]["critical_path_seconds"] == 6
        assert full["uniform"]["4-split"]["sum_shard_seconds"] == 48
        assert abs(full["uniform"]["4-split"]["critical_path_reduction"] - 0.4) < 1e-9
        write_archive(fail=True)
        rejected = read_shard(path, 2, allow_legacy=True)
        assert "4-split" not in rejected["eligible"]
        assert "4-split" in rejected["rejected"]
        mixed = dict.fromkeys(range(1, 9), valid)
        mixed[5] = rejected
        constrained = matrix(mixed)
        assert "4-split" not in constrained["uniform"]
        assert constrained["fastest_per_shard"]["critical_path_seconds"] == 10
        write_archive(missing=True)
        try:
            read_shard(path, 2, allow_legacy=True)
        except ValueError:
            pass
        else:
            raise AssertionError("incomplete archive accepted")


if __name__ == "__main__":
    check_matrix()
    print("PASS matrix evidence selection and failure controls")
