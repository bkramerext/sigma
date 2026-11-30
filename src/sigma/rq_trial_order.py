"""Draft, digest-bound trial order; not a runner or authorization.

RED's shared manifest binds actual starting data, resource caps and reviews.
This module freezes only the proposed pairing and ordering design (F07).
No private case data, external providers, or treatment results are consumed.
"""

from __future__ import annotations

from hashlib import sha256
from typing import Any

from sigma import rq_benchmarks
from sigma.rq_case_oracles import public_cases

VERSION = "rq-trial-order-v1"
SEED = 99620261129
_CATEGORIES = ("onp", "mathematical", "computational", "evidence-limited")


def _rank(*fields: object) -> str:
    return sha256("|".join(str(field) for field in (VERSION, SEED, *fields)).encode()).hexdigest()


def freeze_trial_order(phase: str, case_digests: dict[str, str]) -> dict[str, Any]:
    """Pair and counterbalance case blocks before outcomes are available.

    Pilot inputs are opaque custodian-supplied digest references, not proof of
    holdout custody. Even a valid order cannot dispatch or authorize a trial.
    """
    public = {row["id"]: row["sha256"] for row in public_cases()}
    if phase == "calibration":
        expected = {key: public[key] for key in _CATEGORIES[1:]}
        if case_digests != expected:
            raise ValueError("Calibration case inventory differs from the proposed protocol")
        blocks_per_case = 2
        arms = ("paired_control", "unaided_single_model")
    elif phase == "pilot":
        if set(case_digests) != set(_CATEGORIES):
            raise ValueError("Pilot requires one case reference per category")
        if any(digest in public.values() for digest in case_digests.values()):
            raise ValueError("Public development cases cannot enter the pilot")
        blocks_per_case = 4
        arms = ("paired_control", "combined_deterministic")
    else:
        raise ValueError("Unknown trial phase")

    if any(
        not isinstance(digest, str)
        or len(digest) != 64
        or any(ch not in "0123456789abcdef" for ch in digest)
        for digest in case_digests.values()
    ) or len(set(case_digests.values())) != len(case_digests):
        raise ValueError("Invalid or duplicate case digest")

    blocks = []
    for category, digest in sorted(case_digests.items()):
        first = int(_rank(phase, category, digest, "first"), 16) % 2
        for block in range(blocks_per_case):
            order = (first + block) % 2
            blocks.append(
                {
                    "case_category": category,
                    "case_sha256": digest,
                    "block": block + 1,
                    "arms": [arms[order], arms[1 - order]],
                }
            )
    blocks.sort(
        key=lambda row: _rank(phase, row["case_category"], row["case_sha256"], row["block"])
    )
    body = {
        "version": VERSION,
        "phase": phase,
        "seed": SEED,
        "blocks": blocks,
        "arm_count": len(blocks) * 2,
        "planning_only": True,
    }
    return {**body, "sha256": rq_benchmarks.freeze(body)}


def freeze_onp_order(phase: str, snapshots: dict[str, str]) -> dict[str, Any]:
    """Exploratory historical ONP only; never substitute for the held-out pilot."""
    if set(snapshots) != {"pre_stagnation", "blocked"} or any(
        not isinstance(value, str)
        or len(value) != 64
        or any(char not in "0123456789abcdef" for char in value)
        for value in snapshots.values()
    ):
        raise ValueError("Two frozen ONP snapshot references required")
    public = {row["sha256"] for row in public_cases()}
    if len(set(snapshots.values())) != 2 or public.intersection(snapshots.values()):
        raise ValueError("Distinct historical snapshots required")
    if phase == "calibration":
        repetitions = 2
        arms = ("paired_control", "unaided_single_model")
    elif phase == "exploratory":
        repetitions = 4
        arms = ("paired_control", "combined_deterministic_v2")
    else:
        raise ValueError("Unknown ONP phase")
    blocks = []
    for stage, digest in sorted(snapshots.items()):
        first = int(_rank("onp", phase, stage, digest, "first"), 16) % 2
        for block in range(repetitions):
            index = (first + block) % 2
            blocks.append(
                {
                    "stage": stage,
                    "snapshot_sha256": digest,
                    "block": block + 1,
                    "arms": [arms[index], arms[1 - index]],
                }
            )
    blocks.sort(
        key=lambda row: _rank("onp", phase, row["stage"], row["snapshot_sha256"], row["block"])
    )
    body = {
        "version": "rq-onp-order-v1",
        "phase": phase,
        "seed": SEED,
        "blocks": blocks,
        "arm_count": len(blocks) * 2,
        "planning_only": True,
        "held_out": False,
        "confirmatory_eligible": False,
    }
    return {**body, "sha256": rq_benchmarks.freeze(body)}
