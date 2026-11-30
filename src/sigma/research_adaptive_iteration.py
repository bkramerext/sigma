"""Deterministic opportunity selection for existing paired research (#978).

This module has no provider, ledger, or scheduler authority. Candidate quality
labels are proposals by researchers, not independent scientific assessments.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from typing import Literal

from sigma.research_iteration import CandidateAction, PairObservation, ReopeningCondition

POLICY_VERSION = "adaptive-v1"
DEFAULT_CANDIDATE_LIMIT = 6
DEFAULT_REPEAT_LIMIT = 1
# Saved configurations lacking this field retain exact-text matching.
CONSERVATIVE_REPEAT_MATCHING = 1

Disposition = Literal["selected", "blocked", "answered", "repeated", "lower_priority"]
TerminalReason = Literal["objective_reported", "evidence_unavailable", "exhausted"]
AttemptOutcome = Literal["progress", "stalled", "answered"]


@dataclass(frozen=True, slots=True)
class Opportunity:
    action: CandidateAction
    reason: str
    expected_progress: str
    condition_fingerprint: str
    identity_revision: int = 0

    def __post_init__(self) -> None:
        if type(self.identity_revision) is not int or self.identity_revision not in (
            0,
            CONSERVATIVE_REPEAT_MATCHING,
        ):
            raise ValueError("Unknown opportunity identity revision")
        if not isinstance(self.action, CandidateAction):
            raise TypeError("Opportunity requires a typed candidate")
        for value in (self.reason, self.expected_progress, self.condition_fingerprint):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("Opportunity requires a reason, target and condition")
        if self.action.mode == "defer":
            raise ValueError("Deferral is an outcome, not a research action")

    @property
    def identity(self) -> str:
        # Exact scoped question: do not case-fold mathematical variables or
        # normalize internal whitespace in code. Semantic equivalence is not
        # established by a string heuristic.
        text = (
            f"{self.action.scope.strategy_id}\x00{self.action.question.strip()}\x00"
            f"{self.condition_fingerprint}"
        )
        if self.identity_revision == CONSERVATIVE_REPEAT_MATCHING:
            dependency = self.action.reopening
            text += (
                f"\x00dependency\x00{dependency.dependency_id}\x00"
                f"{dependency.condition_fingerprint}"
                if dependency
                else "\x00no-dependency"
            )
        return sha256(text.encode()).hexdigest()

    @property
    def candidate_id(self) -> str:
        text = f"{self.identity}\x00{self.action.source_step_id}\x00{self.action.mode}"
        return sha256(text.encode()).hexdigest()


def question_equivalence_key(question: str) -> tuple[str, str]:
    """Only equate a small set of equivalent task frames, not scientific text.

    Preserve the entire case-sensitive proposition, including negation,
    quantifiers, variables, punctuation and assumptions. No fuzzy similarity,
    token removal, synonym substitution inside a proposition, or model call.
    """
    question = question.strip()
    for prefix in ("Check whether ", "Determine whether ", "Test whether "):
        if question.startswith(prefix):
            return ("whether", question[len(prefix) :])
    for prefix in ("Check ", "Examine "):
        if question.startswith(prefix):
            return ("inspect", question[len(prefix) :])
    return ("exact", question)


@dataclass(frozen=True, slots=True)
class PriorAttempt:
    identity: str
    outcome: AttemptOutcome
    strategy_id: str | None = None
    question: str | None = None
    condition_fingerprint: str | None = None
    mode: str | None = None
    expected_progress: str | None = None
    dependency_id: str | None = None
    dependency_fingerprint: str | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.identity, str)
            or not self.identity.strip()
            or self.outcome not in ("progress", "stalled", "answered")
        ):
            raise ValueError("Invalid prior research attempt")
        metadata = (
            self.strategy_id,
            self.question,
            self.condition_fingerprint,
            self.mode,
            self.expected_progress,
        )
        if any(value is not None for value in metadata) and not all(
            isinstance(value, str) and value.strip() for value in metadata
        ):
            raise ValueError("Prior equivalence requires complete scoped provenance")
        dependency = (self.dependency_id, self.dependency_fingerprint)
        if any(value is not None for value in dependency) and (
            self.strategy_id is None
            or not all(isinstance(value, str) and value.strip() for value in dependency)
        ):
            raise ValueError("Prior dependency requires complete scoped provenance")

    def matches(self, item: Opportunity, *, equivalence: bool) -> bool:
        if self.strategy_id is not None and (
            self.strategy_id != item.action.scope.strategy_id
            or self.condition_fingerprint != item.condition_fingerprint
        ):
            return False
        if equivalence and self.strategy_id is not None:
            dep = item.action.reopening
            if (self.dependency_id, self.dependency_fingerprint) != (
                dep.dependency_id if dep else None,
                dep.condition_fingerprint if dep else None,
            ):
                return False
        if self.identity == item.identity:
            return (
                not equivalence
                or self.mode is None
                or (
                    self.mode == item.action.mode
                    and self.expected_progress == item.expected_progress
                )
            )
        return bool(
            equivalence
            and self.strategy_id == item.action.scope.strategy_id
            and self.condition_fingerprint == item.condition_fingerprint
            and self.mode == item.action.mode
            and self.expected_progress == item.expected_progress
            and self.question is not None
            and question_equivalence_key(self.question)
            == question_equivalence_key(item.action.question)
        )


@dataclass(frozen=True, slots=True)
class IterationObservation:
    pair: PairObservation
    candidates: tuple[Opportunity, ...]
    prior_attempts: tuple[PriorAttempt, ...]
    blocked_dependencies: tuple[ReopeningCondition, ...]
    objective_reported: bool
    condition_fingerprint: str
    process_redirect: bool = False

    def __post_init__(self) -> None:
        if (
            not isinstance(self.pair, PairObservation)
            or not isinstance(self.condition_fingerprint, str)
            or not self.condition_fingerprint.strip()
        ):
            raise ValueError("Invalid scoped iteration observation")
        if any(
            type(value) is not tuple
            for value in (self.candidates, self.prior_attempts, self.blocked_dependencies)
        ):
            raise TypeError("Iteration observations require immutable collections")
        if type(self.objective_reported) is not bool or type(self.process_redirect) is not bool:
            raise TypeError("Process observations require boolean flags")
        source_ids = {self.pair.investigator.step_id, self.pair.skeptic.step_id}
        for candidate in self.candidates:
            if not isinstance(candidate, Opportunity) or (
                candidate.action.scope != self.pair.scope
                or candidate.action.source_step_id not in source_ids
            ):
                raise ValueError("Foreign or invalid research opportunity")
        if not all(isinstance(item, PriorAttempt) for item in self.prior_attempts):
            raise TypeError("Invalid prior attempts")
        if not all(isinstance(item, ReopeningCondition) for item in self.blocked_dependencies):
            raise TypeError("Invalid dependency observations")


@dataclass(frozen=True, slots=True)
class CandidateReview:
    candidate_id: str
    disposition: Disposition

    def __post_init__(self) -> None:
        if (
            not isinstance(self.candidate_id, str)
            or not self.candidate_id.strip()
            or self.disposition
            not in ("selected", "blocked", "answered", "repeated", "lower_priority")
        ):
            raise ValueError("Invalid candidate review")


@dataclass(frozen=True, slots=True)
class AdaptiveProposal:
    pair: PairObservation
    selected: Opportunity | None
    reason: str
    reviews: tuple[CandidateReview, ...]
    terminal_reason: TerminalReason | None = None
    reopening: ReopeningCondition | None = None
    policy_version: str = POLICY_VERSION

    def __post_init__(self) -> None:
        if (
            not isinstance(self.pair, PairObservation)
            or type(self.reviews) is not tuple
            or not all(isinstance(row, CandidateReview) for row in self.reviews)
            or len({row.candidate_id for row in self.reviews}) != len(self.reviews)
            or self.policy_version != POLICY_VERSION
        ):
            raise ValueError("Invalid adaptive proposal")
        selected_ids = [row.candidate_id for row in self.reviews if row.disposition == "selected"]
        if self.selected is not None:
            if (
                not isinstance(self.selected, Opportunity)
                or self.selected.action.scope != self.pair.scope
                or self.selected.action.source_step_id
                not in (self.pair.investigator.step_id, self.pair.skeptic.step_id)
                or selected_ids != [self.selected.candidate_id]
                or self.reason != "feasible_priority"
                or self.terminal_reason is not None
                or self.reopening is not None
            ):
                raise ValueError("Invalid selected adaptive proposal")
        elif (
            selected_ids
            or self.reason != "no_feasible_candidate"
            or self.terminal_reason
            not in ("objective_reported", "evidence_unavailable", "exhausted")
            or not isinstance(self.reopening, ReopeningCondition)
        ):
            raise ValueError("Invalid terminal adaptive proposal")


@dataclass(frozen=True, slots=True)
class AdaptivePolicy:
    """Small inspectable rule set; no extra model evaluation or reward score."""

    candidate_limit: int = DEFAULT_CANDIDATE_LIMIT
    repeat_limit: int = DEFAULT_REPEAT_LIMIT
    repeat_matching: int = 0

    def __post_init__(self) -> None:
        if type(self.candidate_limit) is not int or not 1 <= self.candidate_limit <= 12:
            raise ValueError("Candidate limit must be between 1 and 12")
        if type(self.repeat_limit) is not int or not 1 <= self.repeat_limit <= 4:
            raise ValueError("Repeat limit must be between 1 and 4")
        if type(self.repeat_matching) is not int or self.repeat_matching not in (
            0,
            CONSERVATIVE_REPEAT_MATCHING,
        ):
            raise ValueError("Unknown repeat matching revision")

    def propose(self, observation: IterationObservation) -> AdaptiveProposal:
        if len(observation.candidates) > self.candidate_limit:
            raise ValueError("Research opportunity limit exceeded")
        if len({item.candidate_id for item in observation.candidates}) != len(
            observation.candidates
        ):
            raise ValueError("Duplicate candidate identities")
        rejected: dict[str, Disposition] = {}
        feasible: list[Opportunity] = []
        blocked: list[ReopeningCondition] = []
        dependencies = {
            (item.dependency_id, item.condition_fingerprint)
            for item in observation.blocked_dependencies
        }
        for item in observation.candidates:
            dep = item.action.reopening
            attempts = [
                prior
                for prior in observation.prior_attempts
                if prior.matches(item, equivalence=bool(self.repeat_matching))
            ]
            if dep is not None and (dep.dependency_id, dep.condition_fingerprint) in dependencies:
                rejected[item.candidate_id] = "blocked"
                blocked.append(dep)
            elif any(prior.outcome == "answered" for prior in attempts):
                rejected[item.candidate_id] = "answered"
            elif sum(prior.outcome == "stalled" for prior in attempts) >= self.repeat_limit:
                rejected[item.candidate_id] = "repeated"
            else:
                feasible.append(item)

        # A specific discriminating test or challenge takes priority over
        # routine deepening; otherwise favor focused progress over novelty.
        # A trusted process redirection can favor a genuinely new alternative,
        # but never supplies scientific content or overrides a dependency.
        order = (
            ("discriminate", "challenge", "reframe", "deepen", "acquire", "integrate")
            if observation.process_redirect
            else ("discriminate", "challenge", "deepen", "acquire", "integrate", "reframe")
        )
        chosen = min(feasible, key=lambda item: order.index(item.action.mode), default=None)
        for item in feasible:
            rejected[item.candidate_id] = "selected" if item is chosen else "lower_priority"
        reviews = tuple(
            CandidateReview(item.candidate_id, rejected[item.candidate_id])
            for item in observation.candidates
        )
        if chosen is not None:
            return AdaptiveProposal(observation.pair, chosen, "feasible_priority", reviews)
        if blocked:
            return AdaptiveProposal(
                observation.pair,
                None,
                "no_feasible_candidate",
                reviews,
                "evidence_unavailable",
                blocked[0],
            )
        return AdaptiveProposal(
            observation.pair,
            None,
            "no_feasible_candidate",
            reviews,
            "objective_reported" if observation.objective_reported else "exhausted",
            ReopeningCondition(
                "research-state",
                observation.condition_fingerprint,
                "New evidence or a genuinely new actionable research opportunity",
            ),
        )
