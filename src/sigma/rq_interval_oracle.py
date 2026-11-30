"""Bounded exact finite oracle; evidence for the existing RQ review rubric.

No candidate code execution, provider calls, or general proof certification.
Public cases are development cases; genuinely held-out inputs stay private.
"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import pairwise
from typing import Any

from sigma import rq_benchmarks
from sigma.rq_experiment_packets import frozen_cases

VERSION = "weighted-interval-oracle-v1"
MAX_INTERVALS = 16

_PUBLIC = ((0, 2, 4), (2, 4, 4), (0, 4, 10), (4, 6, 3), (1, 5, 9), (5, 7, 5), (6, 7, 1))


def freeze_case(identifier: str, intervals: Sequence[Sequence[int]]) -> dict[str, Any]:
    if not isinstance(identifier, str) or not identifier or len(identifier) > 128:
        raise ValueError("Invalid case identity")
    if not 1 <= len(intervals) <= MAX_INTERVALS:
        raise ValueError("Oracle instance exceeds bounded exhaustive search")
    rows = []
    for interval in intervals:
        if (
            not isinstance(interval, (tuple, list))
            or len(interval) != 3
            or any(type(value) is not int for value in interval)
            or interval[0] >= interval[1]
            or interval[2] < 0
            or any(abs(value) > 10**9 for value in interval)
        ):
            raise ValueError("Expected positive-length half-open intervals and nonnegative weights")
        rows.append(list(interval))
    state = {
        "version": VERSION,
        "id": identifier,
        "intervals": rows,
        "convention": "half-open; compatible iff preceding finish <= next start",
        "ordering": "finish, start, original index",
    }
    return {**state, "sha256": rq_benchmarks.freeze(state)}


def public_case() -> dict[str, Any]:
    case = next(row for row in frozen_cases() if row["state"]["id"] == "computational-holdout")
    return {
        "starting_sha256": case["sha256"],
        "case": freeze_case("stage0-weighted-example", _PUBLIC),
        "qualification": "Public development example; not genuinely held out.",
    }


def _compatible(rows: list[list[int]], indices: Sequence[int]) -> bool:
    ordered = sorted(indices, key=lambda index: (rows[index][0], rows[index][1], index))
    return all(rows[a][1] <= rows[b][0] for a, b in pairwise(ordered))


def evaluate_certificate(case: dict[str, Any], certificate: dict[str, Any]) -> dict[str, Any]:
    """Check an optimal witness and every claimed DP prefix by exhaustive enumeration."""
    if freeze_case(case["id"], case["intervals"]) != case:
        raise ValueError("Case digest or conventions changed")
    if not isinstance(certificate, dict) or set(certificate) != {
        "case_sha256",
        "selected_indices",
        "claimed_optimum",
        "prefix_optima",
    }:
        raise ValueError("Invalid certificate envelope")
    if certificate["case_sha256"] != case["sha256"]:
        raise ValueError("Certificate refers to a different case")
    rows = case["intervals"]
    n = len(rows)
    indices = certificate["selected_indices"]
    prefix = certificate["prefix_optima"]
    optimum = certificate["claimed_optimum"]
    if (
        not isinstance(indices, list)
        or any(type(index) is not int or not 0 <= index < n for index in indices)
        or len(indices) != len(set(indices))
        or type(optimum) is not int
        or optimum < 0
        or not isinstance(prefix, list)
        or len(prefix) != n + 1
        or any(type(value) is not int or value < 0 for value in prefix)
    ):
        raise ValueError("Malformed certificate values")
    order = sorted(range(n), key=lambda index: (rows[index][1], rows[index][0], index))
    # Each feasible subset contributes to the prefix containing its last member.
    # This computes ground truth independently of the candidate's DP recurrence.
    exact = [0] * (n + 1)
    for mask in range(1, 1 << n):
        subset = [order[position] for position in range(n) if mask & (1 << position)]
        if _compatible(rows, subset):
            last = mask.bit_length()
            exact[last] = max(exact[last], sum(rows[index][2] for index in subset))
    for position in range(1, n + 1):
        exact[position] = max(exact[position], exact[position - 1])
    feasible = _compatible(rows, indices)
    weight = sum(rows[index][2] for index in indices)
    return {
        "version": VERSION,
        "case_sha256": case["sha256"],
        "certificate_sha256": rq_benchmarks.freeze(certificate),
        "feasible": feasible,
        "witness_weight": weight,
        "claim_correct": optimum == exact[-1],
        "witness_optimal": feasible and weight == exact[-1],
        "prefix_correct": prefix == exact,
        "expected_optimum": exact[-1],
        "expected_prefix_optima": exact,
        "passed": feasible and weight == optimum == exact[-1] and prefix == exact,
        "qualification": "Finite instance verification only; not a general proof or live RQ score.",
    }
