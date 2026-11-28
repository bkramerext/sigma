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
            and len(signature["argument"]) > len(prior[0]["argument"])
            and signature["argument"][: len(prior[0]["argument"])] == prior[0]["argument"]
            and all(
                signature[key] == prior[0][key]
                for key in ("claim", "method", "assumptions", "scope")
            )
        ):
            kind = "refinement_recorded"
            reason = "Saved argument extends an exact earlier prefix; validity and substantive improvement are unassessed."
        elif signature["claim"] != prior[0]["claim"]:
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
            previous[strategy] = (signature, source)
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
                    "label": label,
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
            if label:
                latest[slot] = identifier
    return list(versions.values())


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
        if status in ("failed", "unavailable", "denied") or row.get("incomplete_extract") is True:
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
            result.append({"kind": kind, "code": code, "source": dict(source)})
    return result


def peer_relationships(entries: Sequence[Entry]) -> list[dict[str, Any]]:
    """Expose reported relationships only when the source/target lineage is unambiguous."""
    counts = Counter(
        (source.get("session_id"), source.get("artifact_id")) for _, _, source in entries
    )
    prior: dict[tuple[Any, Any], Mapping[str, Any]] = {}
    relations: list[dict[str, Any]] = []
    by_source: dict[tuple[Any, Any, str], list[dict[str, Any]]] = defaultdict(list)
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
                    "qualification": "Reported relationship; no independent equivalence or correctness inferred.",
                }
                relations.append(relationship)
                by_source[(key[0], source.get("strategy_id"), _text(key[1]))].append(relationship)
        prior[key] = source
    return relations


def desired_outcome_coverage(
    entries: Sequence[Entry],
    sessions: Sequence[Mapping[str, Any]],
    *,
    current_desired_outcomes: str = "",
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
                "current": False,
                "coverage": "unassessed",
                "reports": [],
            },
        )

    for session in sessions:
        desired = _text(session.get("desired_outcomes"))
        if desired.strip():
            version_row(desired)["session_ids"].append(session.get("id"))
    if current_desired_outcomes.strip():
        version_row(current_desired_outcomes)["current"] = True
    available: dict[tuple[str, str], Mapping[str, Any]] = {}
    for session, artifact, source in entries:
        session_id = _text(source.get("session_id"))
        desired = _text(session.get("desired_outcomes"))
        row = versions.get(_digest(desired))
        if row is None:
            available[(session_id, _text(source.get("artifact_id")))] = source
            continue
        evidence = _object(
            _object(artifact.get("skeptic_output")).get("scientific_evidence_review")
        )
        requirements = _texts(evidence.get("objective_requirements"))
        matches = [item for item in requirements if item == desired or item in desired.splitlines()]
        if matches and _text(evidence.get("rationale")).strip():
            basis_ids = _texts(evidence.get("basis_artifact_ids"))
            step_numbers = evidence.get("basis_step_numbers")
            reviewed_numbers = {
                step.get("number")
                for step in _argument(artifact)
                if type(step.get("number")) is int
                and _object(step.get("review")).get("disposition") == "accepted"
            }
            source_refs = [available.get((session_id, identifier)) for identifier in basis_ids]
            has_basis = bool(basis_ids) and all(ref is not None for ref in source_refs)
            has_step_basis = (
                isinstance(step_numbers, list)
                and bool(step_numbers)
                and all(
                    type(number) is int and number in reviewed_numbers for number in step_numbers
                )
            )
            row["coverage"] = "assessment_reported"
            row["reports"].append(
                {
                    "source": dict(source),
                    "matched_requirements": matches,
                    "sufficiency": _text(evidence.get("sufficiency")),
                    "rationale": _text(evidence.get("rationale"))[:500],
                    "basis_artifact_ids": basis_ids,
                    "basis_sources": [dict(ref) for ref in source_refs if ref is not None],
                    "basis_state": (
                        "recorded_basis_available"
                        if has_basis or has_step_basis
                        else "basis_unverified_or_missing"
                    ),
                    "qualification": "Exact recorded text match; actual coverage and evidence sufficiency unverified.",
                }
            )
        available[(session_id, _text(source.get("artifact_id")))] = source
    for row in versions.values():
        assessed = {item for report in row["reports"] for item in report["matched_requirements"]}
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
    return list(versions.values())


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
    return {
        "qualification": "A read-only projection of saved research; no independent verification, mandatory path or completeness inferred.",
        "changes": recorded_changes(entries, explicit_changes=explicit_changes),
        "foundational_versions": foundational_versions(entries),
        "objective_progress": [
            {**objective_progress(artifact), "source": dict(source)}
            for _, artifact, source in entries
        ],
        "peer_relationships": peer_relationships(entries),
        "desired_outcomes": desired_outcome_coverage(
            entries, sessions, current_desired_outcomes=current_desired_outcomes
        ),
        "blockers": [
            blocker
            for session in sessions
            for blocker in recorded_blockers(session, by_session[_text(session.get("id"))])
        ],
    }


def session_synthesis(
    record: Mapping[str, Any], artifacts: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Compact session-end evidence view, with no model calls or writes."""
    session_id = _text(record.get("id"))
    project_id = _text(record.get("project_id"))
    counts = Counter(_text(artifact.get("id")) for artifact in artifacts)
    entries: list[Entry] = []
    for artifact in artifacts:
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
    changes = recorded_changes(entries)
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
    blockers = recorded_blockers(record, entries)

    def local_pointer(source: Mapping[str, Any]) -> dict[str, Any]:
        return {
            key: value
            for key, value in source.items()
            if key not in {"project_id", "session_id"}
        }

    # Outcome is already scoped to its owning session. Relative artifact
    # pointers preserve historical equivalence across sample/import rekeying;
    # project-wide Current Understanding supplies full composite identities.
    for change in changes:
        change["source"] = local_pointer(change["source"])
        if change["earlier"] is not None:
            change["earlier"] = local_pointer(change["earlier"])
        change.pop("content_sha256")
    for issue in unresolved:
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
        "unresolved": unresolved[:8],
        "additional_strategies_with_unresolved": max(0, len(unresolved) - 8),
        "blockers": blockers[:8],
        "additional_blockers": max(0, len(blockers) - 8),
        "excluded_records": len(artifacts) - len(entries),
        "qualification": "Recorded session changes, not independent novelty or truth. Other saved records remain available; no missing issue is presumed resolved.",
    }
