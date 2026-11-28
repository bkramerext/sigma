"""Source-linked, read-only continuity over accepted research artifacts.

These are conservative comparisons of recorded content, not measurements of
truth, novelty, or research quality. Original records remain authoritative.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

Entry = tuple[Mapping[str, Any], Mapping[str, Any], Mapping[str, Any]]


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _rows(value: Any) -> list[dict[str, Any]]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _texts(value: Any) -> list[str]:
    return [row for row in value if isinstance(row, str) and row.strip()] if isinstance(value, list) else []


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _digest(value: Any) -> str:
    data = json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(data.encode("ascii")).hexdigest()


def _argument(artifact: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows = _rows(artifact.get("reasoning_steps"))
    return [
        {key: value for key, value in row.items() if key != "research_artifact_id"}
        for row in rows
    ]


def _signature(artifact: Mapping[str, Any]) -> dict[str, Any]:
    review = _object(artifact.get("objective_review"))
    skeptic = _object(artifact.get("skeptic_output"))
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
        "python_execution": artifact.get("python_execution"),
        "sage_execution": artifact.get("sage_execution"),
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
        (_object(row.get("source")).get("session_id"), _object(row.get("source")).get("artifact_id")): row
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
            and all(signature[key] == prior[0][key] for key in ("claim", "method", "assumptions", "scope"))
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
            {"kind": kind, "source": dict(source), "earlier": dict(earlier) if earlier else None,
             "reason": reason, "content_sha256": digest}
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
                    originals.append(("argument_step", title, argument, f"reasoning_steps/{index}/argument"))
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
    assessment = strategy.get("assessment")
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
        "context_limit", "context_failure", "provider_usage_limit_recovery_available",
        "provider_response_incomplete", "backend_memory_pressure", "provider_failure",
        "provider_or_strategy_failure", "budget_limit_reached",
    }
    for branch in [record, *_rows(record.get("strategy_runs"))]:
        code = _text(branch.get("termination_reason_code"))
        if code in infrastructure and branch.get("status") in {"paused", "failed", "stopped"}:
            result.append(
                {"kind": "execution_prerequisite_unavailable", "code": code,
                 "session_id": record.get("id"), "strategy_id": branch.get("strategy_id"),
                 "reason": _text(branch.get("reason") or branch.get("message"))[:500]}
            )
    for _, artifact, source in entries:
        review = _object(artifact.get("objective_review"))
        codes = _texts(review.get("blocking_reasons"))
        for code in codes:
            if code in {"historical_obligation_context_omitted", "peer_followup_reference_invalid"}:
                kind = "information_access_gap"
            elif code in {"critical_reasoning_incomplete", "objective_dependency_open", "claim_scope_disputed"}:
                kind = "intellectual_gap_reported"
            else:
                kind = "unclassified_gap"
            result.append({"kind": kind, "code": code, "source": dict(source)})
    return result


def peer_relationships(entries: Sequence[Entry]) -> list[dict[str, Any]]:
    """Expose reported relationships only when the source/target lineage is unambiguous."""
    counts = Counter((source.get("session_id"), source.get("artifact_id")) for _, _, source in entries)
    prior: dict[tuple[Any, Any], Mapping[str, Any]] = {}
    relations: list[dict[str, Any]] = []
    for _, artifact, source in entries:
        key = (source.get("session_id"), source.get("artifact_id"))
        if counts[key] != 1:
            continue
        skeptic = _object(artifact.get("skeptic_output"))
        withdrawn = set(_texts(skeptic.get("retracted_cross_strategy_source_artifact_ids")))
        for relation in relations:
            if (
                relation["source"]["session_id"] == source.get("session_id")
                and relation["source"]["strategy_id"] == source.get("strategy_id")
                and relation["source"]["artifact_id"] in withdrawn
            ):
                relation["withdrawn_by"] = dict(source)
        for row in _rows(skeptic.get("cross_strategy_relations")):
            target = prior.get((key[0], row.get("artifact_id")))
            if (
                target is not None
                and target.get("strategy_id") == row.get("strategy_id")
                and target.get("strategy_id") != source.get("strategy_id")
                and row.get("relation") in ("supports", "contradicts", "complements", "overlaps")
                and _text(row.get("rationale")).strip()
            ):
                relations.append(
                    {"source": dict(source), "target": dict(target), "relation": row["relation"],
                     "rationale": row["rationale"][:500], "withdrawn_by": None,
                     "qualification": "Reported relationship; no independent equivalence or correctness inferred."}
                )
        prior[key] = source
    return relations


def desired_outcome_coverage(entries: Sequence[Entry], sessions: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Record exact desired-outcome text and reported assessments, never a checklist."""
    versions: dict[str, dict[str, Any]] = {}
    for session in sessions:
        desired = _text(session.get("desired_outcomes"))
        if not desired.strip():
            continue
        identifier = _digest(desired)
        row = versions.setdefault(
            identifier,
            {"version_id": identifier, "text": desired, "session_ids": [],
             "coverage": "unassessed", "reports": []},
        )
        row["session_ids"].append(session.get("id"))
    for session, artifact, source in entries:
        desired = _text(session.get("desired_outcomes"))
        row = versions.get(_digest(desired))
        if row is None:
            continue
        evidence = _object(_object(artifact.get("skeptic_output")).get("scientific_evidence_review"))
        requirements = _texts(evidence.get("objective_requirements"))
        matches = [item for item in requirements if item == desired or item in desired.splitlines()]
        if matches and _text(evidence.get("rationale")).strip():
            row["coverage"] = "assessment_reported"
            row["reports"].append(
                {"source": dict(source), "matched_requirements": matches,
                 "sufficiency": _text(evidence.get("sufficiency")),
                 "rationale": _text(evidence.get("rationale"))[:500],
                 "basis_artifact_ids": _texts(evidence.get("basis_artifact_ids")),
                 "qualification": "Exact recorded text match; actual coverage and evidence sufficiency unverified."}
            )
    return list(versions.values())


def build_continuity(
    entries: Sequence[Entry],
    sessions: Sequence[Mapping[str, Any]],
    *,
    explicit_changes: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    return {
        "qualification": "A read-only projection of saved research; no independent verification, mandatory path or completeness inferred.",
        "changes": recorded_changes(entries, explicit_changes=explicit_changes),
        "foundational_versions": foundational_versions(entries),
        "objective_progress": [
            {**objective_progress(artifact), "source": dict(source)}
            for _, artifact, source in entries
        ],
        "peer_relationships": peer_relationships(entries),
        "desired_outcomes": desired_outcome_coverage(entries, sessions),
        "blockers": [
            blocker
            for session in sessions
            for blocker in recorded_blockers(
                session, [entry for entry in entries if entry[0] is session]
            )
        ],
    }
