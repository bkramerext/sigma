"""Pure paired research iteration policy and immutable input contracts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

LEGACY_VERSION = "legacy-v1"
CONTRACT_VERSION = "paired-v1"


def _required(value: str) -> None:
    if type(value) is not str or not value.strip():
        raise ValueError("Missing iteration identity or question")


@dataclass(frozen=True, slots=True)
class Scope:
    session_id: str
    strategy_id: str
    cycle: int

    def __post_init__(self) -> None:
        _required(self.session_id)
        _required(self.strategy_id)
        if type(self.cycle) is not int or self.cycle < 1:
            raise ValueError("Invalid iteration cycle")


@dataclass(frozen=True, slots=True)
class AcceptedRole:
    scope: Scope
    role: str
    step_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.scope, Scope):
            raise TypeError("Accepted role requires a typed scope")
        _required(self.step_id)
        if self.role not in ("investigator", "skeptic"):
            raise ValueError("Invalid paired role")


@dataclass(frozen=True, slots=True)
class PairObservation:
    scope: Scope
    investigator: AcceptedRole
    skeptic: AcceptedRole

    def __post_init__(self) -> None:
        if not isinstance(self.scope, Scope) or not all(
            isinstance(role, AcceptedRole) for role in (self.investigator, self.skeptic)
        ):
            raise TypeError("Pair requires typed accepted roles and scope")
        if (
            self.investigator.scope != self.scope
            or self.skeptic.scope != self.scope
            or self.investigator.role != "investigator"
            or self.skeptic.role != "skeptic"
            or self.investigator.step_id == self.skeptic.step_id
        ):
            raise ValueError("Invalid or foreign accepted pair")


@dataclass(frozen=True, slots=True)
class LegacyInput:
    pair: PairObservation
    assessment: str
    stop_reason: str
    next_question: str
    obligations: tuple[str, ...]
    cycle_limit: int
    calls_used: int
    call_limit: int

    def __post_init__(self) -> None:
        if not isinstance(self.pair, PairObservation):
            raise TypeError("Iteration requires a typed pair")
        if (
            type(self.obligations) is not tuple
            or any(type(item) is not str for item in self.obligations)
            or type(self.next_question) is not str
            or self.assessment not in ("continue", "revise", "stop")
            or self.stop_reason
            not in (
                "decisive_counterexample",
                "productive_conclusion",
                "no_progress",
                "recoverable_objection",
                "unresolved",
            )
            or any(
                type(value) is not int or value < 0
                for value in (self.cycle_limit, self.calls_used, self.call_limit)
            )
        ):
            raise ValueError("Invalid iteration observation")


ActionMode = Literal[
    "deepen", "discriminate", "challenge", "acquire", "reframe", "integrate", "defer"
]


@dataclass(frozen=True, slots=True)
class ReopeningCondition:
    """An attention dependency, never a finding or scientific disposition."""

    dependency_id: str
    condition_fingerprint: str
    description: str

    def __post_init__(self) -> None:
        for value in (self.dependency_id, self.condition_fingerprint, self.description):
            _required(value)


@dataclass(frozen=True, slots=True)
class CandidateAction:
    scope: Scope
    source_step_id: str
    mode: ActionMode
    question: str
    reopening: ReopeningCondition | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.scope, Scope) or (
            self.reopening is not None and not isinstance(self.reopening, ReopeningCondition)
        ):
            raise TypeError("Candidate requires typed scope and reopening condition")
        _required(self.source_step_id)
        _required(self.question)
        if self.mode not in (
            "deepen",
            "discriminate",
            "challenge",
            "acquire",
            "reframe",
            "integrate",
            "defer",
        ):
            raise ValueError("Unknown research action mode")
        if self.mode == "defer" and self.reopening is None:
            raise ValueError("Deferred action requires a reopening condition")


@dataclass(frozen=True, slots=True)
class ContinuationDecision:
    scope: Scope
    decision: str
    question: str
    policy_version: str = LEGACY_VERSION
    candidate: CandidateAction | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.scope, Scope) or (
            self.candidate is not None and not isinstance(self.candidate, CandidateAction)
        ):
            raise TypeError("Continuation requires typed scope and candidate")
        if self.decision not in (
            "continue",
            "revise",
            "stop_decisive_counterexample",
            "stop_productive_conclusion",
            "stop_budget_exhausted",
            "stop_no_progress",
        ):
            raise ValueError("Invalid continuation decision")
        if self.policy_version != LEGACY_VERSION:
            raise ValueError("Unknown legacy policy version")
        if self.decision in ("continue", "revise"):
            _required(self.question)
        elif self.question != "":
            raise ValueError("Terminal decision cannot have a dispatch question")
        if self.candidate is not None and (
            self.candidate.scope != self.scope
            or self.candidate.question != self.question
            or self.decision not in ("continue", "revise")
            or self.candidate.mode == "defer"
        ):
            raise ValueError("Candidate does not match the scoped continuation")


class IterationPolicy(Protocol):
    def propose(self, observation: LegacyInput) -> ContinuationDecision: ...


def coordinate_decision(
    assessment: str,
    stop_reason: str,
    next_question: str,
    obligations: list[str] | tuple[str, ...],
    cycle: int,
    cycle_limit: int,
    calls_used: int,
    call_limit: int,
) -> tuple[str, str]:
    """Choose a concrete next branch; skepticism alone is not a stop signal."""
    question = next_question.strip() or next(
        (item.strip() for item in obligations if item.strip()), ""
    )
    # A Skeptic that explicitly requests continuation cannot terminate its
    # strategy just because it used a contradictory stop-reason label.
    # Preserve the next question, especially for counterexamples to *earlier*
    # candidate arguments that do not refute the current strategy.
    if assessment == "stop" and stop_reason == "decisive_counterexample":
        return "stop_decisive_counterexample", ""
    if assessment == "stop" and stop_reason == "productive_conclusion":
        return "stop_productive_conclusion", ""
    if cycle >= cycle_limit or calls_used >= call_limit:
        return "stop_budget_exhausted", ""
    if assessment == "stop" or stop_reason == "no_progress":
        return ("revise", question) if question else ("stop_no_progress", "")
    if assessment == "revise":
        return ("revise", question) if question else ("stop_no_progress", "")
    return ("continue", question) if question else ("stop_no_progress", "")


class LegacyPolicy:
    """The existing decision algorithm, using immutable scoped observations."""

    def propose(self, observation: LegacyInput) -> ContinuationDecision:
        decision, question = coordinate_decision(
            observation.assessment,
            observation.stop_reason,
            observation.next_question,
            observation.obligations,
            observation.pair.scope.cycle,
            observation.cycle_limit,
            observation.calls_used,
            observation.call_limit,
        )
        candidate = (
            CandidateAction(
                observation.pair.scope,
                observation.pair.skeptic.step_id,
                "deepen" if decision == "continue" else "reframe",
                question,
            )
            if decision in ("continue", "revise")
            else None
        )
        return ContinuationDecision(observation.pair.scope, decision, question, candidate=candidate)
