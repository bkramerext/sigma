"""Versioned wire and durable-record bridge for adaptive paired iteration.

The policy consumes only immutable, scoped observations. Existing session code
still owns persistence, scientific evaluation, access and dispatch authorization.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable, Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from sigma.research_adaptive_iteration import (
    CONSERVATIVE_REPEAT_MATCHING,
    DEFAULT_CANDIDATE_LIMIT,
    DEFAULT_REPEAT_LIMIT,
    POLICY_VERSION,
    AdaptivePolicy,
    AdaptiveProposal,
    CandidateReview,
    IterationObservation,
    Opportunity,
    PriorAttempt,
    question_equivalence_key,
)
from sigma.research_evidence_dependencies import blocked_outcome
from sigma.research_iteration import CandidateAction, PairObservation, ReopeningCondition

# Frozen admitted-record schema version; policy must not import provider authority.
ADMISSION_VERSION = 1


class OpportunitySuggestion(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    mode: Literal["deepen", "discriminate", "challenge", "acquire", "reframe", "integrate"]
    question: str = Field(min_length=1, max_length=1000)
    reason: str = Field(min_length=1, max_length=300)
    expected_progress: str = Field(min_length=1, max_length=300)
    dependency_request_id: str | None = Field(max_length=128)


class PriorOpportunityOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    candidate_id: str = Field(min_length=64, max_length=64)
    outcome: Literal["progress", "stalled", "answered"]
    rationale: str = Field(min_length=1, max_length=300)


def policy_config() -> dict[str, int]:
    config = {
        "candidate_limit": int(
            os.environ.get("SIGMA_RESEARCH_ITERATION_CANDIDATE_LIMIT", DEFAULT_CANDIDATE_LIMIT)
        ),
        "repeat_limit": int(
            os.environ.get("SIGMA_RESEARCH_ITERATION_REPEAT_LIMIT", DEFAULT_REPEAT_LIMIT)
        ),
        "repeat_matching": CONSERVATIVE_REPEAT_MATCHING,
    }
    AdaptivePolicy(**config)
    return config


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def _local_artifacts(record: Mapping[str, Any], strategy_id: str) -> list[dict[str, Any]]:
    return [item for item in record.get("artifacts", []) if item.get("strategy_id") == strategy_id]


def _selected(artifact: Mapping[str, Any]) -> dict[str, Any] | None:
    checkpoint = artifact.get("iteration_checkpoint") or {}
    adaptive = (checkpoint.get("proposal") or {}).get("adaptive") or {}
    selected = adaptive.get("selected")
    return selected if isinstance(selected, dict) else None


def _previous_opportunity(
    record: Mapping[str, Any], strategy_id: str, question: str
) -> dict[str, Any] | None:
    artifacts = _local_artifacts(record, strategy_id)
    if not artifacts:
        return None
    selected = _selected(artifacts[-1])
    if selected and selected.get("question") == question:
        return selected
    return None


def role_context(record: Mapping[str, Any], branch: Mapping[str, Any]) -> dict[str, Any]:
    previous = _previous_opportunity(record, branch["strategy_id"], branch["current_question"])
    revision = record.get("iteration_policy_config", {}).get("repeat_matching", 0)
    fields = ("candidate_id", "question", "expected_progress")
    if revision == CONSERVATIVE_REPEAT_MATCHING:
        fields += ("mode", "reason")
    return {
        "version": POLICY_VERSION,
        **({"repeat_matching": revision} if revision else {}),
        "previous_opportunity": {key: previous[key] for key in fields} if previous else None,
    }


CommittedPair = tuple[dict[str, Any], tuple[dict[str, Any], dict[str, Any]]]
EvidenceReader = Callable[[Mapping[str, Any]], dict[str, Any] | None]


def _longitudinal_enabled(record: Mapping[str, Any]) -> bool:
    # Preserve legacy schedules and frozen matched-arm execution profiles.
    return (
        record.get("adaptive_schedule_version") == "adaptive-schedule-v1"
        and record.get("iteration_policy_config", {}).get("repeat_matching")
        == CONSERVATIVE_REPEAT_MATCHING
        and "matched_arm_admission" not in record
    )


def _committed_pairs(
    record: Mapping[str, Any],
    pair: PairObservation,
    *,
    settled_reader: EvidenceReader | None = None,
) -> list[CommittedPair]:
    """Only unambiguous, earlier committed local pairs establish history."""
    artifacts: dict[int, list[dict[str, Any]]] = {}
    steps: dict[str, list[dict[str, Any]]] = {}
    for artifact in _local_artifacts(record, pair.scope.strategy_id):
        cycle = artifact.get("strategy_cycle")
        if (
            type(cycle) is int
            and 0 < cycle < pair.scope.cycle
            and artifact.get("session_id") == pair.scope.session_id
            and isinstance(record.get("project_id"), str)
            and artifact.get("project_id") == record.get("project_id")
        ):
            artifacts.setdefault(cycle, []).append(artifact)
    for step in record.get("steps", []):
        identifier = step.get("id")
        if isinstance(identifier, str):
            steps.setdefault(identifier, []).append(step)
    result: list[CommittedPair] = []
    for cycle, rows in sorted(artifacts.items()):
        if len(rows) != 1:
            continue
        artifact = rows[0]
        checkpoint = artifact.get("iteration_checkpoint") or {}
        accepted = []
        for role in ("investigator", "skeptic"):
            identifier = checkpoint.get(f"{role}_step_id")
            matches = steps.get(identifier, []) if isinstance(identifier, str) else []
            if len(matches) != 1:
                break
            step = matches[0]
            audit = step.get("provider_input_audit") or {}
            if "inference_admission_version" in record or "inference_admission_version" in step:
                received = (
                    step.get("inference_admission_version") == ADMISSION_VERSION
                    and record.get("inference_admission_version", ADMISSION_VERSION)
                    == ADMISSION_VERSION
                    and settled_reader is not None
                    and settled_reader(step) is not None
                )
            else:
                received = audit.get("status") == "provider_response_received"
            if (
                step.get("strategy_id") != pair.scope.strategy_id
                or step.get("cycle") != cycle
                or step.get("role") != role
                or step.get("status") != "completed"
                or step.get("attempt_status") == "not_dispatched"
                or not received
            ):
                break
            accepted.append(step)
        if len(accepted) == 2:
            result.append((artifact, (accepted[0], accepted[1])))
    return result


def _retrieval_dependencies(
    record: Mapping[str, Any],
    pair: PairObservation,
    *,
    verification_rows: tuple[dict[str, Any], ...] = (),
    history: list[CommittedPair] | None = None,
    settled_reader: EvidenceReader | None = None,
) -> tuple[dict[str, ReopeningCondition], tuple[ReopeningCondition, ...], list[Any]]:
    """Keep stable accepted delivery facts; silence is not changed evidence."""
    known: dict[str, ReopeningCondition] = {}
    latest: dict[str, tuple[ReopeningCondition, bool]] = {}
    current: set[str] = set()
    pair_rows: dict[str, set[tuple[ReopeningCondition, bool]]] = {}
    aliases: dict[str, set[str]] = {}
    step_ids = {pair.investigator.step_id, pair.skeptic.step_id}

    def observe(row: Mapping[str, Any], *, historical: bool) -> None:
        request_id = row.get("request_id")
        if not isinstance(request_id, str) or not request_id:
            return
        stable_key = row.get("dependency_key")
        fingerprint = row.get("condition_fingerprint")
        if not isinstance(stable_key, str) or not isinstance(fingerprint, str):
            # Causal IDs from older wire formats are not stable identities.
            if historical:
                return
            stable_key = request_id
            fingerprint = _digest(
                [
                    row.get("kind"),
                    row.get("status"),
                    row.get("source_digest"),
                    row.get("passage_ids", []),
                ]
            )
        if not stable_key or not fingerprint:
            return
        dep = ReopeningCondition(
            stable_key, fingerprint, "A changed or newly available evidence result"
        )
        known[request_id] = dep
        known[stable_key] = dep
        observation = (dep, blocked_outcome(row))
        if history is None:
            latest[stable_key] = observation
        else:
            pair_rows.setdefault(stable_key, set()).add(observation)
        aliases.setdefault(request_id, set()).add(stable_key)

    def commit_observations() -> None:
        # A paired delivery failure is not proof that a source vanished.
        # But neither role's successful wire proves that its peer saw it.
        # Prefer any actual incomplete delivery in the same accepted pair;
        # a later unambiguous successful pair can supersede it. The chosen
        # fingerprint is an actual observation, never an invented condition.
        for key, rows in pair_rows.items():
            latest[key] = min(rows, key=lambda row: (not row[1], row[0].condition_fingerprint))
        pair_rows.clear()

    def retrieval_facts(step: Mapping[str, Any]) -> list[dict[str, Any]]:
        if "inference_admission_version" in record or "inference_admission_version" in step:
            if (
                step.get("inference_admission_version") != ADMISSION_VERSION
                or record.get("inference_admission_version", ADMISSION_VERSION) != ADMISSION_VERSION
                or settled_reader is None
            ):
                return []
            evidence = settled_reader(step)
            return evidence["context_retrieval_outcomes"] if evidence is not None else []
        audit = step.get("provider_input_audit") or {}
        return audit.get("context_retrieval_outcomes", [])

    for _, steps in history or []:
        for step in steps:
            for row in retrieval_facts(step):
                observe(row, historical=True)
        commit_observations()

    for step in record.get("steps", []):
        if step.get("id") not in step_ids:
            continue
        retrieval = retrieval_facts(step)
        # Verification facts have already been validated against the accepted
        # Skeptic wire at the orchestration boundary, not taken from raw audit.
        verification = verification_rows if step.get("id") == pair.skeptic.step_id else ()
        for row in [*retrieval, *verification]:
            observe(row, historical=False)
    if history is not None:
        current = {dep.condition_fingerprint for rows in pair_rows.values() for dep, _ in rows}
        commit_observations()
        for key, (dep, _) in latest.items():
            known[key] = dep
        # A fresh accepted observation of the same stable dependency supersedes
        # every older causal alias. Ambiguous aliases confer no authority.
        for request_id, keys in aliases.items():
            if len(keys) == 1:
                known[request_id] = latest[next(iter(keys))][0]
            else:
                known.pop(request_id, None)
    blocked = tuple(dep for dep, is_blocked in latest.values() if is_blocked)
    # Historical blockers affect feasibility, not the current-pair evidence
    # fingerprint used to compare actual scientific opportunities.
    if history is None:
        current = {dep.condition_fingerprint for dep, _ in latest.values()}
    evidence = sorted(current)
    return known, blocked, evidence


def _historical_dependencies(
    history: list[CommittedPair],
    blocked: tuple[ReopeningCondition, ...],
    question: str,
) -> tuple[ReopeningCondition, ...]:
    """Carry an exact blocked question binding, never infer semantic similarity."""
    by_key = {dep.dependency_id: dep for dep in blocked}
    matches: set[ReopeningCondition] = set()
    for artifact, steps in history:
        checkpoint = ((artifact.get("iteration_checkpoint") or {}).get("proposal") or {}).get(
            "adaptive"
        ) or {}
        if checkpoint.get("basis_step_ids") != [step["id"] for step in steps]:
            continue
        blocked_ids = {
            row.get("candidate_id")
            for row in checkpoint.get("reviews", [])
            if row.get("disposition") == "blocked"
        }
        for candidate in checkpoint.get("candidates", []):
            previous_question = candidate.get("question")
            dependency = candidate.get("dependency")
            if (
                candidate.get("candidate_id") not in blocked_ids
                or not isinstance(previous_question, str)
                or question_equivalence_key(previous_question) != question_equivalence_key(question)
                or not isinstance(dependency, dict)
            ):
                continue
            for requirement in [dependency, *candidate.get("required_blockers", [])]:
                if not isinstance(requirement, dict):
                    continue
                identifier = requirement.get("dependency_id")
                dep = by_key.get(identifier) if isinstance(identifier, str) else None
                if dep is not None:
                    matches.add(dep)
    # Retain separate bindings for the same proposition. Never erase all
    # dependencies because an unstructured question is ambiguous.
    return tuple(sorted(matches, key=lambda dep: dep.dependency_id))


def _attempts(
    record: Mapping[str, Any],
    branch: Mapping[str, Any],
    output: Mapping[str, Any],
    *,
    strict: bool = False,
) -> tuple[tuple[PriorAttempt, ...], dict[str, Any] | None]:
    attempts = []
    previous_selected = None
    for artifact in _local_artifacts(record, branch["strategy_id"]):
        adaptive = ((artifact.get("iteration_checkpoint") or {}).get("proposal") or {}).get(
            "adaptive"
        ) or {}
        attempt = adaptive.get("attempt")
        if isinstance(attempt, dict):
            # Bind semantic matching to the actual previously selected opportunity,
            # not to a new question or fingerprint asserted by an agent.
            if (
                previous_selected
                and attempt.get("candidate_id") == previous_selected.get("candidate_id")
                and attempt.get("identity") == previous_selected.get("identity")
            ):
                attempts.append(
                    PriorAttempt(
                        attempt["identity"],
                        attempt["outcome"],
                        branch["strategy_id"],
                        previous_selected["question"],
                        previous_selected["condition_fingerprint"],
                        previous_selected["mode"],
                        previous_selected["expected_progress"],
                        (previous_selected.get("dependency") or {}).get("dependency_id"),
                        (previous_selected.get("dependency") or {}).get("condition_fingerprint"),
                    )
                )
            elif not strict:
                attempts.append(PriorAttempt(attempt["identity"], attempt["outcome"]))
        previous_selected = _selected(artifact)
    reported = output.get("prior_opportunity_outcome")
    previous = _previous_opportunity(record, branch["strategy_id"], branch["current_question"])
    current = None
    if isinstance(reported, dict) and previous:
        validated = PriorOpportunityOutcome.model_validate(reported)
        if validated.candidate_id == previous["candidate_id"]:
            current = {
                "identity": previous["identity"],
                "candidate_id": validated.candidate_id,
                "outcome": validated.outcome,
                "rationale": validated.rationale,
                "provenance": "skeptic_report_not_independent_verification",
            }
            attempts.append(
                PriorAttempt(
                    current["identity"],
                    validated.outcome,
                    branch["strategy_id"],
                    previous["question"],
                    previous["condition_fingerprint"],
                    previous["mode"],
                    previous["expected_progress"],
                    (previous.get("dependency") or {}).get("dependency_id"),
                    (previous.get("dependency") or {}).get("condition_fingerprint"),
                )
            )
    return tuple(attempts), current


def _cited_evidence(investigation: Mapping[str, Any], output: Mapping[str, Any]) -> list[str]:
    """Only explicit evidence references in the accepted outputs, not new prose.

    Existing role validation checks citation permissions before acceptance.
    A changed eligible artifact, passage or computation reference reopens
    attention conservatively; absence does not establish scientific closure.
    """
    references: set[str] = set()
    for role_output in (investigation, output):
        for citation in role_output.get("computational_citations", []):
            references.add(_digest(["computation", citation]))
        for key in ("reasoning_steps", "reasoning_assessments"):
            for row in role_output.get(key, []):
                for field in ("basis_artifact_ids", "basis_passage_ids"):
                    for identifier in row.get(field, []):
                        references.add(_digest([field, identifier]))
    return sorted(references)


def _has_pending_priority(record: Mapping[str, Any], pair: PairObservation) -> bool:
    return any(
        intervention.get("kind") == "priority"
        and intervention.get("status") not in ("rejected", "superseded")
        and isinstance(intervention.get("text"), str)
        and intervention["text"].strip()
        and any(
            delivery.get("strategy_id") == pair.scope.strategy_id
            and delivery.get("role") == "investigator"
            and delivery.get("status") == "queued"
            for delivery in intervention.get("deliveries", [])
        )
        for intervention in record.get("interventions", [])
    )


def require_settled_pair(
    record: Mapping[str, Any], pair: PairObservation, settled_reader: EvidenceReader | None
) -> None:
    if "inference_admission_version" in record:
        for role, identifier in (
            ("investigator", pair.investigator.step_id),
            ("skeptic", pair.skeptic.step_id),
        ):
            matches = [step for step in record.get("steps", []) if step.get("id") == identifier]
            if (
                len(matches) != 1
                or record.get("inference_admission_version") != ADMISSION_VERSION
                or matches[0].get("inference_admission_version") != ADMISSION_VERSION
                or matches[0].get("role") != role
                or matches[0].get("strategy_id") != pair.scope.strategy_id
                or matches[0].get("cycle") != pair.scope.cycle
                or settled_reader is None
                or settled_reader(matches[0]) is None
            ):
                raise ValueError("Adaptive pair lacks exact settled role evidence")


def build_checkpoint(
    record: Mapping[str, Any],
    branch: Mapping[str, Any],
    pair: PairObservation,
    investigation: Mapping[str, Any],
    output: Mapping[str, Any],
    *,
    verification_rows: tuple[dict[str, Any], ...] = (),
    settled_reader: EvidenceReader | None = None,
) -> dict[str, Any]:
    if (
        branch["strategy_id"] != pair.scope.strategy_id
        or record.get("id", pair.scope.session_id) != pair.scope.session_id
        or branch.get("cycle", pair.scope.cycle) != pair.scope.cycle
    ):
        raise ValueError("Foreign or stale adaptive pair")
    config = record["iteration_policy_config"]
    policy = AdaptivePolicy(**config)
    revised = policy.repeat_matching == CONSERVATIVE_REPEAT_MATCHING
    longitudinal = _longitudinal_enabled(record)
    require_settled_pair(record, pair, settled_reader)
    history = _committed_pairs(record, pair, settled_reader=settled_reader) if longitudinal else []
    known, blocked, evidence = _retrieval_dependencies(
        record,
        pair,
        verification_rows=verification_rows,
        history=history if longitudinal else None,
        settled_reader=settled_reader,
    )
    condition = _digest(
        {
            "problem": record.get("problem"),
            "assumptions": investigation.get("assumptions", []),
            "reviewed_assumptions": output.get("assumptions_reviewed", []),
            "evidence": evidence,
            **({"cited_evidence": _cited_evidence(investigation, output)} if revised else {}),
        }
    )
    attempts, attempt = _attempts(record, branch, output, strict=revised)
    candidates: list[Opportunity] = []
    seen: set[str] = set()
    required_blockers: dict[str, set[ReopeningCondition]] = {}
    blocked_set = set(blocked)

    def add(
        mode: Any,
        question: str,
        reason: str,
        expected: str,
        source: str,
        dependency: ReopeningCondition | None = None,
        requirements: tuple[ReopeningCondition, ...] = (),
    ) -> None:
        if not question.strip() or (not longitudinal and len(candidates) >= policy.candidate_limit):
            return
        candidate = Opportunity(
            CandidateAction(pair.scope, source, mode, question, dependency),
            reason,
            expected,
            condition,
            policy.repeat_matching,
        )
        if requirements:
            required_blockers.setdefault(candidate.identity, set()).update(requirements)
        if candidate.identity in seen:
            return
        seen.add(candidate.identity)
        candidates.append(candidate)

    def add_with_history(
        mode: Any,
        question: str,
        reason: str,
        expected: str,
        source: str,
        dependency: ReopeningCondition | None = None,
    ) -> None:
        carried = set(_historical_dependencies(history, blocked, question)) if history else set()
        if dependency is not None and dependency in blocked_set:
            carried.add(dependency)
        if carried:
            # A new available dependency cannot discharge a different prior
            # prerequisite. One candidate represents the conjunction; the
            # policy sees a real blocked member, and all members are retained.
            requirements = tuple(sorted(carried, key=lambda dep: dep.dependency_id))
            add(mode, question, reason, expected, source, requirements[0], requirements)
        else:
            add(mode, question, reason, expected, source, dependency)

    # Do not let an unstructured fallback erase an explicit evidence dependency.
    structured_questions = {
        suggestion.question.strip()
        for role_output in (output, investigation)
        for raw in role_output.get("next_opportunities", [])[:2]
        if (suggestion := OpportunitySuggestion.model_validate(raw)).dependency_request_id
    }
    structured_keys = {question_equivalence_key(item) for item in structured_questions}

    def requires_dependency(question: str) -> bool:
        return question.strip() in structured_questions or (
            revised and question_equivalence_key(question) in structured_keys
        )

    feedback = output.get("computation_feedback")
    if (
        isinstance(feedback, dict)
        and feedback.get("next_test") == output.get("next_question")
        and not requires_dependency(str(feedback.get("next_test", "")))
    ):
        add_with_history(
            "discriminate",
            feedback["next_test"],
            "Evidence-linked computational follow-up",
            "Execute or analyze the specified test",
            pair.skeptic.step_id,
        )
    for row, source in (
        (output, pair.skeptic.step_id),
        (investigation, pair.investigator.step_id),
    ):
        for raw in row.get("next_opportunities", [])[:2]:
            suggestion = OpportunitySuggestion.model_validate(raw)
            dependency = known.get(suggestion.dependency_request_id or "")
            # An unrecognized request ID cannot confer evidence access or prove
            # that an action is feasible. Retain the raw suggestion in the role.
            if suggestion.dependency_request_id and dependency is None:
                continue
            if revised and dependency is None and requires_dependency(suggestion.question):
                continue
            add_with_history(
                suggestion.mode,
                suggestion.question,
                suggestion.reason,
                suggestion.expected_progress,
                source,
                dependency,
            )
    question = output.get("next_question", "")
    carried = (
        _historical_dependencies(history, blocked, question) if history and question.strip() else ()
    )
    # An explicit no-progress stop may contain an administrative next_question
    # (e.g. defer until evidence arrives). It is not a new scientific action.
    # Explicit structured alternatives and computation-linked tests still compete.
    administrative_stop = (
        longitudinal
        and output.get("assessment") == "stop"
        and output.get("stop_reason") == "no_progress"
    )
    if (
        question.strip()
        and not requires_dependency(question)
        and (carried or not administrative_stop)
    ):
        add_with_history(
            "deepen",
            question,
            "Skeptic's existing next-question recommendation",
            "Address the specific outstanding research step",
            pair.skeptic.step_id,
        )
    redirect = output.get("stop_reason") == "no_progress"
    supervisor_redirect = any(
        review.get("strategy_id") == pair.scope.strategy_id
        and review.get("cycle") == pair.scope.cycle - 1
        and review.get("status") == "completed"
        and (review.get("assessment") or {}).get("action") == "redirect"
        for review in record.get("supervisor_reviews", [])
    )
    if revised and (
        record.get("session_settings", {}).get("supervisor_mode") == "none"
        or _has_pending_priority(record, pair)
    ):
        supervisor_redirect = False
    redirect = redirect or supervisor_redirect

    def observation(items: list[Opportunity]) -> IterationObservation:
        return IterationObservation(
            pair,
            tuple(items),
            attempts,
            blocked,
            output.get("objective_status") == "achieved",
            condition,
            redirect,
        )

    if longitudinal and len(candidates) > policy.candidate_limit:
        # There are at most six distinct role suggestions, independent of
        # historical dependency count. Preserve the best feasible candidate
        # even with a deliberately small configured diagnostic candidate cap.
        full = AdaptivePolicy(
            candidate_limit=len(candidates),
            repeat_limit=policy.repeat_limit,
            repeat_matching=policy.repeat_matching,
        ).propose(observation(candidates))
        retained = candidates[: policy.candidate_limit]
        keep = full.selected
        if keep is None and full.reopening is not None:
            keep = next(
                (item for item in candidates if item.action.reopening == full.reopening), None
            )
        if keep is not None and keep not in retained:
            retained[-1] = keep
        candidates = [item for item in candidates if item in retained]
    proposal = policy.propose(observation(candidates))
    selected = proposal.selected

    def serialize(item: Opportunity) -> dict[str, Any]:
        requirements = required_blockers.get(item.identity, set())
        return {
            **(
                {
                    "required_blockers": [
                        {
                            "dependency_id": dep.dependency_id,
                            "condition_fingerprint": dep.condition_fingerprint,
                            "description": dep.description,
                        }
                        for dep in sorted(requirements, key=lambda dep: dep.dependency_id)
                    ]
                }
                if len(requirements) > 1
                else {}
            ),
            "candidate_id": item.candidate_id,
            "identity": item.identity,
            "source_step_id": item.action.source_step_id,
            "mode": item.action.mode,
            "question": item.action.question,
            "reason": item.reason,
            "expected_progress": item.expected_progress,
            "condition_fingerprint": item.condition_fingerprint,
            "dependency": (
                {
                    "dependency_id": item.action.reopening.dependency_id,
                    "condition_fingerprint": item.action.reopening.condition_fingerprint,
                    "description": item.action.reopening.description,
                }
                if item.action.reopening
                else None
            ),
        }

    return {
        "policy_version": POLICY_VERSION,
        "candidate_limit": policy.candidate_limit,
        "repeat_limit": policy.repeat_limit,
        **({"repeat_matching": policy.repeat_matching} if revised else {}),
        "selected": serialize(selected) if selected else None,
        "candidates": [serialize(item) for item in candidates],
        "reviews": [
            {"candidate_id": review.candidate_id, "disposition": review.disposition}
            for review in proposal.reviews
        ],
        "reason": proposal.reason,
        "terminal_reason": proposal.terminal_reason,
        "reopening": (
            {
                "dependency_id": proposal.reopening.dependency_id,
                "condition_fingerprint": proposal.reopening.condition_fingerprint,
                "description": proposal.reopening.description,
            }
            if proposal.reopening
            else None
        ),
        "attempt": attempt,
        **(
            {"unstructured_stop_disposition": "administrative_no_progress"}
            if administrative_stop and question.strip() and not carried
            else {}
        ),
        "basis_step_ids": [pair.investigator.step_id, pair.skeptic.step_id],
    }


def _restore_opportunity(
    pair: PairObservation, saved: Mapping[str, Any], revision: int = 0
) -> Opportunity:
    source = saved["source_step_id"]
    if source not in (pair.investigator.step_id, pair.skeptic.step_id):
        raise ValueError("Foreign selected opportunity source")
    dependency = saved.get("dependency")
    opportunity = Opportunity(
        CandidateAction(
            pair.scope,
            source,
            saved["mode"],
            saved["question"],
            ReopeningCondition(**dependency) if dependency else None,
        ),
        saved["reason"],
        saved["expected_progress"],
        saved["condition_fingerprint"],
        revision,
    )
    if (
        opportunity.identity != saved["identity"]
        or opportunity.candidate_id != saved["candidate_id"]
    ):
        raise ValueError("Saved opportunity identity is inconsistent")
    return opportunity


def selected_question(pair: PairObservation, checkpoint: Mapping[str, Any]) -> str | None:
    """Validate the saved proposal without reranking or calling a provider."""
    if checkpoint.get("policy_version") != POLICY_VERSION or checkpoint.get("basis_step_ids") != [
        pair.investigator.step_id,
        pair.skeptic.step_id,
    ]:
        raise ValueError("Foreign adaptive iteration proposal")
    selected = checkpoint.get("selected")
    revision = checkpoint.get("repeat_matching", 0)
    if type(revision) is not int or revision not in (0, CONSERVATIVE_REPEAT_MATCHING):
        raise ValueError("Unknown saved repeat matching revision")
    if revision == CONSERVATIVE_REPEAT_MATCHING:
        policy = AdaptivePolicy(
            candidate_limit=checkpoint["candidate_limit"],
            repeat_limit=checkpoint["repeat_limit"],
            repeat_matching=checkpoint["repeat_matching"],
        )
        raw_candidates = checkpoint["candidates"]
        if not isinstance(raw_candidates, list) or len(raw_candidates) > policy.candidate_limit:
            raise ValueError("Saved candidate cap exceeded")
        candidates = tuple(_restore_opportunity(pair, item, revision) for item in raw_candidates)
        ids = [item.candidate_id for item in candidates]
        reviews = tuple(CandidateReview(**row) for row in checkpoint["reviews"])
        if [row.candidate_id for row in reviews] != ids:
            raise ValueError("Saved candidate reviews do not match candidates")
        if selected is not None and selected not in raw_candidates:
            raise ValueError("Saved selected opportunity is not a candidate")
        for row, item, review in zip(raw_candidates, candidates, reviews, strict=True):
            if "required_blockers" not in row:
                continue
            raw_requirements = row["required_blockers"]
            if not isinstance(raw_requirements, list) or len(raw_requirements) < 2:
                raise ValueError("Invalid saved blocker group")
            requirements = tuple(ReopeningCondition(**dep) for dep in raw_requirements)
            keys = [dep.dependency_id for dep in requirements]
            if (
                keys != sorted(set(keys))
                or item.action.reopening != requirements[0]
                or review.disposition != "blocked"
            ):
                raise ValueError("Saved blocker group is inconsistent")
        reopening = checkpoint.get("reopening")
        proposal = AdaptiveProposal(
            pair,
            _restore_opportunity(pair, selected, revision) if selected is not None else None,
            checkpoint["reason"],
            reviews,
            checkpoint.get("terminal_reason"),
            ReopeningCondition(**reopening) if reopening is not None else None,
        )
        return proposal.selected.action.question if proposal.selected else None
    if selected is None:
        return None
    if not isinstance(selected, dict) or selected not in checkpoint.get("candidates", []):
        raise ValueError("Saved selected opportunity is not a candidate")
    opportunity = _restore_opportunity(pair, selected)
    if not any(
        row.get("candidate_id") == opportunity.candidate_id and row.get("disposition") == "selected"
        for row in checkpoint.get("reviews", [])
    ):
        raise ValueError("Saved opportunity selection is inconsistent")
    return opportunity.action.question


def diagnostic_message(checkpoint: Mapping[str, Any], artifact_id: str) -> str:
    """Describe a validated saved selection, not research quality or proof."""
    selected = checkpoint["selected"]
    reviews = (
        ", ".join(f"{row['candidate_id']}={row['disposition']}" for row in checkpoint["reviews"])
        or "none"
    )
    attempt = checkpoint.get("attempt")
    observed = attempt["outcome"] if attempt else "unassessed"
    return (
        f"Adaptive {checkpoint['policy_version']} revision {checkpoint['repeat_matching']}; "
        f"artifact {artifact_id}; accepted steps {', '.join(checkpoint['basis_step_ids'])}; "
        f"selected {selected['candidate_id'] if selected else 'none'} "
        f"mode {selected['mode'] if selected else 'defer'}; "
        f"reason {checkpoint['reason']}; terminal {checkpoint['terminal_reason'] or 'none'}; "
        f"reviews [{reviews}]; prior observed outcome {observed} "
        "(Skeptic report, not independent verification); selected target is projected, "
        "not an established result."
    )
