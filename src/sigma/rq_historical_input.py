"""Fail-closed historical scientific-input projection for bounded live preflight.

This is a pure comparison port, not a history importer, source verifier, registry
or dispatch authority. The independent custodian must retain the original full
history and source/access commitments; a compact saved index is not evidence
that the original history was complete. No automatic identity rewriting.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from sigma.research_method_sources import methodology_digest
from sigma.rq_benchmarks import freeze
from sigma.rq_matched_comparator import scientific_starting_input

VERSION = "rq-historical-input-v1"
HISTORY_FIELDS = (
    "prior_session_findings",
    "prior_session_obligations",
    "prior_session_failures",
    "approved_continuations",
    "initial_question_provenance",
)
_ZERO_FIELDS = (
    "prior_session_findings_omitted",
    "prior_session_obligations_omitted",
    "prior_session_failures_omitted",
)
_EMPTY_LIST_FIELDS = (
    "prior_session_findings_omitted_source_ids",
    "prior_session_obligation_omitted_ids",
    "prior_session_failure_omitted_attempt_ids",
)
_EMPTY_DICT_FIELDS = (
    "prior_session_obligation_omitted_by_strategy",
    "prior_session_obligation_omitted_ids_by_strategy",
)
_ACCESS_FLAGS = ("external_acquisition", "external_tools", "external_synthesis")


def _digest(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def _rows(value: Any, id_field: str) -> list[dict[str, Any]]:
    if not isinstance(value, list) or any(
        not isinstance(row, dict) or not isinstance(row.get(id_field), str) or not row[id_field]
        for row in value
    ):
        raise ValueError("Missing or malformed historical row inventory")
    if len({row[id_field] for row in value}) != len(value):
        raise ValueError("Duplicate historical identity")
    return value


def _exact(left: Any, right: Any) -> bool:
    # Canonical JSON comparison distinguishes bool/int and missing/null fields.
    return freeze({"value": left}) == freeze({"value": right})


def freeze_history_projection(
    queued: dict[str, Any],
    *,
    access: dict[str, Any],
    expected_source_sha256: str,
    history_inventory: dict[str, Any],
) -> dict[str, Any]:
    """Match actual predispatch state to independently reviewed complete inputs.

    The inventory must describe the actual original starting rows in their
    exact logical identities and ordering, including continuation provenance.
    The caller must independently audit completeness against the original
    history. This function does not infer missing rows from the queued record.
    """
    if (
        not isinstance(access, dict)
        or set(access)
        not in (
            {"source_sha256", *_ACCESS_FLAGS},
            {"mode", "source_sha256", *_ACCESS_FLAGS},
        )
        or access.get("mode", "bounded_live") != "bounded_live"
        or not _digest(expected_source_sha256)
        or access.get("source_sha256") != expected_source_sha256
        or any(access.get(key) is not False for key in _ACCESS_FLAGS)
    ):
        raise ValueError("Unsupported or mismatched historical source/access commitment")
    starting = scientific_starting_input(queued)
    sources = starting["research_method_sources"]
    compilation = queued.get("reference_compilation")
    if (
        not isinstance(sources, dict)
        or sources.get("sources") != []
        or sources.get("sha256") != methodology_digest(sources)
        or starting["uploaded_project_evidence"] != []
        or queued.get("supplied_evidence_compilation")
        or not isinstance(compilation, dict)
        or compilation.get("status") not in {"disabled", "not_needed"}
        or compilation.get("attempts") != []
    ):
        raise ValueError("External methodology, supplied material or compiler access unsupported")
    if (
        any(type(queued.get(key)) is not int or queued[key] != 0 for key in _ZERO_FIELDS)
        or any(queued.get(key) != [] for key in _EMPTY_LIST_FIELDS)
        or any(queued.get(key) != {} for key in _EMPTY_DICT_FIELDS)
    ):
        raise ValueError("Historical admission omitted rows or has unknown completeness")
    findings = _rows(queued["prior_session_findings"], "id")
    obligations = _rows(queued["prior_session_obligations"], "obligation_id")
    failures = _rows(queued["prior_session_failures"], "attempt_id")
    for finding in findings:
        readiness = finding.get("source_readiness")
        if (
            finding.get("extract_truncated_fields") != []
            or not isinstance(readiness, dict)
            or readiness.get("state")
            not in {
                "withdrawn",
                "model_reviewed_steps",
                "unresolved_steps",
                "narrative_unverified",
            }
        ):
            raise ValueError("Historical finding is incomplete or has unknown extract status")
    for obligation in obligations:
        if obligation.get("text_complete") is not True or any(
            key.endswith("_omitted_count") and (type(value) is not int or value != 0)
            for key, value in obligation.items()
        ):
            raise ValueError("Historical obligation or provenance is incomplete")
    questions = [
        {"strategy_id": row["strategy_id"], "question": row["current_question"]}
        for row in queued["strategy_runs"]
    ]
    if not _exact(queued.get("matched_arm_initial_questions"), questions):
        raise ValueError("Missing or changed frozen initial questions")
    provenance = {
        "primary": queued.get("initial_question_source"),
        "strategies": [
            {"strategy_id": row["strategy_id"], "source": row.get("initial_question_source")}
            for row in queued["strategy_runs"]
        ],
    }
    actual = {
        "prior_session_findings": findings,
        "prior_session_obligations": obligations,
        "prior_session_failures": failures,
        "approved_continuations": queued.get("approved_continuations"),
        "initial_question_provenance": provenance,
    }
    if (
        not isinstance(history_inventory, dict)
        or set(history_inventory) != set(HISTORY_FIELDS)
        or not _exact(history_inventory, actual)
    ):
        raise ValueError("Original historical inventory and queued projection differ")
    # Include the provenance that the legacy comparator input does not bind.
    starting["approved_continuations"] = deepcopy(actual["approved_continuations"])
    starting["initial_question_provenance"] = deepcopy(provenance)
    body = {
        "version": VERSION,
        "starting_input": starting,
        "history_inventory_sha256": freeze(actual),
        "access": deepcopy(access),
        "source_sha256": expected_source_sha256,
        "source_bytes_verified_here": False,
        "dispatch_authorized": False,
    }
    return {**body, "sha256": freeze(body)}


def validate_history_projection(
    queued: dict[str, Any],
    projection: dict[str, Any],
    expected_sha256: str,
    *,
    access: dict[str, Any],
    history_inventory: dict[str, Any],
) -> dict[str, Any]:
    """Rebuild from actual queued capture; compare against independently pinned digest."""
    if (
        not isinstance(projection, dict)
        or not _digest(expected_sha256)
        or projection.get("sha256") != expected_sha256
        or not _digest(projection.get("source_sha256"))
        or freeze({key: value for key, value in projection.items() if key != "sha256"})
        != expected_sha256
    ):
        raise ValueError("Changed historical projection commitment")
    rebuilt = freeze_history_projection(
        queued,
        access=access,
        expected_source_sha256=projection["source_sha256"],
        history_inventory=history_inventory,
    )
    if not _exact(rebuilt, projection):
        raise ValueError("Actual historical scientific inputs differ from frozen projection")
    return deepcopy(rebuilt["starting_input"])
