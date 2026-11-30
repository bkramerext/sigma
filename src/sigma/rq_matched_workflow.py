"""Local, provider-free matched experiment workflow.

No command starts a research Session, dispatches a provider or authenticates
a custodian. Only trusted locally captured admissions/results are accepted.
Use a private directory outside the repository; never commit packets or logs.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from sigma import rq_benchmarks as rq
from sigma.rq_architecture_profiles import profiles
from sigma.rq_matched_comparator import (
    freeze_comparator,
    replay_comparator,
    scientific_starting_input,
)
from sigma.rq_matched_review import compare_runs, make_packet, ordered_packets
from sigma.rq_matched_runs import freeze_protocol

MAX_FILE_BYTES = 32 * 1024 * 1024


def _load(path: str) -> Any:
    with Path(path).open("rb") as stream:
        raw = stream.read(MAX_FILE_BYTES + 1)
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError("Private workflow input exceeds the size bound")
    return json.loads(raw)


def _write(path: str, value: Any) -> None:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError("Private workflow output exceeds the size bound")
    # Exclusive create, owner-only permissions; no accidental overwrite.
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(raw)


def bind_onp_order(
    protocol: dict[str, Any], order: dict[str, Any], expected_order_sha256: str, stage: str
) -> dict[str, Any]:
    """Bind an independently registered exploratory order, never authorize execution."""
    if (
        order.get("sha256") != expected_order_sha256
        or rq.freeze({key: value for key, value in order.items() if key != "sha256"})
        != expected_order_sha256
        or order.get("version") != "rq-onp-order-v1"
        or order.get("phase") != "exploratory"
        or order.get("planning_only") is not True
        or order.get("held_out") is not False
        or order.get("confirmatory_eligible") is not False
        or stage not in ("pre_stagnation", "blocked")
    ):
        raise ValueError("Invalid exploratory ONP order")
    blocks = order["blocks"]
    arms = {"paired_control", "combined_deterministic_v2"}
    if (
        not isinstance(blocks, list)
        or len(blocks) != 8
        or order.get("arm_count") != 16
        or {row["stage"] for row in blocks} != {"blocked", "pre_stagnation"}
    ):
        raise ValueError("Incomplete exploratory order")
    snapshots = set()
    for label in ("blocked", "pre_stagnation"):
        group = [row for row in blocks if row["stage"] == label]
        hashes = {row["snapshot_sha256"] for row in group}
        if (
            len(group) != 4
            or {row["block"] for row in group} != {1, 2, 3, 4}
            or len(hashes) != 1
            or any(len(row["arms"]) != 2 or set(row["arms"]) != arms for row in group)
            or sum(row["arms"][0] == "paired_control" for row in group) != 2
        ):
            raise ValueError("Invalid exploratory block or counterbalance")
        snapshots.update(hashes)
    if len(snapshots) != 2:
        raise ValueError("Exploratory stages require distinct snapshots")
    rows = [row for row in blocks if row["stage"] == stage]
    if (
        len(rows) != 4
        or {row["block"] for row in rows} != set(protocol["seeds"])
        or protocol["seeds"] != [1, 2, 3, 4]
        or set(protocol["arms"]) != arms
        or any(
            set(row["arms"]) != arms
            or len(row["arms"]) != 2
            or row["snapshot_sha256"] != protocol["starting_state_sha256"]
            for row in rows
        )
    ):
        raise ValueError("ONP order differs from frozen stage controls")
    body = {
        "protocol_sha256": protocol["sha256"],
        "order_sha256": expected_order_sha256,
        "stage": stage,
        "blocks": rows,
        "planning_only": True,
        "confirmatory_eligible": False,
    }
    return {**body, "sha256": rq.freeze(body)}


def execute(action: str, spec: dict[str, Any]) -> Any:
    """Explicit local JSON operation; every comparison is recomputed."""
    if action == "register":
        return freeze_protocol(
            _load(spec["admission"]),
            case_sha256=spec["case_sha256"],
            starting_state_sha256=spec["starting_state_sha256"],
            access_sha256=spec["access_sha256"],
            arms=spec["arms"],
            seeds=spec["seeds"],
            reviewer_seed=spec["reviewer_seed"],
        )
    protocol = _load(spec["protocol"])
    digest = spec["expected_protocol_sha256"]
    if (
        protocol.get("sha256") != digest
        or rq.freeze({key: value for key, value in protocol.items() if key != "sha256"}) != digest
    ):
        raise ValueError("Changed registered protocol")
    if action == "arm-config":
        arm = spec["arm"]
        if arm not in protocol["arms"] or spec["seed"] not in protocol["seeds"]:
            raise ValueError("Unregistered arm or seed")
        if protocol["arms"][arm] != profiles()[arm].experiment_environment():
            raise ValueError("Changed architecture configuration")
        return {
            "arm": arm,
            "seed": spec["seed"],
            "environment": protocol["arms"][arm],
            "iteration_repeat_matching": protocol.get("iteration_repeat_matching", {}).get(arm),
            "protocol_sha256": digest,
            "planning_only": True,
        }
    if action == "onp-order":
        return bind_onp_order(
            protocol, _load(spec["order"]), spec["expected_order_sha256"], spec["stage"]
        )
    if action == "review-export":
        envelopes = []
        for row in spec["trials"]:
            envelope = _load(row["envelope"])
            run = envelope["private_binding"]["run"]
            rebuilt = make_packet(
                protocol,
                expected_protocol_sha256=digest,
                arm=run["arm"],
                seed=run["seed"],
                admission=_load(row["admission"]),
                result=_load(row["result"]),
            )
            if rebuilt != envelope:
                raise ValueError("Unmatched review packet")
            envelopes.append(rebuilt)
        return ordered_packets(envelopes)
    if action == "packet":
        return make_packet(
            protocol,
            expected_protocol_sha256=digest,
            arm=spec["arm"],
            seed=spec["seed"],
            admission=_load(spec["admission"]),
            result=_load(spec["result"]),
        )
    if action == "compare":
        trials = [
            {
                "envelope": _load(row["envelope"]),
                "admission": _load(row["admission"]),
                "result": _load(row["result"]),
                "assessments": _load(row["assessments"]),
                "reviewer_id": row["reviewer_id"],
                "reviewer_packet_sha256": row["reviewer_packet_sha256"],
            }
            for row in spec["trials"]
        ]
        return compare_runs(
            protocol,
            digest,
            trials,
            case=_load(spec["case"]) if "case" in spec else None,
        )
    if action == "comparator-plan":
        admission = _load(spec["admission"])
        starting_input = scientific_starting_input(admission)
        return {
            "starting_input": starting_input,
            "plan": freeze_comparator(
                protocol,
                digest,
                admission,
                kind=spec["kind"],
                sample_count=spec["sample_count"],
                starting_input=starting_input,
            ),
        }
    if action == "comparator-replay":
        envelope = _load(spec["comparator"])
        if envelope["plan"]["protocol_sha256"] != digest or protocol["sha256"] != digest:
            raise ValueError("Comparator plan differs from registered protocol")
        return replay_comparator(
            envelope["plan"],
            spec["expected_plan_sha256"],
            envelope["starting_input"],
            _load(spec["samples"]),
        )
    raise ValueError("Unknown offline workflow operation")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=(
            "register",
            "arm-config",
            "onp-order",
            "packet",
            "review-export",
            "compare",
            "comparator-plan",
            "comparator-replay",
        ),
    )
    parser.add_argument("--spec", required=True, help="Private local JSON operation specification")
    parser.add_argument("--out", required=True, help="New private local output file")
    args = parser.parse_args(argv)
    try:
        result = execute(args.action, _load(args.spec))
        _write(args.out, result)
    except (KeyError, ValueError, TypeError, OSError):
        # Exception messages could include private material; never print it.
        parser.exit(2, "Offline operation rejected; inspect local inputs and output path.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
