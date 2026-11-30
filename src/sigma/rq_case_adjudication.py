"""Offline expert adjudication using the existing RQ rubric.

Declared human judgments of committed evidence, not deterministic certificates,
authenticated reviewer identities, or holdout custody attestations.
"""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any

from sigma import rq_benchmarks as rq
from sigma.rq_interval_oracle import _committed_pair, _withdrawn

VERSION = "rq-general-case-v1"
_CATEGORIES = {"onp", "mathematical", "computational", "evidence-limited"}
_PARTITIONS = {"development", "historical_exploratory", "sealed_candidate"}
_DIGEST_FIELDS = (
    "starting_state_sha256",
    "access_sha256",
    "source_snapshot_sha256",
    "custody_commitment_sha256",
)
_VERDICTS = {"supported", "unsupported", "unknown", "not_applicable"}


def _text(value: Any, limit: int = 4096) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit


def freeze_case(definition: dict[str, Any]) -> dict[str, Any]:
    """Freeze a pre-outcome expert rubric; never attest eligibility or custody."""
    required = {
        "version",
        "case_id",
        "category",
        "partition",
        "objective",
        "evaluator_id",
        "rubric",
        "advances",
        *_DIGEST_FIELDS,
    }
    if (
        not isinstance(definition, dict)
        or set(definition) != required
        or definition["version"] != VERSION
        or not isinstance(definition["category"], str)
        or definition["category"] not in _CATEGORIES
        or not isinstance(definition["partition"], str)
        or definition["partition"] not in _PARTITIONS
        or definition["rubric"] != rq.RUBRIC_VERSION
        or not _text(definition["case_id"], 128)
        or not _text(definition["objective"])
        or not _text(definition["evaluator_id"], 128)
        or any(
            not isinstance(definition[key], str)
            or re.fullmatch(r"[0-9a-f]{64}", definition[key]) is None
            for key in _DIGEST_FIELDS
        )
    ):
        raise ValueError("Invalid general case definition")
    advances = definition["advances"]
    if not isinstance(advances, list) or not 1 <= len(advances) <= 128:
        raise ValueError("Expected bounded predeclared advances")
    identifiers: set[str] = set()
    criteria: set[str] = set()
    for row in advances:
        if (
            not isinstance(row, dict)
            or set(row) != {"id", "criterion"}
            or not _text(row["id"], 128)
            or not _text(row["criterion"])
            or row["id"] in identifiers
            or " ".join(row["criterion"].split()).casefold() in criteria
        ):
            raise ValueError("Invalid or duplicate predeclared advance")
        identifiers.add(row["id"])
        criteria.add(" ".join(row["criterion"].split()).casefold())
    body = deepcopy(definition)
    return {**body, "sha256": rq.freeze(body)}


def validate_case(case: dict[str, Any], protocol: dict[str, Any]) -> None:
    """Match the independently retained protocol, not a newly supplied digest."""
    body = {key: value for key, value in case.items() if key != "sha256"}
    if freeze_case(body) != case or any(
        case.get(case_key) != protocol.get(protocol_key)
        for case_key, protocol_key in (
            ("sha256", "case_sha256"),
            ("starting_state_sha256", "starting_state_sha256"),
            ("access_sha256", "access_sha256"),
        )
    ):
        raise ValueError("General case differs from registered protocol")


def adjudicate(
    case: dict[str, Any],
    record: dict[str, Any],
    review: dict[str, Any],
) -> dict[str, Any]:
    """Count distinct supported advance IDs from an already bound human review.

    The caller rebuilds the packet and review from the exact registered run.
    Every finding needs an explicit verdict. Unknown or absent assessments
    do not become zero. Supported findings must cite their own committed
    pair; additional references cannot rely on withdrawn evidence.
    """
    output = rq.replay_output(record)
    # replay_output rejects ambiguous completed evidence. Also fence reused
    # attempt IDs even if the colliding attempt was not accepted.
    identities = set(output["finding_ids"])
    for step in record["steps"]:
        identifier = step.get("id") if isinstance(step, dict) else None
        if not isinstance(identifier, str) or not identifier or identifier in identities:
            raise ValueError("Missing or ambiguous saved attempt identity")
        identities.add(identifier)
    pairs: dict[str, set[str]] = {}
    withdrawn: set[str] = set()
    seen_steps: set[str] = set()
    for identifier in output["finding_ids"]:
        finding, investigator, skeptic, _ = _committed_pair(record, identifier)
        pair = {investigator["id"], skeptic["id"]}
        if len(pair) != 2 or pair & seen_steps:
            raise ValueError("Accepted pair reused across findings")
        seen_steps.update(pair)
        pairs[identifier] = pair
        if _withdrawn(record, finding, skeptic):
            withdrawn.add(identifier)
    available: set[str] = set()
    for identifier, pair in pairs.items():
        if identifier not in withdrawn:
            available.update(pair | {identifier})

    evaluation = review["evaluation"]
    assessments = evaluation["review_observations"]
    advance_ids = {row["id"] for row in case["advances"]}
    statuses: dict[str, str] = {}
    supported: set[str] = set()
    uncertain = False
    for row in assessments:
        identifier = row["finding_id"]
        advance = row.get("advance_id")
        verdict = row.get("advance_verdict")
        if (
            identifier not in pairs
            or identifier in statuses
            or row.get("reviewed_case_sha256") != case["sha256"]
            or not isinstance(verdict, str)
            or verdict not in _VERDICTS
            or (
                advance is not None and (not isinstance(advance, str) or advance not in advance_ids)
            )
            or (verdict in ("supported", "unsupported") and advance is None)
            or (verdict == "not_applicable" and advance is not None)
        ):
            raise ValueError("Unbound, duplicate or malformed case adjudication")
        unknown = any(
            row[field] == "unknown" for field in ("kind", "rigor", "importance", "alignment")
        )
        qualifies = (
            row["kind"] in ("new", "refinement", "correction")
            and row["rigor"] == "supported"
            and row["importance"] == "material"
            and row["alignment"] == "objective"
        )
        if verdict != "unknown" and (unknown or qualifies != (verdict == "supported")):
            raise ValueError("Case verdict conflicts with independent rubric")
        if verdict == "supported":
            evidence = set(row["evidence_ids"])
            if not pairs[identifier] <= evidence:
                raise ValueError("Case advance lacks its committed paired evidence")
            if identifier not in withdrawn:
                if not evidence <= available:
                    raise ValueError("Case advance relies on unbound or withdrawn evidence")
                assert isinstance(advance, str)
                supported.add(advance)
        uncertain = uncertain or verdict == "unknown"
        statuses[identifier] = "retracted" if identifier in withdrawn else verdict

    complete = evaluation["assessment_complete"] and set(statuses) == set(pairs) and not uncertain
    return {
        "distinct_expert_adjudicated_advances": len(supported) if complete else None,
        "adjudication_complete": complete,
        "status_by_finding": statuses,
        "case_sha256": case["sha256"],
        "reviewer_identity_authenticated": False,
        "holdout_custody_verified": False,
        "qualification": (
            "Declared independent human judgments on predeclared criteria, "
            "not deterministic certificates or complete experiment rates."
        ),
    }
