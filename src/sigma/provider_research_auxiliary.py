"""Durable intent for auxiliary inference inside an admitted research job.

The scheduler owns semantic task identity and verifies its saved checkpoint.
This module never invokes a model or creates a second budget or research job.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from sigma import cloud_research, projects
from sigma.provider_auxiliary_jobs import AuxiliaryFunding, _funding_quota
from sigma.provider_lifecycle import BrowserAuthority, role_fence
from sigma.provider_project_fence import (
    ExecutionIdentity,
    execution_locator,
    project_admission_fence,
)

if TYPE_CHECKING:
    from sigma.inference_adapter import InferenceBinding
    from sigma.provider_admission import AdmissionPolicy


@dataclass(frozen=True)
class ResearchAuxiliaryIntent:
    path: str
    project_id: str
    session_id: str
    task_id: str
    attempt_id: str
    purpose: Literal["reference_compiler", "obligation_curation"]
    context_sha256: str

    def __post_init__(self) -> None:
        try:
            valid_uuid = UUID(self.attempt_id).hex == self.attempt_id
        except (ValueError, TypeError, AttributeError):
            valid_uuid = False
        if (
            not valid_uuid
            or not all((self.path, self.project_id, self.session_id))
            or not isinstance(self.task_id, str)
            or re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", self.task_id) is None
            or self.purpose not in ("reference_compiler", "obligation_curation")
            or not isinstance(self.context_sha256, str)
            or re.fullmatch(r"[0-9a-f]{64}", self.context_sha256) is None
        ):
            raise projects.ProjectError("Research auxiliary intent identity unavailable.")


def _schema(db) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS admitted_research_auxiliary_intents_v1 (
            attempt_id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            owner TEXT NOT NULL,
            workspace_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            locator TEXT NOT NULL,
            task_id TEXT NOT NULL,
            purpose TEXT NOT NULL CHECK(purpose IN ('reference_compiler','obligation_curation')),
            context_sha256 TEXT NOT NULL,
            process_epoch TEXT NOT NULL,
            closed INTEGER NOT NULL CHECK(closed IN (0,1)),
            UNIQUE(session_id,purpose,task_id)
        )
    """)


def _check_job(db, intent: ResearchAuxiliaryIntent, owner: str, workspace_id: str, locator: str):
    tables = {
        row[0]
        for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
            "('admitted_research_jobs_v1','provider_job_caps_v1','provider_attempts_v1')"
        )
    }
    if len(tables) != 3:
        raise projects.ProjectError("Research auxiliary job is not durably registered.")
    marker = db.execute(
        "SELECT a.owner,a.workspace_id,a.project_id,a.project_relpath,a.idempotency_key,"
        "j.workspace_id,j.project_id,j.project_relpath,j.idempotency_key,j.status,"
        "j.process_epoch,j.job_kind,j.session_slot "
        "FROM admitted_research_jobs_v1 a JOIN jobs j ON j.session_id=a.session_id "
        "WHERE a.session_id=?",
        (intent.session_id,),
    ).fetchone()
    if (
        marker is None
        or tuple(marker)[:4] != (owner, workspace_id, intent.project_id, locator)
        or not marker[4]
        or tuple(marker)[5:]
        != (
            workspace_id,
            intent.project_id,
            locator,
            marker[4],
            "running",
            cloud_research._PROCESS_EPOCH,
            "research",
            1,
        )
    ):
        raise projects.ProjectError("Research auxiliary job ownership changed.")
    cap = db.execute(
        "SELECT cost_scope,cost_limit_units,call_limit,token_limit FROM provider_job_caps_v1 "
        "WHERE workspace_id=? AND job_id=?",
        (workspace_id, intent.session_id),
    ).fetchone()
    if cap is None:
        raise projects.ProjectError("Research auxiliary budget is not durably registered.")
    return tuple(cap)


def _values(intent: ResearchAuxiliaryIntent, owner: str, workspace_id: str, locator: str):
    return (
        intent.attempt_id,
        intent.session_id,
        owner,
        workspace_id,
        intent.project_id,
        locator,
        intent.task_id,
        intent.purpose,
        intent.context_sha256,
        cloud_research._PROCESS_EPOCH,
    )


def _register_research_auxiliary_intent(
    browser: BrowserAuthority,
    intent: ResearchAuxiliaryIntent,
    *,
    budget: tuple[int, int, Literal["all_provider", "metered"], Decimal | None],
    funding: AuxiliaryFunding,
    verify_checkpoint: Callable[[], None],
) -> tuple[str, str]:
    """Record a new task after domain persistence, before resolving any wire.

    Callback revalidates the exact saved semantic task under the project fence.
    A retry must be a new explicitly authorized logical task slot; neither an
    old checkpoint nor a zero-send intent may be adopted or recycled.
    """
    calls, tokens, scope, dollars = budget
    if (
        type(calls) is not int
        or calls < 1
        or type(tokens) is not int
        or tokens < 1
        or scope not in ("all_provider", "metered")
        or not isinstance(dollars, Decimal)
        or not dollars.is_finite()
        or dollars < 0
    ):
        raise projects.ProjectError("Research auxiliary budget unavailable.")
    locator = execution_locator(browser, intent.path)
    expected_cap = (scope, cloud_research._ceiling_units(dollars), calls, tokens)
    with project_admission_fence(
        browser,
        intent.project_id,
        intent.path,
        ExecutionIdentity("session", intent.session_id),
        locator,
    ):
        verify_checkpoint()
        with role_fence(browser) as live:
            quota = _funding_quota(live, browser.owner, funding, scope)
            workspace_id = quota.workspace.workspace_id
            with cloud_research._transaction() as db:
                if _check_job(db, intent, browser.owner, workspace_id, locator) != expected_cap:
                    raise projects.ProjectError("Research auxiliary budget changed.")
                _schema(db)
                if (
                    db.execute(
                        "SELECT 1 FROM admitted_research_auxiliary_intents_v1 "
                        "WHERE attempt_id=? OR (session_id=? AND purpose=? AND task_id=?)",
                        (intent.attempt_id, intent.session_id, intent.purpose, intent.task_id),
                    ).fetchone()
                    or db.execute(
                        "SELECT 1 FROM calls WHERE call_id=?", (intent.attempt_id,)
                    ).fetchone()
                    or db.execute(
                        "SELECT 1 FROM provider_attempts_v1 WHERE attempt_id=?",
                        (intent.attempt_id,),
                    ).fetchone()
                ):
                    raise projects.ProjectError("Research auxiliary task already registered.")
                db.execute(
                    "INSERT INTO admitted_research_auxiliary_intents_v1 VALUES(?,?,?,?,?,?,?,?,?,?,0)",
                    _values(intent, browser.owner, workspace_id, locator),
                )
    return workspace_id, locator


@contextmanager
def research_auxiliary_scope(
    browser: BrowserAuthority,
    intent: ResearchAuxiliaryIntent,
    *,
    budget: tuple[int, int, Literal["all_provider", "metered"], Decimal | None],
    funding: AuxiliaryFunding,
    verify_checkpoint: Callable[[], None],
) -> Iterator[ResearchAuxiliaryIntent]:
    """Close exact intent after provider I/O has ended, including cancellation."""
    workspace_id, locator = _register_research_auxiliary_intent(
        browser, intent, budget=budget, funding=funding, verify_checkpoint=verify_checkpoint
    )
    try:
        yield intent
    finally:
        # Original registration owns closure even after browser revocation.
        # No live project/credential access or legacy refund is needed.
        with cloud_research._transaction() as db:
            saved = db.execute(
                "SELECT * FROM admitted_research_auxiliary_intents_v1 WHERE attempt_id=?",
                (intent.attempt_id,),
            ).fetchone()
            if saved is None or tuple(saved) != (
                *_values(intent, browser.owner, workspace_id, locator),
                0,
            ):
                raise projects.ProjectError("Research auxiliary closure identity changed.")
            db.execute(
                "UPDATE admitted_research_auxiliary_intents_v1 SET closed=1 WHERE attempt_id=?",
                (intent.attempt_id,),
            )
            db.execute(
                "UPDATE calls SET status='unknown',updated_at=? WHERE call_id=? "
                "AND session_id=? AND workspace_id=? AND status='reserved'",
                (cloud_research._now(), intent.attempt_id, intent.session_id, workspace_id),
            )
            db.execute(
                "UPDATE provider_attempts_v1 SET state='unknown' "
                "WHERE attempt_id=? AND job_id=? AND workspace_id=? AND state='intent' "
                "AND EXISTS (SELECT 1 FROM calls WHERE call_id=? AND status='unknown' "
                "AND session_id=? AND workspace_id=?)",
                (
                    intent.attempt_id,
                    intent.session_id,
                    workspace_id,
                    intent.attempt_id,
                    intent.session_id,
                    workspace_id,
                ),
            )


def close_research_auxiliary_for_job(
    db,
    session_id: str,
    owner: str,
    workspace_id: str,
    project_id: str,
    locator: str,
    *,
    expected_epoch: str | None = None,
) -> None:
    """Called in the funded worker's final ledger transaction after I/O ends.

    Prevent an unclaimed intent surviving a same-process worker restart.
    The existing worker finish reconciles reserved calls to unknown.
    """
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' "
        "AND name='admitted_research_auxiliary_intents_v1'"
    ).fetchone():
        return
    if db.execute(
        "SELECT 1 FROM admitted_research_auxiliary_intents_v1 WHERE session_id=? "
        "AND (owner!=? OR workspace_id!=? OR project_id!=? OR locator!=?)",
        (session_id, owner, workspace_id, project_id, locator),
    ).fetchone():
        raise projects.ProjectError("Research auxiliary worker ownership changed.")
    if (
        expected_epoch is not None
        and db.execute(
            "SELECT 1 FROM admitted_research_auxiliary_intents_v1 WHERE session_id=? "
            "AND closed=0 AND process_epoch!=?",
            (session_id, expected_epoch),
        ).fetchone()
    ):
        raise projects.ProjectError("Research auxiliary recovery epoch changed.")
    db.execute(
        "UPDATE admitted_research_auxiliary_intents_v1 SET closed=1 "
        "WHERE session_id=? AND closed=0",
        (session_id,),
    )


def check_research_auxiliary_claim(db, policy: AdmissionPolicy, binding: InferenceBinding) -> None:
    """Run in the actual claim transaction, after the live project fence."""
    intent = policy.research_auxiliary
    exists = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' "
        "AND name='admitted_research_auxiliary_intents_v1'"
    ).fetchone()
    if not exists:
        if intent is not None:
            raise projects.ProjectError("Research auxiliary intent was not registered.")
        return
    saved = db.execute(
        "SELECT * FROM admitted_research_auxiliary_intents_v1 WHERE attempt_id=?",
        (binding.attempt_id,),
    ).fetchone()
    if intent is None:
        if saved is not None:
            raise projects.ProjectError(
                "Research auxiliary claim requires exact registered intent."
            )
        return
    locator = policy.project_relpath
    if (
        not locator
        or policy.auxiliary_job is not None
        or policy.job_kind != "research"
        or (binding.project, binding.operation_id, binding.attempt_id)
        != (intent.project_id, intent.session_id, intent.attempt_id)
        or policy.job_id != intent.session_id
        or saved is None
        or tuple(saved) != (*_values(intent, binding.owner, policy.workspace_id, locator), 0)
    ):
        raise projects.ProjectError("Research auxiliary claim identity changed.")
    cap = _check_job(db, intent, binding.owner, policy.workspace_id, locator)
    expected = (
        policy.cost_scope,
        cloud_research._ceiling_units(policy.cost_limit) if policy.cost_limit is not None else None,
        policy.call_limit,
        policy.token_limit,
    )
    if cap != expected:
        raise projects.ProjectError("Research auxiliary budget changed.")
