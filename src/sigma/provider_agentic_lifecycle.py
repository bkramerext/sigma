"""Server-owned funded strategy runs with exact durable attempt intent."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING
from uuid import UUID

from sigma import cloud_research, projects
from sigma.agentic import AdmittedAgenticRoute, AdmittedAgenticRun, AgenticAttempt, AgenticRunScope
from sigma.provider_auxiliary_jobs import (
    AuxiliaryFunding,
    AuxiliaryJob,
    _check,
    _funding_quota,
    finish_auxiliary,
    start_auxiliary,
)
from sigma.provider_lifecycle import BrowserAuthority, role_fence
from sigma.provider_project_fence import (
    ExecutionIdentity,
    execution_locator,
    project_admission_fence,
)
from sigma.provider_resolver import AdmittedRoute, AttemptRequest, RouteResolver

if TYPE_CHECKING:
    from sigma.inference_adapter import InferenceBinding
    from sigma.provider_registration import ExecutionBudget


def _schema(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS admitted_agentic_attempts_v1 (
            attempt_id TEXT PRIMARY KEY,
            job_id TEXT NOT NULL,
            lifetime TEXT NOT NULL,
            role TEXT NOT NULL CHECK(role IN ('explore','challenge','revise')),
            call_index INTEGER NOT NULL CHECK(call_index > 0),
            UNIQUE(job_id,call_index)
        )
    """)


def check_agentic_attempt(db, job: AuxiliaryJob, attempt_id: str) -> None:
    """Runs inside the actual provider claim transaction."""
    _schema(db)
    if (
        db.execute(
            "SELECT 1 FROM admitted_agentic_attempts_v1 "
            "WHERE attempt_id=? AND job_id=? AND lifetime=?",
            (attempt_id, job.job_id, job.lifetime),
        ).fetchone()
        is None
    ):
        raise projects.ProjectError("Agentic attempt has no durable intent.")


def _validate_identity(job: AuxiliaryJob, path: str, identity: AgenticAttempt) -> None:
    if (
        (identity.path, identity.project_id, identity.run_id)
        != (path, job.project_id, job.operation_id)
        or identity.role not in ("explore", "challenge", "revise")
        or type(identity.call_index) is not int
        or identity.call_index < 1
    ):
        raise projects.ProjectError("Agentic attempt identity changed.")
    try:
        if UUID(identity.attempt_id).hex != identity.attempt_id:
            raise ValueError("Noncanonical attempt ID")
    except (ValueError, TypeError, AttributeError):
        raise projects.ProjectError("Agentic attempt identity changed.") from None


def agentic_run_scope(
    browser: BrowserAuthority,
    budget: ExecutionBudget,
    resolver: RouteResolver,
    *,
    funding: AuxiliaryFunding = "sponsored",
    adapt_route: Callable[[AdmittedRoute], AdmittedAgenticRoute] | None = None,
) -> AgenticRunScope:
    """Bind one run to cumulative caps, with server-reviewed route adaptation.

    Funding is the initial verified selection, not a browser-provided grant.
    Later physical attempts still resolve and authorize their exact selection.
    The default adapter admits only the already-reviewed sponsored API route.
    """
    if funding != "sponsored" and adapt_route is None:
        raise projects.ProjectError("Agentic provider awaits reviewed execution parity.")

    @asynccontextmanager
    async def scope(path: str, project_id: str, run_id: str, call_limit: int):
        if type(call_limit) is not int or call_limit != budget.call_limit:
            raise projects.ProjectError("Agentic run budget changed.")
        try:
            if UUID(run_id).hex != run_id:
                raise ValueError("Noncanonical run ID")
        except (ValueError, TypeError, AttributeError):
            raise projects.ProjectError("Agentic run identity unavailable.") from None
        task = asyncio.current_task()
        locator = execution_locator(browser, path)
        execution = ExecutionIdentity("agentic", run_id)
        job = None
        active: AgenticAttempt | None = None
        entered = False
        closed = False
        try:
            with project_admission_fence(browser, project_id, path, execution, locator):
                job = start_auxiliary(
                    browser,
                    project_id,
                    locator,
                    run_id,
                    "agentic",
                    browser.owner,
                    budget=budget.auxiliary_budget(),
                    funding=funding,
                )
            owned_job = job

            def require_task() -> None:
                if closed or task is None or asyncio.current_task() is not task:
                    raise projects.ProjectError("Agentic run authority is not active.")

            def record_intent(identity: AgenticAttempt) -> None:
                nonlocal active, entered
                require_task()
                _validate_identity(owned_job, path, identity)
                if active is not None:
                    raise projects.ProjectError("Agentic attempt is already active.")
                with (
                    project_admission_fence(browser, project_id, path, execution, locator),
                    role_fence(browser) as live,
                    cloud_research._transaction() as db,
                ):
                    quota = _funding_quota(live, browser.owner, funding, budget.cost_scope)
                    if quota.workspace.workspace_id != owned_job.workspace_id:
                        raise projects.ProjectError("Agentic workspace changed.")
                    _check(db, owned_job, ("running",))
                    _schema(db)
                    previous = db.execute(
                        "SELECT attempt_id,call_index FROM admitted_agentic_attempts_v1 "
                        "WHERE job_id=? ORDER BY call_index DESC LIMIT 1",
                        (owned_job.job_id,),
                    ).fetchone()
                    next_index = 1 if previous is None else previous["call_index"] + 1
                    if (
                        identity.call_index != next_index
                        or identity.call_index > call_limit
                        or (
                            previous is not None
                            and (
                                db.execute(
                                    "SELECT 1 FROM sqlite_master WHERE type='table' "
                                    "AND name='provider_attempts_v1'"
                                ).fetchone()
                                is None
                                or db.execute(
                                    "SELECT 1 FROM provider_attempts_v1 p JOIN calls c "
                                    "ON p.attempt_id=c.call_id AND p.job_id=c.session_id "
                                    "AND p.workspace_id=c.workspace_id "
                                    "WHERE p.attempt_id=? AND p.job_id=? AND p.state='settled' "
                                    "AND p.conflict=0 AND c.status='usage_estimated'",
                                    (previous["attempt_id"], owned_job.job_id),
                                ).fetchone()
                                is None
                            )
                        )
                        or db.execute(
                            "SELECT 1 FROM admitted_agentic_attempts_v1 WHERE attempt_id=?",
                            (identity.attempt_id,),
                        ).fetchone()
                    ):
                        raise projects.ProjectError(
                            "Agentic attempt is out of sequence or replayed."
                        )
                    db.execute(
                        "INSERT INTO admitted_agentic_attempts_v1 VALUES(?,?,?,?,?)",
                        (
                            identity.attempt_id,
                            owned_job.job_id,
                            owned_job.lifetime,
                            identity.role,
                            identity.call_index,
                        ),
                    )
                active = identity
                entered = False

            @asynccontextmanager
            async def lifecycle(identity: AgenticAttempt):
                nonlocal active, entered
                require_task()
                _validate_identity(owned_job, path, identity)
                if active != identity or entered:
                    raise projects.ProjectError("Agentic attempt was not reserved or was replayed.")
                entered = True

                def require_intent(binding: InferenceBinding) -> None:
                    if (
                        closed
                        or active != identity
                        or not entered
                        or (
                            binding.owner,
                            binding.project,
                            binding.operation_id,
                            binding.attempt_id,
                        )
                        != (browser.owner, project_id, run_id, identity.attempt_id)
                    ):
                        raise projects.ProjectError("Agentic attempt binding changed.")
                    with cloud_research._transaction() as db:
                        _check(db, owned_job, ("running",))
                        check_agentic_attempt(db, owned_job, identity.attempt_id)
                        row = db.execute(
                            "SELECT role,call_index FROM admitted_agentic_attempts_v1 "
                            "WHERE attempt_id=?",
                            (identity.attempt_id,),
                        ).fetchone()
                        if tuple(row) != (identity.role, identity.call_index):
                            raise projects.ProjectError("Agentic attempt intent changed.")

                try:
                    route = await resolver.route(
                        AttemptRequest(
                            project_id,
                            path,
                            owned_job.job_id,
                            run_id,
                            budget.call_limit,
                            budget.token_limit,
                            budget.cost_limit,
                            budget.cost_scope,
                            execution,
                            identity.attempt_id,
                        ),
                        require_intent=require_intent,
                        auxiliary_job=owned_job,
                    )
                    if adapt_route is None:
                        if route.binding.kind != "chatgpt_sponsored" or (
                            route.binding.effective_openai_mode() != "api_key"
                        ):
                            raise projects.ProjectError(
                                "Agentic provider awaits reviewed execution parity."
                            )
                        admitted = AdmittedAgenticRoute(
                            route.binding, route.authority, limits=budget.limits
                        )
                    else:
                        admitted = adapt_route(route)
                        if (
                            admitted.binding != route.binding
                            or admitted.authority is not route.authority
                            or admitted.limits != budget.limits
                        ):
                            raise projects.ProjectError("Agentic route authority changed.")
                    yield admitted
                finally:
                    # A route that escaped its exact physical attempt scope
                    # cannot subsequently authorize dispatch.
                    active = None

            yield AdmittedAgenticRun(lifecycle, record_intent)
        finally:
            closed = True
            if job is not None:
                finish_auxiliary(job)

    return scope
