"""Local, provider-free matched experiment workflow.

No command starts a research Session, dispatches a provider or authenticates
a custodian. Only trusted locally captured admissions/results are accepted.
Use a private directory outside the repository; never commit packets or logs.
"""

from __future__ import annotations

import argparse
import json
import os
from hashlib import sha256
from pathlib import Path
from typing import Any

from sigma import rq_benchmarks as rq
from sigma.rq_architecture_profiles import profiles
from sigma.rq_case_oracles import public_cases
from sigma.rq_matched_comparator import (
    advance_persistent_fixture,
    freeze_comparator,
    replay_comparator,
    scientific_starting_input,
)
from sigma.rq_matched_review import compare_runs, make_packet, ordered_packets
from sigma.rq_matched_runs import VERSION_V2, VERSION_V3, expected_verification_versions, freeze_protocol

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
        stage not in ("pre_stagnation", "blocked")
        or protocol.get("version") not in (VERSION_V2, VERSION_V3)
        or (
            protocol.get("version") == VERSION_V3
            and protocol.get("verification_dependency_version")
            != expected_verification_versions(["paired_control", "combined_deterministic_v2"])
        )
        or protocol.get("iteration_repeat_matching")
        != {"paired_control": None, "combined_deterministic_v2": 1}
        or protocol.get("sha256")
        != rq.freeze({key: value for key, value in protocol.items() if key != "sha256"})
    ):
        raise ValueError("Invalid exploratory protocol")
    blocks = order.get("blocks")
    if not isinstance(blocks, list) or len(blocks) != 8:
        raise ValueError("Incomplete exploratory order")
    snapshots: dict[str, str] = {}
    for label in ("blocked", "pre_stagnation"):
        group = [row for row in blocks if isinstance(row, dict) and row.get("stage") == label]
        if len(group) != 4:
            raise ValueError("Incomplete exploratory stage")
        digest = group[0].get("snapshot_sha256")
        if (
            not isinstance(digest, str)
            or len(digest) != 64
            or any(ch not in "0123456789abcdef" for ch in digest)
            or any(row.get("snapshot_sha256") != digest for row in group)
        ):
            raise ValueError("Invalid historical snapshot digest")
        snapshots[label] = digest
    if len(set(snapshots.values())) != 2 or {row["sha256"] for row in public_cases()}.intersection(
        snapshots.values()
    ):
        raise ValueError("Distinct nonpublic historical snapshots required")

    # Exact pinned YELLOW rq-onp-order-v1 contract. Rebuild the entire order
    # rather than accepting arbitrary rehashed stage/arm arrangements.
    seed = 99620261129

    def rank(*fields: object) -> str:
        return sha256(
            "|".join(str(field) for field in ("rq-trial-order-v1", seed, *fields)).encode()
        ).hexdigest()

    arm_order = ("paired_control", "combined_deterministic_v2")
    canonical: list[dict[str, Any]] = []
    for label, digest in sorted(snapshots.items()):
        first = int(rank("onp", "exploratory", label, digest, "first"), 16) % 2
        for block in range(4):
            index = (first + block) % 2
            canonical.append(
                {
                    "stage": label,
                    "snapshot_sha256": digest,
                    "block": block + 1,
                    "arms": [arm_order[index], arm_order[1 - index]],
                }
            )
    canonical.sort(
        key=lambda row: rank(
            "onp", "exploratory", row["stage"], row["snapshot_sha256"], row["block"]
        )
    )
    expected = {
        "version": "rq-onp-order-v1",
        "phase": "exploratory",
        "seed": seed,
        "blocks": canonical,
        "arm_count": 16,
        "planning_only": True,
        "held_out": False,
        "confirmatory_eligible": False,
    }
    if (
        rq.freeze(expected) != expected_order_sha256
        or order != {**expected, "sha256": expected_order_sha256}
        or protocol["seeds"] != [1, 2, 3, 4]
        or set(protocol["arms"]) != set(arm_order)
        or snapshots[stage] != protocol["starting_state_sha256"]
    ):
        raise ValueError("ONP order differs from canonical frozen stage controls")
    rows = [row for row in canonical if row["stage"] == stage]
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
        if protocol["version"] == VERSION_V3 and protocol.get(
            "verification_dependency_version"
        ) != expected_verification_versions(list(protocol["arms"])):
            raise ValueError("Changed verification dependency configuration")
        return {
            "arm": arm,
            "seed": spec["seed"],
            "environment": protocol["arms"][arm],
            "iteration_repeat_matching": protocol.get("iteration_repeat_matching", {}).get(arm),
            **(
                {"verification_dependency_version": protocol["verification_dependency_version"][arm]}
                if protocol["version"] == VERSION_V3
                and protocol["verification_dependency_version"]
                == expected_verification_versions(list(protocol["arms"]))
                else {}
            ),
            "protocol_sha256": digest,
            "planning_only": True,
        }
    if action == "onp-order":
        return bind_onp_order(
            protocol, _load(spec["order"]), spec["expected_order_sha256"], spec["stage"]
        )
    if action == "review-export":
        envelopes = []
        slots: set[tuple[str, int]] = set()
        run_ids: set[str] = set()
        output_digests: set[str] = set()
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
            slot = (run["arm"], run["seed"])
            if (
                slot in slots
                or run["run_id"] in run_ids
                or run["saved_output_sha256"] in output_digests
            ):
                raise ValueError("Duplicate review trial")
            slots.add(slot)
            run_ids.add(run["run_id"])
            output_digests.add(run["saved_output_sha256"])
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
                **(
                    {
                        "recorded_overhead": _load(row["recorded_overhead"]),
                        "expected_overhead_sha256": row["expected_overhead_sha256"],
                    }
                    if "recorded_overhead" in row or "expected_overhead_sha256" in row
                    else {}
                ),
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
                session_turns=spec.get("session_turns"),
                seed=spec.get("seed"),
            ),
        }
    if action in ("baseline-fixture-step", "baseline-fixture-status"):
        envelope = _load(spec["comparator"])
        admission = _load(spec["admission"])
        plan = envelope["plan"]
        starting_input = scientific_starting_input(admission)
        rebuilt = freeze_comparator(
            protocol,
            digest,
            admission,
            kind="persistent_single_role",
            sample_count=plan["sample_count"],
            starting_input=starting_input,
            session_turns=plan["session_turns"],
            seed=plan["seed"],
        )
        if plan != rebuilt or envelope["starting_input"] != starting_input:
            raise ValueError("Changed persistent baseline registration")
        fixture = _load(spec["fixture"]) if action == "baseline-fixture-step" else None
        request_digest = None
        if action == "baseline-fixture-step":
            if not isinstance(fixture, dict) or not isinstance(fixture.get("request_sha256"), str):
                raise ValueError("Recorded fixture requires the exact request digest")
            request_digest = fixture["request_sha256"]

        def fixture_transport(raw: bytes) -> dict[str, Any]:
            if (
                not isinstance(fixture, dict)
                or fixture.get("request_sha256") != sha256(raw).hexdigest()
            ):
                raise ValueError("Fixture does not match the exact baseline request")
            response = fixture["response"]
            if not isinstance(response, dict):
                raise TypeError("Invalid recorded fixture response")
            return response

        return advance_persistent_fixture(
            plan,
            spec["expected_plan_sha256"],
            starting_input,
            Path(spec["journal"]),
            fixture_transport if action == "baseline-fixture-step" else None,
            expected_request_sha256=request_digest,
        )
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
            "baseline-fixture-step",
            "baseline-fixture-status",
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
