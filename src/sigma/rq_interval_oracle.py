"""Bounded exact finite oracle; evidence for the existing RQ review rubric.

No candidate code execution, provider calls, or general proof certification.
Public cases are development cases; genuinely held-out inputs stay private.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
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


CERTIFICATE_PREFIX = "Weighted interval certificate: "
MAX_CERTIFICATE_BYTES = 8192


def _committed_pair(
    record: dict[str, Any], finding_id: str
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], str]:
    from sigma.research_iteration import CONTRACT_VERSION

    findings = [row for row in record["artifacts"] if row["id"] == finding_id]
    if len(findings) != 1:
        raise ValueError("Missing or ambiguous finding identity")
    finding = findings[0]
    checkpoint = finding.get("iteration_checkpoint")
    if (
        not isinstance(checkpoint, dict)
        or checkpoint.get("contract_version") != CONTRACT_VERSION
        or finding.get("session_id") != record.get("id")
        or finding.get("project_id") != record.get("project_id")
        or finding.get("strategy_id") not in record.get("strategy_ids", [])
        or type(finding.get("strategy_cycle")) is not int
        or finding["strategy_cycle"] < 1
    ):
        raise ValueError("Finding is not a scoped committed paired result")
    pair = [
        step
        for step in record["steps"]
        if isinstance(step, dict)
        and step.get("status") == "completed"
        and step.get("strategy_id") == finding["strategy_id"]
        and step.get("cycle") == finding["strategy_cycle"]
        and step.get("role") in {"investigator", "skeptic"}
    ]
    if [step["role"] for step in pair] != ["investigator", "skeptic"] or [
        step["id"] for step in pair
    ] != [checkpoint.get("investigator_step_id"), checkpoint.get("skeptic_step_id")]:
        raise ValueError("Finding does not identify one ordered accepted pair")
    investigator, skeptic = pair
    role_output = investigator.get("output")
    saved_output = finding.get("investigator_output")
    if not isinstance(role_output, dict) or not isinstance(saved_output, dict):
        raise TypeError("Accepted Investigator evidence is missing")
    review_output = skeptic.get("output")
    saved_review = finding.get("skeptic_output")
    if not isinstance(review_output, dict) or not isinstance(saved_review, dict):
        raise TypeError("Accepted Skeptic evidence is missing")
    # The production coordinator reconciles these process fields after the
    # accepted step is saved. Compare original values where it retains them.
    reconciled = {
        "assessment": "model_assessment",
        "stop_reason": "model_stop_reason",
        "remaining_obligations": "model_remaining_obligations",
    }
    for key in review_output.keys() | saved_review.keys() | reconciled.keys():
        if key.startswith("coordinator_") or key in reconciled.values() or key == "next_question":
            continue
        original = reconciled.get(key, key)
        actual = saved_review.get(original, saved_review.get(key))
        if review_output.get(key) != actual:
            raise ValueError("Committed Skeptic scientific fields differ from accepted evidence")
    if role_output != saved_output:
        raise ValueError("Committed Investigator fields differ from accepted evidence")
    claim = role_output.get("claim")
    if (
        not isinstance(claim, str)
        or claim != saved_output.get("claim")
        or claim != finding.get("claim_or_question")
    ):
        raise ValueError("Certificate claim differs from accepted evidence")
    return finding, investigator, skeptic, claim


def _retraction_ids(review: dict[str, Any]) -> list[str]:
    identifiers = review.get("retracted_cross_strategy_source_artifact_ids", [])
    if (
        not isinstance(identifiers, list)
        or any(not isinstance(identifier, str) or not identifier for identifier in identifiers)
        or len(set(identifiers)) != len(identifiers)
    ):
        raise ValueError("Malformed saved retraction references")
    return identifiers


def _withdrawn(record: dict[str, Any], finding: dict[str, Any], skeptic: dict[str, Any]) -> bool:
    # The provider validator restricts retractions to earlier own-strategy
    # evidence (research_sessions._validate_role_output). Verify that scope
    # and the committed pair here as well; no foreign or uncommitted verdict.
    identifier = finding["id"]
    sources = set()
    for row in record["artifacts"]:
        review = row.get("skeptic_output")
        mentions = isinstance(review, dict) and identifier in _retraction_ids(review)
        later_own = (
            row.get("strategy_id") == finding["strategy_id"]
            and type(row.get("strategy_cycle")) is int
            and row["strategy_cycle"] > finding["strategy_cycle"]
        )
        if mentions or later_own:
            source, _, accepted, _ = _committed_pair(record, row["id"])
            if identifier not in _retraction_ids(accepted["output"]):
                continue
            if (
                not mentions
                or source["strategy_id"] != finding["strategy_id"]
                or source["strategy_cycle"] <= finding["strategy_cycle"]
                or type(source.get("sequence")) is not int
                or type(finding.get("sequence")) is not int
                or source["sequence"] <= finding["sequence"]
            ):
                raise ValueError("Retraction is not an accepted later own-strategy finding")
            sources.add(row["id"])
    backlinks = finding.get("retracted_by_artifact_ids", [])
    if (
        not isinstance(backlinks, list)
        or any(not isinstance(item, str) for item in backlinks)
        or not set(backlinks) <= sources
    ):
        raise ValueError("Unbound saved retraction backlink")
    raw = skeptic["output"]
    decision = finding.get("coordinator_decision")
    if decision == "stop_retracted_claim" and (
        finding["iteration_checkpoint"].get("decision") != decision
        or raw.get("stop_reason") != "claim_retracted"
    ):
        raise ValueError("Unbound retraction stop decision")
    return (
        bool(sources)
        or raw.get("objective_retracted") is True
        or decision == "stop_retracted_claim"
    )


def assess_committed_certificate(
    case: dict[str, Any],
    record: dict[str, Any],
    finding_id: str,
    *,
    prefix: str,
    version: str,
    validate_case: Callable[[dict[str, Any]], None],
    evaluate: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]],
) -> dict[str, Any]:
    """Evaluate only an explicitly encoded certificate in committed role evidence.

    This is a passive binding to saved output, not authentication of a run or
    evidence that its initial project matched the benchmark manifest. Missing
    certificates are unknown; invalid certificates do not earn an advance.
    """
    output = rq_benchmarks.replay_output(record)
    finding, investigator, skeptic, claim = _committed_pair(record, finding_id)
    validate_case(case)
    envelope = {
        "version": version,
        "case_sha256": case["sha256"],
        "finding_id": finding_id,
        "investigator_step_id": investigator["id"],
        "skeptic_step_id": skeptic["id"],
        "reviewed_output_sha256": rq_benchmarks.freeze(output),
        "qualification": "Finite certificate check only; independent scientific review required.",
    }
    if _withdrawn(record, finding, skeptic):
        return {**envelope, "status": "retracted", "verification": None}
    if not claim.startswith(prefix):
        return {**envelope, "status": "not_supplied", "verification": None}
    raw = claim[len(prefix) :]
    if len(raw.encode("utf-8")) > MAX_CERTIFICATE_BYTES:
        return {**envelope, "status": "invalid_certificate", "verification": None}
    try:
        certificate = json.loads(raw)
        verification = evaluate(case, certificate)
    except (ValueError, TypeError, KeyError, RecursionError):
        return {**envelope, "status": "invalid_certificate", "verification": None}
    return {
        **envelope,
        "status": "passed" if verification["passed"] else "failed",
        "verification": verification,
    }


def _validate_case(case: dict[str, Any]) -> None:
    if freeze_case(case["id"], case["intervals"]) != case:
        raise ValueError("Case digest or conventions changed")


def assess_saved_finding(
    case: dict[str, Any], record: dict[str, Any], finding_id: str
) -> dict[str, Any]:
    return assess_committed_certificate(
        case,
        record,
        finding_id,
        prefix=CERTIFICATE_PREFIX,
        version=VERSION,
        validate_case=_validate_case,
        evaluate=evaluate_certificate,
    )
