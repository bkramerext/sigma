"""Conservative, provider-free obligation identity and lifecycle projections.

The research record remains authoritative. Equivalence is deliberately narrow:
only explicitly equivalent request operators are normalized; claim bodies,
case-sensitive symbols, scope assumptions, quantifiers and negation are retained.
No fuzzy similarity threshold can close or merge a scientific question.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from typing import Any

from sigma.projects import ProjectError

OPEN_STATES = frozenset({"unresolved", "actionable", "blocked"})
STATES = OPEN_STATES | {"unknown", "addressed", "superseded", "retracted"}
CLOSED_STATES = frozenset({"addressed", "superseded", "retracted"})

# Deliberately finite equivalence rules. Keep the proposition byte-for-byte
# (apart from surrounding whitespace). Do not normalize internal mathematics.
_OPERATORS = (
    (re.compile(r"(?i)^(?:check|verify|determine|ascertain) whether\s+"), "whether"),
    (re.compile(r"(?i)^(?:prove|show|demonstrate) that\s+"), "prove"),
    (re.compile(r"(?i)^(?:find|identify|locate) a counterexample to\s+"), "counterexample"),
)


def proposition(text: str) -> tuple[str, str]:
    value = text.strip()
    access = re.fullmatch(
        r"(?i:retrieve|obtain|recover) (?:the )?(?:missing )?source "
        r"((?:external|document):[0-9a-f]{32,64}) "
        r"version ([0-9a-f]{64}) cause ([0-9a-f]{64})[.]?",
        value,
    )
    if access:
        return "access", " ".join(access.groups())
    for pattern, operator in _OPERATORS:
        match = pattern.match(value)
        if match and value[match.end() :].strip():
            return operator, value[match.end() :].strip()
    return "literal", value


def group_digest(text: str, *, strategy_id: Any, assumptions: list[str]) -> str:
    """Project-local key; exact strategy and case-sensitive assumptions matter."""
    payload = {
        "policy": "obligation-equivalence-v1",
        "strategy_id": strategy_id if isinstance(strategy_id, str) else None,
        "assumptions": sorted({item.strip() for item in assumptions}),
        "proposition": proposition(text),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def legacy_digest(text: str, *, project_id: Any, strategy_id: Any, assumptions: list[str]) -> str:
    """Exact historical v2 fingerprint, for alias migration only."""
    payload = {
        "policy": "t37-obligation-v2",
        "project_id": project_id if isinstance(project_id, str) else None,
        "strategy_id": strategy_id if isinstance(strategy_id, str) else None,
        "assumptions": sorted({" ".join(item.casefold().split()) for item in assumptions}),
        "text": " ".join(text.casefold().split()),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def note_scope(
    artifact: dict[str, Any], project_id: Any, strategy_id: Any
) -> tuple[Any, Any, list[str]]:
    objective = artifact.get("objective_review")
    objective = objective if isinstance(objective, dict) else {}
    skeptic = artifact.get("skeptic_output")
    skeptic = skeptic if isinstance(skeptic, dict) else {}
    assumptions: list[str] = []
    for collection in (
        artifact.get("assumptions"),
        objective.get("assumptions"),
        skeptic.get("assumptions_reviewed"),
    ):
        if isinstance(collection, list):
            assumptions.extend(
                item.strip() for item in collection if isinstance(item, str) and item.strip()
            )
    return (
        artifact.get("project_id", project_id),
        artifact.get("strategy_id", strategy_id),
        list(dict.fromkeys(assumptions)),
    )


def artifact_notes(artifact: dict[str, Any]) -> list[str]:
    """Use the same original-note fields as the production ledger."""
    objective = artifact.get("objective_review")
    objective = objective if isinstance(objective, dict) else {}
    skeptic = artifact.get("skeptic_output")
    skeptic = skeptic if isinstance(skeptic, dict) else {}
    investigator = artifact.get("investigator_output")
    investigator = investigator if isinstance(investigator, dict) else {}
    propagated = skeptic.get("coordinator_added_obligations")
    propagated_keys = (
        {note.strip() for note in propagated if isinstance(note, str)}
        if isinstance(propagated, list)
        else set()
    )
    artifact_values = artifact.get("open_obligations")
    if isinstance(artifact_values, list):
        artifact_values = [
            note
            for note in artifact_values
            if not isinstance(note, str) or note.strip() not in propagated_keys
        ]
    model_remaining = skeptic.get("model_remaining_obligations")
    remaining = (
        model_remaining
        if isinstance(model_remaining, list)
        else skeptic.get("remaining_obligations")
    )
    return list(
        dict.fromkeys(
            note
            for notes in (
                investigator.get("open_obligations"),
                artifact_values,
                artifact.get("objections"),
                objective.get("unresolved_objections"),
                skeptic.get("unresolved_objections"),
                remaining,
            )
            for note in (notes if isinstance(notes, list) else [])
            if isinstance(note, str) and note.strip()
        )
    )


def classify(text: str) -> tuple[str, str]:
    """Conservative advisory type; mixed/ambiguous statements are not science facts."""
    value = text.strip()
    patterns = (
        (
            "substantive",
            r"^(?:prove|show|demonstrate|derive|disprove|construct|compute|test|establish)\b",
        ),
        (
            "context_access",
            r"^(?:retrieve|obtain|request|supply|provide|recover)\s+(?:the\s+)?(?:missing |omitted |unavailable |complete |original |full )?(?:context|source|document|artifact|argument|passage|transcript|evidence)\b",
        ),
        (
            "inspection",
            r"^(?:inspect|read|review|examine)\s+(?:the\s+)?(?:original |full |saved |peer |source )?(?:source|document|artifact|argument|passage|evidence|output|record)\b",
        ),
        (
            "administrative",
            r"^(?:format|rename|record|update|document|organize|label)\s+(?:the\s+)?(?:metadata|bibliography|citation list|filename|report|ledger|transcript)\b",
        ),
    )
    for kind, pattern in patterns:
        if re.search(pattern, value, re.IGNORECASE):
            if kind != "substantive" and re.search(
                r"\b(?:and|then)\s+(?:prove|derive|disprove|establish|compute|test)\b",
                value,
                re.IGNORECASE,
            ):
                return "mixed", "Explicit access/administration and substantive work in one note."
            return kind, "Conservative classification of explicit note action."
    return "unknown", "No unambiguous typed action; retain as a research question."


def parsed_time(value: Any) -> datetime | None:
    if isinstance(value, str):
        try:
            timestamp = datetime.fromisoformat(value)
            if timestamp.tzinfo is not None:
                return timestamp
        except ValueError:
            pass
    return None


def observation_time(artifact: dict[str, Any]) -> str | None:
    value = artifact.get("created_at")
    return value if isinstance(value, str) and parsed_time(value) is not None else None


def ordered_artifacts(
    artifacts: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """Order comparable accepted artifact times; keep unknown rows at saved positions.

    Unknown timestamps cannot establish cross-session chronology. The returned
    uncertainty count qualifies the projection rather than inventing dates.
    """
    known = []
    missing = 0
    for position, artifact in enumerate(artifacts):
        stamp = parsed_time(artifact.get("created_at"))
        if stamp is None:
            missing += 1
        else:
            known.append((stamp, position, artifact))
    ordered = iter(row for _, _, row in sorted(known))
    return [
        next(ordered) if parsed_time(row.get("created_at")) is not None else row
        for row in artifacts
    ], missing


def observe(item: dict[str, Any], text: str, artifact: dict[str, Any], *, history: bool) -> None:
    kind, reason = classify(text)
    operator, identity = proposition(text)
    if operator == "access":
        source_id, version, cause = identity.split()
        item["acquisition_reference"] = {
            "source_id": source_id,
            "content_sha256": version,
            "cause_sha256": cause,
        }
    if kind != "unknown":
        previous = item.get("kind", kind)
        item["kind"] = kind if previous == kind else "mixed"
        item["kind_reason"] = reason
    timestamp = observation_time(artifact)
    if "first_observed_at" not in item:
        item["first_observed_at"] = timestamp
    item["last_observed_at"] = timestamp
    # Existing explicit objective-impact assessment; advisory only, never
    # a filter, and no new per-turn agent schema or provider call.
    objective = artifact.get("objective_review")
    if isinstance(objective, dict):
        impacts = objective.get("obligation_impacts")
        if isinstance(impacts, list):
            for impact in impacts:
                if (
                    isinstance(impact, dict)
                    and isinstance(impact.get("text"), str)
                    and proposition(impact["text"]) == proposition(text)
                    and impact.get("impact")
                    in {"objective_blocking", "nonblocking_followup", "undetermined"}
                    and isinstance(impact.get("rationale"), str)
                ):
                    item["importance"] = {
                        "level": impact["impact"],
                        "reason": impact["rationale"][:500],
                        "source_artifact_id": artifact.get("id"),
                        "advisory": True,
                    }
    if history:
        originals = item.setdefault("original_observations", [])
        observation = {
            "text": text,
            "artifact_id": artifact.get("id"),
            "session_id": artifact.get("session_id"),
            "observed_at": timestamp,
        }
        if not originals or any(
            originals[-1].get(key) != value for key, value in observation.items()
        ):
            if originals and all(previous["text"] != text for previous in originals):
                item.setdefault("alias_observations", []).append(
                    {
                        "text": text,
                        "artifact_id": artifact.get("id"),
                        "observed_at": timestamp,
                        "merge_at": None,
                        "kind": "equivalent_original_observed",
                    }
                )
            originals.append(observation)


def disposition(
    item: dict[str, Any],
    review: dict[str, Any],
    artifact: dict[str, Any],
    entries: dict[str, dict[str, Any]],
    *,
    history: bool,
    prerequisite_states: dict[str, Any] | None = None,
    invalidated: set[str] | None = None,
    basis_validation: str | None = None,
) -> bool:
    """Validate explicit local lifecycle metadata without granting evidence access."""
    state = review.get("status")
    if not isinstance(state, str) or state not in STATES:
        return False
    rationale = review.get("rationale")
    # Historical review fixtures and legacy records may lack a rationale; keep
    # their saved claim as unverified, but expose the missing justification.
    basis_artifacts = review.get("basis_artifact_ids", [])
    basis_steps = review.get("basis_step_ids", [])
    if any(
        not isinstance(values, list)
        or any(not isinstance(value, str) or not value for value in values)
        for values in (basis_artifacts, basis_steps)
    ):
        return False
    if state in CLOSED_STATES and not (basis_artifacts or basis_steps):
        return False
    dependencies = review.get("depends_on")
    if dependencies is not None:
        if (
            not isinstance(dependencies, list)
            or len(dependencies) > 32
            or any(not isinstance(value, str) for value in dependencies)
            or len(set(dependencies)) != len(dependencies)
            or not isinstance(review.get("dependency_rationale"), str)
            or not review["dependency_rationale"].strip()
        ):
            return False
        identifier = item["obligation_id"]
        pending = list(dependencies)
        seen: set[str] = set()
        while pending:
            dependency = pending.pop()
            if dependency == identifier or dependency not in entries:
                return False
            if dependency not in seen:
                seen.add(dependency)
                pending.extend(entries[dependency].get("depends_on", []))
    effective = dependencies if dependencies is not None else item.get("depends_on", [])
    states = (
        prerequisite_states
        if prerequisite_states is not None
        else {key: row.get("status") for key, row in entries.items()}
    )
    if state == "addressed" and any(
        states.get(dependency) != "addressed" or dependency in (invalidated or set())
        for dependency in effective
    ):
        return False
    if dependencies is not None:
        item["depends_on"] = dependencies
        item["dependency_rationale"] = review["dependency_rationale"][:500]
    if state == "addressed":
        item["justification_status"] = basis_validation or (
            "recorded_unverified"
            if isinstance(rationale, str) and rationale.strip()
            else "legacy_justification_unavailable"
        )
    if history:
        item.setdefault("disposition_history", []).append(
            {
                "status": state,
                "artifact_id": artifact.get("id"),
                "session_id": artifact.get("session_id"),
                "observed_at": observation_time(artifact),
                "basis_artifact_ids": review.get("basis_artifact_ids", []),
                "basis_step_ids": review.get("basis_step_ids", []),
                "rationale": rationale,
                "basis_validation": basis_validation or "unverified",
            }
        )
    return True


def validate_review_dependencies(
    supplied: dict[str, dict[str, Any]],
    reviews: list[dict[str, Any]],
    *,
    require_supported: bool = False,
) -> None:
    """Validate optional declared edges against the actual dispatched ledger.

    Never grant access to new evidence and never close a dependent just
    because its prerequisite has been resolved.
    """
    graph = {identifier: list(item.get("depends_on", [])) for identifier, item in supplied.items()}
    states = {
        identifier: item.get("status")
        if not require_supported or item.get("justification_status") == "accepted_exact_wire"
        else "unknown"
        for identifier, item in supplied.items()
    }
    invalidated = {
        review["obligation_id"] for review in reviews if review["status"] != "addressed"
    }
    reviewed: set[str] = set()
    for review in reviews:
        identifier = review["obligation_id"]
        if identifier not in supplied:
            continue  # Existing exact membership validation will reject it.
        if identifier in reviewed:
            raise ProjectError("Duplicate obligation review")
        reviewed.add(identifier)
        dependencies = review.get("depends_on")
        if dependencies is not None:
            rationale = review.get("dependency_rationale")
            if (
                len(dependencies) != len(set(dependencies))
                or any(dependency not in supplied for dependency in dependencies)
                or not isinstance(rationale, str)
                or not rationale.strip()
            ):
                raise ProjectError("Obligation dependency requires supplied IDs and justification")
            graph[identifier] = dependencies
    # Validate the complete graph against the pre-response status snapshot.
    # A prerequisite must have been addressed before this dispatch.
    for review in reviews:
        identifier = review["obligation_id"]
        if identifier not in supplied:
            continue
        pending = list(graph[identifier])
        seen: set[str] = set()
        while pending:
            dependency = pending.pop()
            if dependency == identifier:
                raise ProjectError("Cyclic obligation dependency")
            if dependency not in seen:
                seen.add(dependency)
                pending.extend(graph.get(dependency, []))
        if review["status"] == "addressed" and any(
            states.get(dependency) != "addressed" or dependency in invalidated
            for dependency in graph[identifier]
        ):
            raise ProjectError("Addressed obligation has an unresolved prerequisite")


def invalidate_closed_dependencies(entries: dict[str, dict[str, Any]]) -> None:
    """A reopened/retracted prerequisite invalidates support, not the saved claim."""
    changed = True
    while changed:
        changed = False
        for row in entries.values():
            if row.get("status") == "addressed" and any(
                entries.get(dependency, {}).get("status") != "addressed"
                for dependency in row.get("depends_on", [])
            ):
                row["reported_status"] = "addressed"
                row["status"] = "blocked"
                row["justification_status"] = "prerequisite_unavailable_or_invalidated"
                changed = True


def ledger_projection(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Read-only graph/count projection; no automatic closure or research ranking."""
    counts = dict.fromkeys(sorted(STATES), 0)
    reported_counts = dict.fromkeys(sorted(STATES), 0)
    by_id = {item["obligation_id"]: item for item in items}
    rows = []
    for item in items:
        row = dict(item)
        state = row.get("status", "unknown")
        counts[state if isinstance(state, str) and state in STATES else "unknown"] += 1
        reported = row.get("reported_status", state)
        reported_counts[
            reported if isinstance(reported, str) and reported in STATES else "unknown"
        ] += 1
        dependencies = row.get("depends_on", [])
        row["blocking_dependencies"] = [
            value for value in dependencies if by_id.get(value, {}).get("status") != "addressed"
        ]
        first = row.get("first_observed_at")
        last = row.get("last_observed_at")
        row["observed_age_seconds"] = None
        if isinstance(first, str) and isinstance(last, str):
            try:
                elapsed = (
                    datetime.fromisoformat(last) - datetime.fromisoformat(first)
                ).total_seconds()
                if elapsed >= 0:
                    row["observed_age_seconds"] = elapsed
            except (ValueError, TypeError):
                pass
        row["kind"] = row.get("kind", "unknown")
        row["kind_reason"] = row.get("kind_reason", "No unambiguous typed action.")
        rows.append(row)
    return {
        "version": 2,
        "counts": counts,
        "reported_counts": reported_counts,
        "obligations": rows,
    }


def acquisition_blockers(attempts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Retain failure history and distinguish access recovery from scientific resolution."""
    groups: dict[tuple[str, str | None, str | None, str], dict[str, Any]] = {}
    # Use comparable recorded timestamps across sessions. Within a saved attempt
    # stream the persisted ordinal supplies order even when timestamps are absent.
    indexed = list(enumerate(attempts))
    timed = [
        (stamp, position, row)
        for position, row in indexed
        if (stamp := parsed_time(row.get("observed_at"))) is not None
    ]
    if len(timed) == len(indexed):
        indexed = [(position, row) for _, position, row in sorted(timed)]
    for _, attempt in indexed:
        source = attempt.get("source")
        if not isinstance(source, dict):
            continue
        identifier = source.get("id")
        if not isinstance(identifier, str) or not identifier:
            continue
        quality = source.get("extraction_quality")
        quality = quality if isinstance(quality, dict) else {}
        version = source.get("content_sha256") or source.get("sha256")
        extract = source.get("excerpt_sha256")
        version = version if isinstance(version, str) else None
        extract = extract if isinstance(extract, str) else None
        pointer = {
            "session_id": attempt.get("session_id"),
            "number": attempt.get("number"),
            "observed_at": attempt.get("observed_at"),
            "attempt_status": attempt.get("status"),
        }
        adequate = (
            source.get("status") == "retrieved"
            and not source.get("incomplete_extract")
            and quality.get("state") not in {"inadequate", "partial"}
        )
        if adequate:
            for (old_id, old_version, _, _), row in groups.items():
                if old_id != identifier:
                    continue
                previous = row["attempts"][-1]
                same_session = previous.get("session_id") == pointer["session_id"]
                previous_time = parsed_time(previous.get("observed_at"))
                current_time = parsed_time(pointer["observed_at"])
                comparable = (
                    previous_time is not None
                    and current_time is not None
                    and current_time >= previous_time
                ) or same_session
                if not comparable:
                    row["status"] = "unknown"
                    row["access_recovery"] = "chronology_unavailable"
                elif old_version is not None and version is not None and old_version != version:
                    row["access_recovery"] = "different_version_available"
                else:
                    row["status"] = "recovered"
                    row["access_recovery"] = (
                        "same_version"
                        if old_version is not None and old_version == version
                        else "version_unassessed"
                    )
                    row["recovery_attempt"] = pointer
            continue
        pending = attempt.get("status") == "pending"
        reason = source.get("reason") or quality.get("reason")
        if not isinstance(reason, str) or not reason:
            reason = (
                "pending"
                if pending
                else ("incomplete_extract" if source.get("incomplete_extract") else "unknown")
            )
        cause = hashlib.sha256(reason.encode("utf-8")).hexdigest()
        key = (identifier, version, extract, cause)
        row = groups.setdefault(
            key,
            {
                "source_id": identifier,
                "content_sha256": version,
                "excerpt_sha256": extract,
                "cause_sha256": cause,
                "retrieval_status": source.get("retrieval_status", "unknown"),
                "quality": quality.get("state", "unknown"),
                "kind": "context_access",
                "attempts": [],
            },
        )
        row["status"] = "unknown" if pending else "blocked"
        row.pop("access_recovery", None)
        row.pop("recovery_attempt", None)
        if pointer not in row["attempts"]:
            row["attempts"].append(pointer)
    return list(groups.values())


def observed_window(sessions: list[dict[str, Any]], unavailable: int) -> dict[str, Any]:
    """Wall-clock observation envelope of actual saved session checkpoints.

    This is not active research duration. Unknown endpoints are not filled
    from the current clock, and unavailable records make the window incomplete.
    """
    starts: list[datetime] = []
    ends: list[datetime] = []
    missing = unavailable

    def parse(value: Any) -> datetime | None:
        if not isinstance(value, str):
            return None
        try:
            timestamp = datetime.fromisoformat(value)
            return timestamp if timestamp.tzinfo is not None else None
        except ValueError:
            return None

    for session in sessions:
        start = parse(session.get("created_at"))
        end = parse(session.get("updated_at"))
        if start is None or end is None or end < start:
            missing += 1
            continue
        starts.append(start)
        ends.append(end)
    return {
        "window_start": min(starts).isoformat() if starts and not missing else None,
        "window_end": max(ends).isoformat() if ends and not missing else None,
        "status": "available" if starts and not missing else "unavailable",
        "basis": "saved_session_creation_and_last_checkpoint",
        "incomplete_session_count": missing,
    }
