"""Source-linked, read-only continuity over accepted research artifacts.

These are conservative comparisons of recorded content, not measurements of
truth, novelty, or research quality. Original records remain authoritative.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

Entry = tuple[Mapping[str, Any], Mapping[str, Any], Mapping[str, Any]]

MAX_PROJECTION_ROWS = 48
MAX_PROJECTION_BYTES = 96_000
MAX_DESIRED_REPORTS = 8
MAX_AUDITED_COVERAGE_REPORTS = 128
MAX_COMPARISON_ENTRIES = 512


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _rows(value: Any) -> list[dict[str, Any]]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _texts(value: Any) -> list[str]:
    return (
        [row for row in value if isinstance(row, str) and row.strip()]
        if isinstance(value, list)
        else []
    )


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _digest(value: Any) -> str:
    data = json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(data.encode("ascii")).hexdigest()


def _argument(artifact: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows = _rows(artifact.get("reasoning_steps"))
    return [
        {key: value for key, value in row.items() if key != "research_artifact_id"} for row in rows
    ]


def _signature(artifact: Mapping[str, Any]) -> dict[str, Any]:
    review = _object(artifact.get("objective_review"))
    skeptic = _object(artifact.get("skeptic_output"))
    investigator = _object(artifact.get("investigator_output"))
    return {
        "claim": artifact.get("claim_or_question"),
        "method": artifact.get("method"),
        "assumptions": artifact.get("assumptions"),
        "argument": _argument(artifact),
        "objections": artifact.get("objections"),
        "obligations": artifact.get("open_obligations"),
        "reviewed_claim": review.get("claim"),
        "review_status": review.get("status"),
        "scope": review.get("claim_scope"),
        "verification": review.get("verification_status"),
        "argument_summary": review.get("argument_summary"),
        "basis": review.get("basis_artifact_ids"),
        "unresolved": review.get("unresolved_objections"),
        "skeptic_response": artifact.get("skeptic_response"),
        "skeptic_stop_reason": skeptic.get("stop_reason"),
        "objective_retracted": skeptic.get("objective_retracted"),
        "evidence": artifact.get("evidence_status"),
        "python_execution": investigator.get("python_execution")
        or artifact.get("python_execution"),
        "sage_execution": investigator.get("sage_execution") or artifact.get("sage_execution"),
        "scientific_review": artifact.get("scientific_objective_review"),
        "strategy_review": artifact.get("strategy_review"),
        "obligation_dispositions": artifact.get("obligation_dispositions"),
        "obligation_reviews": skeptic.get("obligation_reviews"),
        "peer_relations": skeptic.get("cross_strategy_relations"),
    }


def recorded_changes(
    entries: Sequence[Entry], *, explicit_changes: Sequence[Mapping[str, Any]] = ()
) -> list[dict[str, Any]]:
    """Compare exact saved content in each independent strategy.

    A changed statement alone does not establish semantic novelty. A refinement
    requires an exact prefix of the previous recorded argument and same claim,
    assumptions, method and scope. Corrections require a saved retraction or
    a source-linked assessment already validated by Current Understanding.
    """
    previous: dict[str, tuple[dict[str, Any], Mapping[str, Any]]] = {}
    seen: dict[tuple[str, str], Mapping[str, Any]] = {}
    explicit = {
        (
            _object(row.get("source")).get("session_id"),
            _object(row.get("source")).get("artifact_id"),
        ): row
        for row in explicit_changes
        if row.get("kind") in {"supersedes", "refutes"}
    }
    result: list[dict[str, Any]] = []
    for _, artifact, source in entries:
        strategy = _text(source.get("strategy_id"))
        signature = _signature(artifact)
        digest = _digest(signature)
        # Keep only comparison fingerprints, not prior full computations,
        # reasoning text or model output for every strategy.
        comparison: dict[str, Any] = {
            key: _digest(signature[key]) for key in ("claim", "method", "assumptions", "scope")
        }
        comparison["argument"] = [_digest(step) for step in signature["argument"]]
        prior = previous.get(strategy)
        earlier = prior[1] if prior else None
        relation = explicit.get((source.get("session_id"), source.get("artifact_id")))
        if relation is not None:
            kind = "correction_reported"
            earlier = relation.get("earlier")
            reason = _text(relation.get("text"))
        elif signature["objective_retracted"] is True:
            kind = "retraction_reported"
            reason = "The saved Skeptic retracted the objective claim; no other claim is automatically retired."
        elif strategy and (strategy, digest) in seen:
            kind = "repetition"
            earlier = seen[(strategy, digest)]
            reason = "Exact recurrence of compared substantive recorded fields; not a semantic equivalence judgment."
        elif prior is None:
            kind = "first_recorded"
            reason = "First comparable saved finding in this strategy; independent novelty is unassessed."
        elif (
            prior[0]["argument"]
            and len(comparison["argument"]) > len(prior[0]["argument"])
            and comparison["argument"][: len(prior[0]["argument"])] == prior[0]["argument"]
            and all(
                comparison[key] == prior[0][key]
                for key in ("claim", "method", "assumptions", "scope")
            )
        ):
            kind = "refinement_recorded"
            reason = "Saved argument extends an exact earlier prefix; validity and substantive improvement are unassessed."
        elif comparison["claim"] != prior[0]["claim"]:
            kind = "new_claim_recorded"
            reason = "A different claim was recorded; it may be new, related or a restatement."
        else:
            kind = "changed_unclassified"
            reason = "Recorded content changed; no reliable novelty, refinement or correction relation established."
        result.append(
            {
                "kind": kind,
                "source": dict(source),
                "earlier": dict(earlier) if earlier else None,
                "reason": reason,
                "content_sha256": digest,
            }
        )
        if strategy:
            previous[strategy] = (comparison, source)
            seen.setdefault((strategy, digest), source)
    return result


def foundational_versions(entries: Sequence[Entry]) -> list[dict[str, Any]]:
    """Index exact originals without rewriting them or inventing definition equivalence.

    The version digest survives relocation/import; provenance identifies the
    exact owning artifact and field. A repeated label is only a slot, not a
    claim that two differently worded constructs have identical meaning.
    """
    versions: dict[tuple[str, str, str], dict[str, Any]] = {}
    latest: dict[tuple[str, str], str] = {}
    version_slots: dict[tuple[str, str, str], tuple[str, str]] = {}
    ordinal = 0
    for _, artifact, source in entries:
        strategy = _text(source.get("strategy_id"))
        originals: list[tuple[str, str, str, str]] = []
        method = _text(artifact.get("method"))
        if method.strip():
            originals.append(("method", "method", method, "method"))
        assumptions = artifact.get("assumptions")
        if isinstance(assumptions, list):
            originals.extend(
                ("assumption", "", text, f"assumptions/{index}")
                for index, text in enumerate(assumptions)
                if isinstance(text, str) and text.strip()
            )
        steps = artifact.get("reasoning_steps")
        if isinstance(steps, list):
            for index, step in enumerate(steps):
                if not isinstance(step, dict):
                    continue
                argument = _text(step.get("argument"))
                title = _text(step.get("title"))
                if argument.strip():
                    originals.append(
                        ("argument_step", title, argument, f"reasoning_steps/{index}/argument")
                    )
        for kind, label, text, path in originals:
            identifier = _digest([kind, label, text])
            key = (strategy, kind, identifier)
            slot = (strategy, f"{kind}:{label}")
            pointer = {**source, "record_path": f"{source.get('record_path')}/{path}"}
            row = versions.setdefault(
                key,
                {
                    "version_id": identifier,
                    "kind": kind,
                    "label": label[:240],
                    "label_truncated": len(label) > 240,
                    "strategy_id": strategy,
                    "preview": text[:240],
                    "first_source": pointer,
                    "latest_source": pointer,
                    "occurrences": 0,
                    "previous_recorded_slot_version": latest.get(slot) if label else None,
                },
            )
            row["latest_source"] = pointer
            row["occurrences"] += 1
            ordinal += 1
            row["latest_occurrence_order"] = ordinal
            if label:
                previous = latest.get(slot)
                if previous != identifier:
                    row["latest_slot_transition_from"] = previous
                    row["latest_slot_transition_source"] = pointer
                latest[slot] = identifier
                version_slots[key] = slot
    for key, row in versions.items():
        slot = version_slots.get(key)
        row["current_recorded_slot_version"] = latest.get(slot) == key[2] if slot else None
    # A reappearing version must survive a recent-row projection.
    return sorted(versions.values(), key=lambda row: row["latest_occurrence_order"])


def objective_progress(artifact: Mapping[str, Any]) -> dict[str, str]:
    review = _object(artifact.get("objective_review"))
    strategy = _object(artifact.get("strategy_review"))
    assessment = _text(strategy.get("assessment"))
    if assessment == "solution" and review.get("status") == "achieved":
        state = "objective_candidate_reported"
    elif assessment in {"productive", "solution"}:
        state = "local_contribution_reported"
    elif assessment == "unproductive":
        state = "no_contribution_reported"
    else:
        state = "unassessed"
    return {"state": state, "rationale": _text(strategy.get("rationale"))[:500]}


def recorded_blockers(record: Mapping[str, Any], entries: Sequence[Entry]) -> list[dict[str, Any]]:
    """Use typed execution states and recorded scientific gaps, not prose guesses."""
    result: list[dict[str, Any]] = []
    infrastructure = {
        "context_limit",
        "context_failure",
        "provider_usage_limit_recovery_available",
        "provider_response_incomplete",
        "backend_memory_pressure",
        "provider_failure",
        "budget_limit_reached",
    }
    for branch in [record, *_rows(record.get("strategy_runs"))]:
        code = _text(branch.get("termination_reason_code"))
        if code in infrastructure and _text(branch.get("status")) in {
            "paused",
            "failed",
            "stopped",
        }:
            result.append(
                {
                    "kind": "execution_prerequisite_unavailable",
                    "code": code,
                    "session_id": record.get("id"),
                    "strategy_id": branch.get("strategy_id"),
                    "reason": _text(branch.get("reason") or branch.get("message"))[:500],
                }
            )
    compilation = _object(record.get("supplied_evidence_compilation"))
    for row in _rows(compilation.get("sources")):
        status = row.get("status")
        if (
            not isinstance(row.get("extraction_quality"), dict)
            and not row.get("retrieval_status")
            and (
                status in ("failed", "unavailable", "denied")
                or row.get("incomplete_extract") is True
            )
        ):
            result.append(
                {
                    "kind": "source_prerequisite_unavailable",
                    "session_id": record.get("id"),
                    "source_id": _text(row.get("id")),
                    "code": (
                        "incomplete_extract" if row.get("incomplete_extract") is True else status
                    ),
                    "qualification": "Recorded source acquisition gap; its importance to the objective is unassessed.",
                }
            )
    # PURPLE's readiness fields may be absent from legacy records. Never
    # interpret missing metadata as a failed prerequisite.
    for optional, sources in (
        (False, _rows(compilation.get("sources"))),
        (True, _rows(record.get("optional_external_evidence"))),
    ):
        for row in sources:
            quality = _object(row.get("extraction_quality"))
            retrieval = _text(row.get("retrieval_status"))
            state = _text(quality.get("state"))
            status = _text(row.get("status"))
            if retrieval in {"failed", "unavailable", "denied"}:
                gap = "retrieval_unavailable"
            elif state in {"inadequate", "partial", "unavailable", "unknown"}:
                gap = "extraction_" + state
            elif row.get("incomplete_extract") is True:
                gap = "incomplete_extract"
            elif not optional and status in {"failed", "unavailable", "denied"}:
                if not quality and not retrieval:
                    continue  # Already reported by the legacy fallback.
                gap = status
            elif optional and status in {"failed", "unavailable", "denied", "exhausted", "pending"}:
                gap = status
            else:
                continue
            result.append(
                {
                    "kind": "optional_source_access_gap" if optional else "source_access_gap",
                    "session_id": record.get("id"),
                    "source_id": _text(row.get("id")),
                    "code": gap,
                    "retrieval_status": retrieval or "unknown",
                    "extraction_quality": state or "unknown",
                    "qualification": (
                        "Advisory only. Optional evidence gaps do not establish an "
                        "objective dependency or block independent deductive research."
                    ),
                }
            )
    latest = {
        _text(source.get("strategy_id")): source.get("artifact_id") for _, _, source in entries
    }
    for _, artifact, source in entries:
        review = _object(artifact.get("objective_review"))
        codes = _texts(review.get("blocking_reasons"))
        for code in codes:
            if code in {"historical_obligation_context_omitted", "peer_followup_reference_invalid"}:
                kind = "information_access_gap"
            elif code in {
                "critical_reasoning_incomplete",
                "objective_dependency_open",
                "claim_scope_disputed",
            }:
                kind = "intellectual_gap_reported"
            else:
                kind = "unclassified_gap"
            result.append(
                {
                    "kind": kind,
                    "code": code,
                    "source": dict(source),
                    "recency": (
                        "latest_report"
                        if latest[_text(source.get("strategy_id"))] == source.get("artifact_id")
                        else "historical_report_current_status_unassessed"
                    ),
                }
            )
    return result


def peer_relationships(
    entries: Sequence[Entry], *, explicit_changes: Sequence[Mapping[str, Any]] = ()
) -> list[dict[str, Any]]:
    """Expose reported relationships only when the source/target lineage is unambiguous."""
    counts = Counter(
        (source.get("session_id"), source.get("artifact_id")) for _, _, source in entries
    )
    prior: dict[tuple[Any, Any], Mapping[str, Any]] = {}
    relations: list[dict[str, Any]] = []
    by_source: dict[tuple[Any, Any, str], list[dict[str, Any]]] = defaultdict(list)
    withdrawn_targets = {
        (
            _object(change.get("earlier")).get("session_id"),
            _object(change.get("earlier")).get("artifact_id"),
        )
        for change in explicit_changes
        if change.get("kind") in {"supersedes", "refutes"}
    }
    for _, artifact, source in entries:
        if (
            artifact.get("retracted_by_artifact_ids")
            or _object(artifact.get("skeptic_output")).get("objective_retracted") is True
        ):
            withdrawn_targets.add((source.get("session_id"), source.get("artifact_id")))
    for _, artifact, source in entries:
        key = (source.get("session_id"), source.get("artifact_id"))
        if counts[key] != 1:
            continue
        skeptic = _object(artifact.get("skeptic_output"))
        withdrawn = set(_texts(skeptic.get("retracted_cross_strategy_source_artifact_ids")))
        for identifier in withdrawn:
            for relation in by_source[(key[0], source.get("strategy_id"), identifier)]:
                if relation["withdrawn_by"] is None:
                    relation["withdrawn_by"] = dict(source)
        for row in _rows(skeptic.get("cross_strategy_relations")):
            target_id = _text(row.get("artifact_id"))
            target = prior.get((key[0], target_id))
            if (
                target is not None
                and target.get("strategy_id") == row.get("strategy_id")
                and target.get("strategy_id") != source.get("strategy_id")
                and row.get("relation") in ("supports", "contradicts", "complements", "overlaps")
                and _text(row.get("rationale")).strip()
            ):
                relationship = {
                    "source": dict(source),
                    "target": dict(target),
                    "relation": row["relation"],
                    "rationale": row["rationale"][:500],
                    "withdrawn_by": None,
                    "target_applicability": (
                        "target_withdrawal_reported_current_applicability_unknown"
                        if (target.get("session_id"), target.get("artifact_id"))
                        in withdrawn_targets
                        else "unassessed"
                    ),
                    "qualification": "Reported relationship; no independent equivalence or correctness inferred.",
                }
                relations.append(relationship)
                by_source[(key[0], source.get("strategy_id"), _text(key[1]))].append(relationship)
        prior[key] = source
    return relations


def _accepted_skeptic_context(
    session: Mapping[str, Any], artifact: Mapping[str, Any]
) -> dict[str, Any] | None:
    """Read only an exact, digest-checked request paired with an accepted review."""
    from sigma.research_evidence_catalog import build_catalog
    from sigma.research_sessions import _expand_role_input_audit, _serialized_role_request

    cycle = artifact.get("strategy_cycle")
    if type(cycle) is not int:
        return None
    steps = [
        step
        for step in _rows(session.get("steps"))
        if step.get("role") == "skeptic"
        and step.get("status") == "completed"
        and step.get("strategy_id") == artifact.get("strategy_id")
        and step.get("cycle") == cycle
    ]
    if len(steps) != 1:
        return None
    expected_review = _object(artifact.get("skeptic_output")).get("scientific_evidence_review")
    if _object(steps[0].get("output")).get("scientific_evidence_review") != expected_review:
        return None
    audit = dict(_object(steps[0].get("provider_input_audit")))
    if (
        audit.get("kind") != "exact_provider_request_body"
        or audit.get("status") != "provider_response_received"
    ):
        return None
    if "request_body_compressed" in audit:
        audit.pop("request_body", None)
        _expand_role_input_audit(audit)
    body = audit.get("request_body")
    if not isinstance(body, dict):
        return None
    raw = _serialized_role_request(body)
    if (
        len(raw) > 1_000_000
        or hashlib.sha256(raw).hexdigest() != audit.get("request_body_sha256")
        or len(raw) != audit.get("request_body_bytes")
    ):
        return None
    value = body.get("input")
    if isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict):
        value = value[0].get("content") if value[0].get("role") == "user" else None
    if not isinstance(value, str):
        return None
    try:
        context = json.loads(value)
        if not isinstance(context, dict) or context.get("evidence_catalog") != build_catalog(
            context
        ):
            return None
    except (TypeError, ValueError, KeyError):
        return None
    return context


def _desired_basis_state(
    session: Mapping[str, Any],
    artifact: Mapping[str, Any],
    evidence: Mapping[str, Any],
    basis_ids: list[str],
    source_refs: list[Mapping[str, Any] | None],
    withdrawn: set[tuple[str, str]],
) -> str:
    from sigma.research_evidence_catalog import _approved_rows, artifact_permissions

    raw_ids = evidence.get("basis_artifact_ids", [])
    numbers = evidence.get("basis_step_numbers", [])
    reviewed_numbers = {
        step.get("number")
        for step in _argument(artifact)
        if type(step.get("number")) is int
        and _object(step.get("review")).get("disposition") == "accepted"
    }
    if (
        not isinstance(raw_ids, list)
        or len(raw_ids) != len(basis_ids)
        or not isinstance(numbers, list)
        or any(type(number) is not int or number not in reviewed_numbers for number in numbers)
        or any(ref is None for ref in source_refs)
        or any(
            (_text(ref.get("session_id")), _text(ref.get("artifact_id"))) in withdrawn
            for ref in source_refs
            if ref is not None
        )
    ):
        return "basis_invalid_or_withdrawn"
    if not (basis_ids or numbers):
        return "basis_unverified_or_missing"
    context = _accepted_skeptic_context(session, artifact)
    if context is None:
        return "basis_records_present_access_unknown"
    catalog = context["evidence_catalog"]
    allowed = artifact_permissions(catalog, include_peer=context.get("scheduler_version") == 2)
    if any(identifier not in allowed for identifier in basis_ids):
        return "basis_not_supplied_or_conflicted"
    # The bare ID permission is necessary but not sufficient across sessions.
    # Match the actual supplied record's identity, never a model output pointer.
    wire_groups = (
        (_rows(context.get("prior_artifacts")), "id", session.get("id")),
        (_rows(context.get("prior_session_findings")), "id", None),
        (_approved_rows(context), "id", None),
        (_rows(context.get("other_strategy_evidence")), "artifact_id", session.get("id")),
    )
    for identifier, ref in zip(basis_ids, source_refs, strict=True):
        if ref is None:
            return "basis_invalid_or_withdrawn"
        matches = [
            (
                wire.get("session_id") or default_session,
                wire.get("strategy_id"),
                wire.get("project_id"),
            )
            for rows, key, default_session in wire_groups
            for wire in rows
            if wire.get(key) == identifier
            and wire.get("evidence_availability") != "pointer_only_original_not_supplied"
        ]
        if not matches or any(
            sid != ref.get("session_id")
            or (strategy is not None and strategy != ref.get("strategy_id"))
            or (project is not None and project != ref.get("project_id"))
            for sid, strategy, project in matches
        ):
            return "basis_not_supplied_or_conflicted"
    if numbers:
        current = catalog["current_investigator"]
        supplied_steps = _rows(_object(context.get("investigator_output")).get("reasoning_steps"))
        if current["availability"] != "complete" or any(
            number > len(supplied_steps) or number < 1 for number in numbers
        ):
            return "basis_not_supplied_or_conflicted"
    return "basis_supplied_not_independently_inspected"


def desired_outcome_coverage(
    entries: Sequence[Entry],
    sessions: Sequence[Mapping[str, Any]],
    *,
    current_desired_outcomes: str = "",
    explicit_changes: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Record exact desired-outcome text and reported assessments, never a checklist."""
    versions: dict[str, dict[str, Any]] = {}

    def version_row(desired: str) -> dict[str, Any]:
        identifier = _digest(desired)
        return versions.setdefault(
            identifier,
            {
                "version_id": identifier,
                "text": desired,
                "session_ids": [],
                "session_count": 0,
                "current": False,
                "coverage": "unassessed",
                "reports": [],
                "report_count": 0,
            },
        )

    for session in sessions:
        desired = _text(session.get("desired_outcomes"))
        if desired.strip():
            row = version_row(desired)
            row["session_count"] += 1
            row["session_ids"] = [*row["session_ids"][-7:], session.get("id")]
    if current_desired_outcomes.strip():
        version_row(current_desired_outcomes)["current"] = True
    available: dict[str, Mapping[str, Any] | None] = {}
    withdrawn: set[tuple[str, str]] = set()
    # Only retained reports need expensive exact-wire expansion. Select them
    # newest first, with a separate explicit global work budget.
    retained: set[tuple[str, str]] = set()
    retained_counts: Counter[str] = Counter()
    desired_versions = {
        _text(session.get("id")): _digest(_text(session.get("desired_outcomes")))
        for session in sessions
    }
    for session, artifact, source in reversed(entries):
        desired = _text(session.get("desired_outcomes"))
        version_id = desired_versions.get(_text(session.get("id")), "")
        evidence = _object(
            _object(artifact.get("skeptic_output")).get("scientific_evidence_review")
        )
        if (
            version_id in versions
            and retained_counts[version_id] < MAX_DESIRED_REPORTS
            and len(retained) < MAX_AUDITED_COVERAGE_REPORTS
            and _text(evidence.get("rationale")).strip()
            and any(
                item == desired or item in desired.splitlines()
                for item in _texts(evidence.get("objective_requirements"))
            )
        ):
            retained.add((_text(source.get("session_id")), _text(source.get("artifact_id"))))
            retained_counts[version_id] += 1

    def remember(source: Mapping[str, Any]) -> None:
        identifier = _text(source.get("artifact_id"))
        available[identifier] = None if identifier in available else source

    corrections: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
    for change in explicit_changes:
        if change.get("kind") in {"refutes", "supersedes"}:
            later = _object(change.get("source"))
            earlier = _object(change.get("earlier"))
            corrections[(_text(later.get("session_id")), _text(later.get("artifact_id")))].append(
                earlier
            )
    # A correction may be recorded in both the later artifact and a derived
    # marker on the original. Preserve the historical receipt if its causal
    # correction is established, and apply the withdrawal at the later event.
    deferred_markers = {
        (_text(earlier.get("session_id")), _text(earlier.get("artifact_id")), later[1])
        for later, earlier_rows in corrections.items()
        for earlier in earlier_rows
    }
    assessed_by_version: dict[str, set[str]] = defaultdict(set)
    for session, artifact, source in entries:
        session_id = _text(source.get("session_id"))
        desired = _text(session.get("desired_outcomes"))
        version_id = desired_versions.get(session_id, "")
        row = versions.get(version_id)
        key = (session_id, _text(source.get("artifact_id")))
        for earlier in corrections[key]:
            withdrawn.add((_text(earlier.get("session_id")), _text(earlier.get("artifact_id"))))
        markers = _texts(artifact.get("retracted_by_artifact_ids"))
        if (
            any((*key, marker) not in deferred_markers for marker in markers)
            or _object(artifact.get("skeptic_output")).get("objective_retracted") is True
        ):
            withdrawn.add(key)
        if row is None:
            remember(source)
            continue
        evidence = _object(
            _object(artifact.get("skeptic_output")).get("scientific_evidence_review")
        )
        requirements = _texts(evidence.get("objective_requirements"))
        matches = [item for item in requirements if item == desired or item in desired.splitlines()]
        if matches and _text(evidence.get("rationale")).strip():
            basis_ids = _texts(evidence.get("basis_artifact_ids"))
            source_refs = [available.get(identifier) for identifier in basis_ids]
            basis_state = (
                _desired_basis_state(
                    session, artifact, evidence, basis_ids, source_refs, withdrawn
                )
                if key in retained
                else "basis_access_unassessed_projection_budget"
            )
            assessed_by_version[version_id].update(matches)
            row["report_count"] += 1
            row["coverage"] = "assessment_reported"
            row["reports"].append(
                {
                    "source": dict(source),
                    "matched_requirements": [item[:400] for item in matches[:8]],
                    "matched_requirements_omitted": max(0, len(matches) - 8),
                    "sufficiency": _text(evidence.get("sufficiency")),
                    "rationale": _text(evidence.get("rationale"))[:500],
                    "basis_artifact_ids": basis_ids[:24],
                    "basis_artifact_ids_omitted": max(0, len(basis_ids) - 24),
                    "basis_sources": [dict(ref) for ref in source_refs[:24] if ref is not None],
                    "basis_state": basis_state,
                    "basis_current_applicability": "unassessed",
                    "qualification": "Exact recorded text match; actual coverage and evidence sufficiency unverified.",
                }
            )
            row["reports"] = row["reports"][-MAX_DESIRED_REPORTS:]
        remember(source)
    for version_id, row in versions.items():
        for report in row["reports"]:
            if any(
                (_text(ref.get("session_id")), _text(ref.get("artifact_id"))) in withdrawn
                for ref in report["basis_sources"]
            ):
                report["basis_current_applicability"] = (
                    "withdrawal_reported_current_applicability_unknown"
                )
            elif report["basis_artifact_ids_omitted"]:
                report["basis_current_applicability"] = "partially_projected_unassessed"
        assessed = assessed_by_version[version_id]
        row["unassessed_text_lines"] = (
            []
            if row["text"] in assessed
            else [
                line for line in row["text"].splitlines() if line.strip() and line not in assessed
            ]
        )
        # Literal lines are display aids, not obligations or a required workflow.
        if row["reports"] and row["unassessed_text_lines"]:
            row["coverage"] = "partial_assessment_reported"
        row["unassessed_text_lines_omitted"] = max(0, len(row["unassessed_text_lines"]) - 8)
        row["unassessed_text_lines"] = [line[:400] for line in row["unassessed_text_lines"][:8]]
        row["text_truncated"] = len(row["text"]) > 1000
        row["text"] = row["text"][:1000]
        row["reports_omitted"] = row["report_count"] - len(row["reports"])
        row["session_ids_omitted"] = row["session_count"] - len(row["session_ids"])
    return sorted(versions.values(), key=lambda row: row["current"])


def build_continuity(
    entries: Sequence[Entry],
    sessions: Sequence[Mapping[str, Any]],
    *,
    explicit_changes: Sequence[Mapping[str, Any]] = (),
    current_desired_outcomes: str = "",
) -> dict[str, Any]:
    by_session: dict[str, list[Entry]] = defaultdict(list)
    for entry in entries:
        by_session[_text(entry[0].get("id"))].append(entry)
    comparison_entries = entries[-MAX_COMPARISON_ENTRIES:]
    groups = {
        "comparison_history_omitted": len(entries) - len(comparison_entries),
        "qualification": "A read-only projection of saved research; no independent verification, mandatory path or completeness inferred.",
        "changes": recorded_changes(comparison_entries, explicit_changes=explicit_changes),
        "foundational_versions": foundational_versions(comparison_entries),
        "objective_progress": [
            {**objective_progress(artifact), "source": dict(source)}
            for _, artifact, source in entries
        ],
        "peer_relationships": peer_relationships(entries, explicit_changes=explicit_changes),
        "desired_outcomes": desired_outcome_coverage(
            entries,
            sessions,
            current_desired_outcomes=current_desired_outcomes,
            explicit_changes=explicit_changes,
        ),
        "blockers": [
            blocker
            for session in sessions
            for blocker in recorded_blockers(session, by_session[_text(session.get("id"))])
        ],
    }
    return bound_continuity(groups)


def bound_continuity(groups: dict[str, Any]) -> dict[str, Any]:
    """Bound only additive read models, never delete or rewrite saved evidence."""
    counts = {key: len(rows) for key, rows in groups.items() if isinstance(rows, list)}
    for key, count in counts.items():
        if count > MAX_PROJECTION_ROWS:
            groups[key] = groups[key][-MAX_PROJECTION_ROWS:]
    previous_omitted = _object(groups.get("omitted_counts"))
    groups["omitted_counts"] = {
        key: previous_omitted.get(key, 0) + counts[key] - len(groups[key]) for key in counts
    }
    # Remove whole rows rather than corrupting source identities. All
    # original evidence remains in the existing history.
    while len(json.dumps(groups, ensure_ascii=False).encode("utf-8")) > MAX_PROJECTION_BYTES:
        candidates = [key for key in counts if groups[key]]
        if not candidates:
            break
        key = max(candidates, key=lambda name: len(json.dumps(groups[name], ensure_ascii=False)))
        groups[key].pop(0)
        groups["omitted_counts"][key] += 1
    return groups


def session_synthesis(
    record: Mapping[str, Any], artifacts: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Compact session-end evidence view, with no model calls or writes."""
    session_id = _text(record.get("id"))
    project_id = _text(record.get("project_id"))
    counts = Counter(_text(artifact.get("id")) for artifact in artifacts)
    entries: list[Entry] = []
    for artifact in sorted(
        artifacts,
        key=lambda item: (
            item.get("sequence") if type(item.get("sequence")) is int else 0,
            _text(item.get("id")),
        ),
    ):
        identifier = _text(artifact.get("id"))
        strategy_id = _text(artifact.get("strategy_id") or record.get("strategy_id"))
        if (
            not identifier
            or counts[identifier] != 1
            or not session_id
            or not strategy_id
            or artifact.get("session_id", session_id) != session_id
            or artifact.get("project_id", project_id) != project_id
        ):
            continue
        source = {
            "project_id": project_id,
            "session_id": session_id,
            "strategy_id": strategy_id,
            "artifact_id": identifier,
            "artifact_sequence": artifact.get("sequence"),
            "record_path": f"artifacts/{identifier}",
            "available": True,
        }
        entries.append((record, artifact, source))
    explicit_changes = []
    if any(_rows(artifact.get("finding_relations")) for _, artifact, _ in entries):
        # Rare explicit claim corrections use the same validated relation
        # rules as the project read model. That view never calls synthesis.
        from sigma.research_state import build_current_understanding

        canonical = build_current_understanding(
            project_id,
            [{**record, "artifacts": [artifact for _, artifact, _ in entries]}],
        )
        explicit_changes = canonical["changes"]
    comparison_entries = entries[-MAX_COMPARISON_ENTRIES:]
    changes = recorded_changes(comparison_entries, explicit_changes=explicit_changes)
    latest: dict[str, tuple[Mapping[str, Any], Mapping[str, Any]]] = {}
    for _, artifact, source in entries:
        latest[_text(source["strategy_id"])] = (artifact, source)
    unresolved: list[dict[str, Any]] = []
    for artifact, source in latest.values():
        review = _object(artifact.get("objective_review"))
        notes = list(
            dict.fromkeys(
                _texts(artifact.get("open_obligations"))
                + _texts(artifact.get("objections"))
                + _texts(review.get("unresolved_objections"))
            )
        )
        if notes:
            unresolved.append(
                {
                    "source": dict(source),
                    "notes": [note[:400] for note in notes[:4]],
                    "additional_notes": max(0, len(notes) - 4),
                    "qualification": "Latest reported open issues only; historical issues remain inspectable.",
                }
            )
    historical_open: list[dict[str, Any]] = []
    for _, artifact, source in entries:
        if source == latest[_text(source["strategy_id"])][1]:
            continue
        review = _object(artifact.get("objective_review"))
        notes = list(
            dict.fromkeys(
                _texts(artifact.get("open_obligations"))
                + _texts(artifact.get("objections"))
                + _texts(review.get("unresolved_objections"))
            )
        )
        if notes:
            historical_open.append(
                {
                    "source": dict(source),
                    "notes": [note[:400] for note in notes[:4]],
                    "additional_notes": max(0, len(notes) - 4),
                    "qualification": "Historical declaration; current disposition unassessed.",
                }
            )
    blockers = recorded_blockers(record, entries)

    def local_pointer(source: Mapping[str, Any]) -> dict[str, Any]:
        return {
            key: value for key, value in source.items() if key not in {"project_id", "session_id"}
        }

    # Outcome is already scoped to its owning session. Relative artifact
    # pointers preserve historical equivalence across sample/import rekeying;
    # project-wide Current Understanding supplies full composite identities.
    for change in changes:
        change["source"] = local_pointer(change["source"])
        if change["earlier"] is not None:
            change["earlier"] = local_pointer(change["earlier"])
        change.pop("content_sha256")
    for issue in [*unresolved, *historical_open]:
        issue["source"] = local_pointer(issue["source"])
    for blocker in blockers:
        blocker.pop("session_id", None)
        if isinstance(blocker.get("source"), dict):
            blocker["source"] = local_pointer(blocker["source"])
    return {
        "status": _text(record.get("status")) or "unknown",
        "partial": _text(record.get("status"))
        in {"queued", "running", "paused", "stopped", "failed"},
        "change_counts": dict(Counter(row["kind"] for row in changes)),
        "latest_changes": changes[-8:],
        "additional_changes": max(0, len(changes) - 8),
        "comparison_history_omitted": len(entries) - len(comparison_entries),
        "unresolved": unresolved[:8],
        "additional_strategies_with_unresolved": max(0, len(unresolved) - 8),
        "historical_open_issues": historical_open[-8:],
        "additional_historical_open_issues": max(0, len(historical_open) - 8),
        "blockers": blockers[-8:],
        "additional_blockers": max(0, len(blockers) - 8),
        "excluded_records": len(artifacts) - len(entries),
        "qualification": "Recorded session changes, not independent novelty or truth. Other saved records remain available; no missing issue is presumed resolved.",
    }
