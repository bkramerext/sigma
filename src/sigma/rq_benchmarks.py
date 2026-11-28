"""Explicit, provider-free independent research evaluation and matched comparisons.

Fixture outcomes are not live RQ measurements. The independent reviewer, not
the Supervisor or a research agent, supplies evidence-linked assessments.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from copy import deepcopy
from statistics import mean, stdev
from typing import Any

RUBRIC_VERSION = "rq-independent-v1"
MAX_EVALUATION_BYTES = 2_000_000
KINDS = {"new", "refinement", "correction", "repetition", "administrative", "unknown"}
RIGOR = {"supported", "conditional", "unsupported", "unknown"}
IMPORTANCE = {"material", "local", "minor", "unknown"}
ALIGNMENT = {"objective", "subproblem", "unrelated", "unknown"}


def freeze(state: dict[str, Any]) -> str:
    """Canonical immutable digest; no import, code execution or live fallback."""
    raw = json.dumps(
        state, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def benchmark_projects() -> list[dict[str, Any]]:
    """Small synthetic projects in distinct domains, including held-out cases."""
    cases = (
        (
            "deductive-dev",
            "deductive",
            "development",
            "Prove or refute: the sum of two odd integers is even.",
            ["An odd integer has form 2k+1.", "An even integer has form 2k."],
        ),
        (
            "deductive-holdout",
            "deductive",
            "held_out",
            "Is the converse of divisibility by four implying evenness valid?",
            ["Divisibility means an integer multiple.", "Even means divisible by two."],
        ),
        (
            "empirical-dev",
            "empirical",
            "development",
            "Assess whether a small trial supports a treatment benefit.",
            [
                "Synthetic trial: treated 6/10 improved; control 5/10 improved.",
                "Allocation and blinding are not documented.",
            ],
        ),
        (
            "empirical-holdout",
            "empirical",
            "held_out",
            "Assess whether two fictional studies establish a causal effect.",
            [
                "Study A: exposed group 4/10, other group 2/10.",
                "Study B: matched groups 2/10 each; sample size is small.",
            ],
        ),
        (
            "computational-dev",
            "computational",
            "development",
            "Test the conjecture that n²+n+41 is prime for every nonnegative integer.",
            ["A finite computation can refute, but cannot establish, the universal statement."],
        ),
        (
            "computational-holdout",
            "computational",
            "held_out",
            "Find a counterexample or proof that every positive integer has a prime square.",
            ["A prime has exactly two positive divisors."],
        ),
    )
    projects = []
    for identifier, domain, partition, objective, evidence in cases:
        state = {
            "id": identifier,
            "domain": domain,
            "partition": partition,
            "objective": objective,
            "strategies": [
                {"id": "derive", "approach": "Derive and check the strongest supported result."},
                {
                    "id": "challenge",
                    "approach": "Seek limitations or counterexamples independently.",
                },
            ],
            "starting_evidence": [
                {"id": f"fixture-{index}", "text": text}
                for index, text in enumerate(evidence, start=1)
            ],
            "starting_findings": [],
        }
        projects.append({"state": state, "sha256": freeze(state)})
    return projects


def _assessment(row: Any, evidence: set[str]) -> bool:
    if not isinstance(row, dict):
        return False
    references = row.get("evidence_ids")
    return (
        isinstance(row.get("finding_id"), str)
        and bool(row["finding_id"])
        and row.get("reviewer_kind") in ("human", "independent_evaluator")
        and isinstance(row.get("reviewer_id"), str)
        and bool(row["reviewer_id"].strip())
        and isinstance(row.get("kind"), str)
        and row["kind"] in KINDS
        and isinstance(row.get("rigor"), str)
        and row["rigor"] in RIGOR
        and isinstance(row.get("importance"), str)
        and row["importance"] in IMPORTANCE
        and isinstance(row.get("alignment"), str)
        and row["alignment"] in ALIGNMENT
        and isinstance(row.get("rationale"), str)
        and bool(row["rationale"].strip())
        and isinstance(references, list)
        and all(isinstance(ref, str) and ref in evidence for ref in references)
        and (row.get("rigor") != "supported" or bool(references))
    )


def evaluate(
    assessments: list[dict[str, Any]],
    *,
    finding_ids: set[str],
    evidence_ids: set[str],
    total_tokens: int | None,
) -> dict[str, Any]:
    """A multidimensional review. Conflicting or absent reviews remain unknown."""
    accepted_reviews: list[dict[str, Any]] = []
    selected: dict[str, dict[str, Any]] = {}
    conflicted: set[str] = set()
    for row in assessments:
        if not _assessment(row, evidence_ids) or row["finding_id"] not in finding_ids:
            continue
        row = deepcopy(row)
        accepted_reviews.append(row)
        identifier = row["finding_id"]
        if identifier in selected and row != selected[identifier]:
            conflicted.add(identifier)
        selected[identifier] = row
    for identifier in conflicted:
        selected.pop(identifier, None)
    meaningful = [
        row
        for row in selected.values()
        if row["kind"] in ("new", "refinement", "correction")
        and row["rigor"] == "supported"
        and row["importance"] == "material"
        and row["alignment"] == "objective"
    ]
    complete = bool(finding_ids) and set(selected) == finding_ids
    tokens_known = type(total_tokens) is int and total_tokens >= 0
    rate = (
        len(meaningful) * 100_000 / total_tokens
        if complete and tokens_known and total_tokens is not None and total_tokens > 0
        else None
    )
    return {
        "rubric": RUBRIC_VERSION,
        "finding_ids": sorted(finding_ids),
        "evidence_ids": sorted(evidence_ids),
        "independently_assessed": len(selected),
        "unassessed_or_conflicting": len(finding_ids - set(selected)),
        "dimensions": {
            field: dict(Counter(row[field] for row in selected.values()))
            for field in ("kind", "rigor", "importance", "alignment")
        },
        "material_supported_objective_contributions": len(meaningful),
        "material_supported_contribution_kinds": dict(Counter(row["kind"] for row in meaningful)),
        "contributions_per_100k_tokens": rate,
        "total_tokens": total_tokens if tokens_known else None,
        "evidence": list(selected.values()),
        "review_observations": accepted_reviews,
        "assessment_complete": complete,
        "limitations": "Independent qualitative judgments, not proof or a research objective.",
    }


def validated_evaluation(value: Any) -> dict[str, Any] | None:
    """Require every supplied summary to match recomputed independent observations."""
    if not isinstance(value, dict) or value.get("rubric") != RUBRIC_VERSION:
        return None
    findings, evidence = value.get("finding_ids"), value.get("evidence_ids")
    reviews = value.get("review_observations")
    if (
        not isinstance(findings, list)
        or any(not isinstance(item, str) for item in findings)
        or not isinstance(evidence, list)
        or any(not isinstance(item, str) for item in evidence)
        or not isinstance(reviews, list)
    ):
        return None
    expected = evaluate(
        reviews,
        finding_ids=set(findings),
        evidence_ids=set(evidence),
        total_tokens=value.get("total_tokens"),
    )
    try:
        return expected if freeze(expected) == freeze(value) else None
    except (ValueError, TypeError, RecursionError, UnicodeError):
        return None


def replay_observation(
    frozen: dict[str, Any],
    result: dict[str, Any],
    assessments: list[dict[str, Any]],
    *,
    seed: int,
    controls: dict[str, Any],
    variant_settings: dict[str, Any],
    reviewed_output_sha256: str,
) -> dict[str, Any]:
    """Bind an explicit independent review to an actual saved replay result.

    The caller runs the existing strict production replay and supplies its
    result. This adapter does not simulate the scheduler or invoke providers.
    The caller is responsible for proving offline execution of that replay.
    """
    output = replay_output(result)
    if reviewed_output_sha256 != freeze(output):
        raise ValueError("Independent reviewer output digest does not match the replay result")
    evaluation = evaluate(
        assessments,
        finding_ids=set(output["finding_ids"]),
        evidence_ids=set(output["evidence_ids"]),
        total_tokens=output["reported_total_tokens"],
    )
    return {
        "starting_sha256": freeze(frozen),
        "seed": seed,
        "mode": "offline",
        "controls": deepcopy(controls),
        "variant_settings": deepcopy(variant_settings),
        "output": output,
        "reviewed_output_sha256": reviewed_output_sha256,
        "evaluation": evaluation,
    }


def replay_output(result: dict[str, Any]) -> dict[str, Any]:
    """Freeze saved findings/evidence and canonical usage, not caller-supplied scores."""
    artifacts = result.get("artifacts")
    steps = result.get("steps")
    if not isinstance(artifacts, list) or not isinstance(steps, list):
        raise ValueError("Replay requires saved artifact and attempt inventories")
    findings: dict[str, Any] = {}
    for item in artifacts:
        identifier = item.get("id") if isinstance(item, dict) else None
        if not isinstance(identifier, str) or not identifier or identifier in findings:
            raise ValueError("Replay findings require unique identities")
        findings[identifier] = deepcopy(item)
    evidence = dict(findings)
    for item in steps:
        identifier = item.get("id") if isinstance(item, dict) else None
        if isinstance(identifier, str) and item.get("status") == "completed":
            if identifier in evidence:
                raise ValueError("Ambiguous replay evidence identity")
            # Explicit accepted output, not transport credentials or headers.
            output = item.get("output")
            if output is not None:
                evidence[identifier] = deepcopy(output)
    outcome = result.get("outcome")
    metrics = outcome.get("metrics") if isinstance(outcome, dict) else None
    economics = metrics.get("economics") if isinstance(metrics, dict) else None
    session = economics.get("session") if isinstance(economics, dict) else None

    def total(field: str) -> int | None:
        value = session.get(field) if isinstance(session, dict) else None
        count = value.get("total") if isinstance(value, dict) else None
        return count if type(count) is int and count >= 0 else None

    inp, out = total("input_tokens"), total("output_tokens")
    return {
        "finding_ids": sorted(findings),
        "evidence_ids": sorted(evidence),
        "finding_digests": {key: freeze(value) for key, value in sorted(findings.items())},
        "evidence_digests": {
            key: freeze({"value": value}) for key, value in sorted(evidence.items())
        },
        "reported_total_tokens": inp + out if inp is not None and out is not None else None,
    }


def encode_evaluation(evaluation: dict[str, Any]) -> bytes:
    """Explicit offline export of reviewed evidence; not an automatic public upload."""
    verified = validated_evaluation(evaluation)
    if verified is None:
        raise ValueError("Independent evaluation is inconsistent")
    encoded = json.dumps(
        verified, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    if len(encoded) > MAX_EVALUATION_BYTES:
        raise ValueError("Independent evaluation exceeds the offline export limit")
    return encoded


def decode_evaluation(raw: bytes) -> dict[str, Any]:
    """Bounded passive import; never hydrate an active research session."""
    if len(raw) > MAX_EVALUATION_BYTES:
        raise ValueError("Independent evaluation exceeds the offline export limit")
    verified = validated_evaluation(json.loads(raw))
    if verified is None or encode_evaluation(verified) != raw:
        raise ValueError("Invalid or noncanonical independent evaluation")
    return verified


def compare(
    frozen: dict[str, Any], variant_a: list[dict[str, Any]], variant_b: list[dict[str, Any]]
) -> dict[str, Any]:
    """Compare explicitly supplied, paired offline observations, never invoke agents.

    Each observation is a saved replay/evaluation result from one immutable
    starting state with the same declared controls and seed. Variation is
    reported separately from any claimed architectural effect.
    """
    digest = freeze(frozen)

    def collect(rows: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
        result: dict[int, dict[str, Any]] = {}
        for row in rows:
            seed = row.get("seed")
            if (
                row.get("starting_sha256") != digest
                or row.get("mode") != "offline"
                or type(seed) is not int
                or seed in result
                or not isinstance(row.get("controls"), dict)
                or not isinstance(row.get("variant_settings"), dict)
                or not isinstance(row.get("output"), dict)
                or not isinstance(row.get("evaluation"), dict)
                or row["evaluation"].get("rubric") != RUBRIC_VERSION
            ):
                raise ValueError("Invalid, unpaired or non-offline benchmark observation")
            evaluation = row["evaluation"]
            if row.get("reviewed_output_sha256") != freeze(row["output"]):
                raise ValueError("Independent review output digest mismatch")
            for key in ("finding_ids", "evidence_ids"):
                identifiers = evaluation.get(key)
                if (
                    not isinstance(identifiers, list)
                    or any(not isinstance(item, str) for item in identifiers)
                    or identifiers != row["output"].get(key)
                ):
                    raise ValueError("Independent review is not bound to the saved output IDs")
            verified = validated_evaluation(evaluation)
            if (
                verified is None
                or (
                    "reported_total_tokens" in row["output"]
                    and verified["total_tokens"] != row["output"]["reported_total_tokens"]
                )
            ):
                raise ValueError("Benchmark evaluation does not match independent evidence")
            result[seed] = {**row, "evaluation": verified}
        return result

    a, b = collect(variant_a), collect(variant_b)
    if not a or set(a) != set(b):
        raise ValueError("Both variants require the same nonempty set of seeds")
    first_seed = min(a)
    controls = a[first_seed]["controls"]
    a_settings = a[first_seed]["variant_settings"]
    b_settings = b[first_seed]["variant_settings"]
    differences = []
    pairs = []
    for seed in sorted(a):
        left, right = a[seed], b[seed]
        if left["controls"] != controls or right["controls"] != controls:
            raise ValueError("Benchmark controls must be identical across all pairs")
        if left["variant_settings"] != a_settings or right["variant_settings"] != b_settings:
            raise ValueError("Benchmark arm settings must be identical across all seeds")
        if left["variant_settings"] == right["variant_settings"]:
            raise ValueError("Benchmark variants must identify their differing settings")
        x, y = left["evaluation"], right["evaluation"]
        # Missing assessment evidence means no matched numerical rate.
        first = x.get("contributions_per_100k_tokens")
        second = y.get("contributions_per_100k_tokens")
        delta = None
        if (
            x["assessment_complete"]
            and y["assessment_complete"]
            and type(first) in (int, float)
            and type(second) in (int, float)
            and 0 <= first < float("inf")
            and 0 <= second < float("inf")
        ):
            delta = second - first
            differences.append(delta)
        pairs.append(
            {
                "seed": seed,
                "controls": left["controls"],
                "a_settings": left["variant_settings"],
                "b_settings": right["variant_settings"],
                "a": x,
                "b": y,
                "a_output_sha256": freeze(left["output"]),
                "b_output_sha256": freeze(right["output"]),
                "rate_delta": delta,
            }
        )
    return {
        "starting_sha256": digest,
        "pairs": pairs,
        "matched_pairs": len(pairs),
        "rate_pairs_available": len(differences),
        "mean_rate_delta": mean(differences) if differences else None,
        "sample_rate_delta_stddev": stdev(differences) if len(differences) > 1 else None,
        "claim": "Offline comparison only; no measured live RQ improvement.",
    }


def advisory(windows: list[dict[str, Any]], blockers: list[dict[str, Any]]) -> dict[str, Any]:
    """Flag a review opportunity only; never recommend automatic termination."""
    recent = [validated_evaluation(item) for item in windows[-3:]]
    evaluated = len(recent) == 3 and all(
        item is not None
        and item["assessment_complete"]
        and type(item["total_tokens"]) is int
        and item["total_tokens"] > 0
        for item in recent
    )
    if blockers:
        state = "prerequisite_review"
    elif evaluated and all(
        item is not None and item["material_supported_objective_contributions"] == 0
        for item in recent
    ):
        state = "review_possible_diminishing_returns"
    elif evaluated:
        state = "mixed_or_observed_advancement"
    else:
        state = "insufficient_independent_evidence"
    return {
        "state": state,
        "blockers": blockers,
        "automatic_stop": False,
        "limitations": (
            "A difficult valuable inquiry can have long periods without a resolved result."
        ),
    }
