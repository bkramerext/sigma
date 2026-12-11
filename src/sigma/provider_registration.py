"""Explicit server-only registration; no application mount or activation."""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request

from sigma import (
    cloud_auth,
    paper_inference,
    projects,
    proposals,
    research_role_ingress,
    research_role_scheduler,
)
from sigma.inference_adapter import Limits
from sigma.provider_auxiliary_jobs import (
    AuxiliaryJob,
    finish_auxiliary,
    start_auxiliary,
)
from sigma.provider_catalog_cache import CatalogCache
from sigma.provider_inventory import make_snapshot_fence
from sigma.provider_job_lifecycle import FundedResearchJobs
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_project_fence import (
    ExecutionIdentity,
    execution_locator,
    project_admission_fence,
)
from sigma.provider_resolver import AttemptRequest, RouteResolver, reviewed_policy
from sigma.provider_router import SnapshotFence, VerifiedSession, make_provider_router
from sigma.provider_settings import ProviderSettings


@dataclass(frozen=True)
class ExecutionBudget:
    """Trusted domain bounds, never supplied by the provider settings DTO."""

    call_limit: int
    token_limit: int
    cost_limit: Decimal | None
    cost_scope: Literal["all_provider", "metered"]
    limits: Limits

    def auxiliary_budget(
        self,
    ) -> tuple[int, int, Literal["all_provider", "metered"], Decimal | None]:
        return self.call_limit, self.token_limit, self.cost_scope, self.cost_limit


class ProviderRegistration:
    def __init__(self, state_directory: Path) -> None:
        self.store = ProviderSettings(state_directory / "provider-settings.sqlite3")
        self.cache = CatalogCache()

    def _request_fence(self, request: Request, session: VerifiedSession) -> SnapshotFence:
        try:
            browser = BrowserAuthority.verify(cloud_auth._raw_session(request, cloud_auth.config()))
        except projects.ProjectError:
            raise HTTPException(401, "Verified SIGMA session required.") from None
        if (browser.owner, browser.generation) != (session.owner, session.generation):
            raise HTTPException(401, "Verified SIGMA session changed.")
        return make_snapshot_fence(browser, self.cache)

    def router(self) -> APIRouter:
        return make_provider_router(self.store, request_fence=self._request_fence)

    def _resolver(self, browser: BrowserAuthority) -> RouteResolver:
        return RouteResolver(
            browser,
            self.store,
            make_snapshot_fence(browser, self.cache),
            lambda request, wire, principal: reviewed_policy(browser, request, wire, principal),
        )

    def research_jobs(
        self, browser: BrowserAuthority, *, budget: ExecutionBudget
    ) -> FundedResearchJobs:
        return FundedResearchJobs(browser, budget.auxiliary_budget())

    def research_resolver(
        self, browser: BrowserAuthority, budget: ExecutionBudget
    ) -> research_role_scheduler.RouteResolver:
        resolver = self._resolver(browser)

        async def resolve(identity: research_role_scheduler.RoleIdentity):
            route = await resolver.route(
                AttemptRequest(
                    identity.project_id,
                    identity.path,
                    identity.session_id,
                    identity.session_id,
                    budget.call_limit,
                    budget.token_limit,
                    budget.cost_limit,
                    budget.cost_scope,
                    ExecutionIdentity("session", identity.session_id),
                    identity.attempt_id,
                ),
                require_intent=lambda binding: research_role_scheduler.require_saved_role_intent(
                    identity, binding
                ),
            )
            if route.binding.kind != "chatgpt_sponsored" or (
                route.binding.effective_openai_mode() != "api_key"
            ):
                raise projects.ProjectError("Research provider awaits reviewed execution parity.")
            return research_role_ingress.ResearchRoleRoute(
                route.binding, route.authority, budget.limits
            )

        return resolve

    def proposal_lifecycle(self, browser: BrowserAuthority, budget: ExecutionBudget):
        resolver = self._resolver(browser)

        @asynccontextmanager
        async def lifecycle(path: str, project_id: str, request_id: str, owner: str):
            execution = ExecutionIdentity("proposal", request_id)
            locator = execution_locator(browser, path)
            with project_admission_fence(browser, project_id, path, execution, locator):
                reservation = proposals._require_admitted_request_locked(
                    path, request_id, owner, "reserved"
                )
                if reservation.get("project_id") != project_id:
                    raise projects.ProjectError("Proposal project identity changed.")
                job = start_auxiliary(
                    browser,
                    project_id,
                    locator,
                    request_id,
                    "proposal",
                    owner,
                    budget=budget.auxiliary_budget(),
                )
            try:

                def require_intent(binding):
                    proposals.require_admitted_inference_intent(path, request_id, owner, binding)

                route = await resolver.route(
                    AttemptRequest(
                        project_id,
                        path,
                        job.job_id,
                        request_id,
                        budget.call_limit,
                        budget.token_limit,
                        budget.cost_limit,
                        budget.cost_scope,
                        execution,
                    ),
                    require_intent=require_intent,
                    auxiliary_job=job,
                )
                if route.binding.kind != "chatgpt_sponsored" or (
                    route.binding.effective_openai_mode() != "api_key"
                ):
                    raise projects.ProjectError(
                        "Proposal provider awaits reviewed execution parity."
                    )
                yield proposals.AdmittedProposalRoute(route.binding, route.authority, budget.limits)
            finally:
                finish_auxiliary(job)

        return lifecycle

    def paper_continuation_precheck(
        self,
        browser: BrowserAuthority,
        *,
        project_id: str,
        project_path: str,
        run_id: str,
        budget: ExecutionBudget,
    ) -> None:
        from sigma.provider_auxiliary_jobs import validate_paper_continuation_budget

        if projects.inspect_project(project_path).project.id != project_id:
            raise projects.ProjectError("Paper project identity changed.")
        validate_paper_continuation_budget(
            browser,
            project_id,
            execution_locator(browser, project_path),
            run_id,
            budget=budget.auxiliary_budget(),
        )

    @asynccontextmanager
    async def paper_lifecycle(
        self,
        browser: BrowserAuthority,
        *,
        project_id: str,
        project_path: str,
        run_id: str,
        budget: ExecutionBudget,
        continue_paper: bool = False,
    ):
        published = paper_inference.current_automatic_score()
        if published is not None and not continue_paper:
            raise projects.ProjectError("Published scoring requires funded continuation.")
        execution = ExecutionIdentity("paper", run_id, published)
        locator = execution_locator(browser, project_path)
        with project_admission_fence(browser, project_id, project_path, execution, locator):
            job = start_auxiliary(
                browser,
                project_id,
                locator,
                run_id,
                "paper",
                browser.owner,
                budget=budget.auxiliary_budget(),
                continue_paper=continue_paper,
            )
        try:
            yield self.paper_resolver(
                browser,
                project_id=project_id,
                project_path=project_path,
                run_id=run_id,
                job_id=job.job_id,
                budget=budget,
                auxiliary_job=job,
            )
        finally:
            finish_auxiliary(job)

    def paper_auxiliary(
        self, browser: BrowserAuthority, budget: ExecutionBudget
    ) -> paper_inference.PaperAuxiliaryAdmission:
        resolver = self._resolver(browser)

        @asynccontextmanager
        async def lifecycle(identity: paper_inference.PaperAuxiliaryIdentity):
            if identity.kind not in ("score", "eli5"):
                raise projects.ProjectError("Paper auxiliary operation unavailable.")
            execution = ExecutionIdentity(identity.kind, identity.operation_id)
            locator = execution_locator(browser, identity.path)
            with project_admission_fence(
                browser, identity.project_id, identity.path, execution, locator
            ):
                paper_inference.require_auxiliary_intent(identity)
                job = start_auxiliary(
                    browser,
                    identity.project_id,
                    locator,
                    identity.operation_id,
                    identity.kind,
                    browser.owner,
                    budget=budget.auxiliary_budget(),
                )
            try:

                async def resolve(project_id: str | None, path: str | None, schema: str):
                    expected = (
                        "sigma_paper_score_v4"
                        if identity.kind == "score"
                        else "sigma_paper_eli5_v2"
                    )
                    if (project_id, path, schema) != (identity.project_id, identity.path, expected):
                        raise projects.ProjectError("Paper auxiliary operation changed.")
                    route = await resolver.route(
                        AttemptRequest(
                            identity.project_id,
                            identity.path,
                            job.job_id,
                            identity.operation_id,
                            budget.call_limit,
                            budget.token_limit,
                            budget.cost_limit,
                            budget.cost_scope,
                            execution,
                        ),
                        require_intent=lambda binding: paper_inference.require_auxiliary_intent(
                            identity
                        ),
                        auxiliary_job=job,
                    )
                    if route.binding.kind != "chatgpt_sponsored" or (
                        route.binding.effective_openai_mode() != "api_key"
                    ):
                        raise projects.ProjectError(
                            "Paper auxiliary provider awaits reviewed execution parity."
                        )
                    return paper_inference.PaperRoute(
                        route.binding, route.authority, limits=budget.limits
                    )

                yield resolve
            finally:
                finish_auxiliary(job)

        return paper_inference.PaperAuxiliaryAdmission(self.paper_selection(browser), lifecycle)

    def paper_selection(self, browser: BrowserAuthority) -> paper_inference.SelectionResolver:
        resolver = self._resolver(browser)

        async def select(project_id: str, project_path: str):
            selected = await resolver.selection(project_id, project_path)
            return paper_inference.PaperSelection(
                project_id,
                selected.connection_id,
                selected.family,
                selected.model,
                selected.effort,
            )

        return select

    def paper_resolver(
        self,
        browser: BrowserAuthority,
        *,
        project_id: str,
        project_path: str,
        run_id: str,
        job_id: str,
        budget: ExecutionBudget,
        auxiliary_job: AuxiliaryJob | None = None,
    ) -> paper_inference.Resolver:
        resolver = self._resolver(browser)

        async def resolve(candidate_id: str | None, candidate_path: str | None, schema: str):
            if candidate_id != project_id or candidate_path != project_path or not schema:
                raise projects.ProjectError("Paper execution binding changed.")
            published = paper_inference.current_automatic_score()
            if published is not None and (
                schema != "sigma_paper_score_v4" or auxiliary_job is None
            ):
                raise projects.ProjectError("Published run permits only its registered score.")
            route = await resolver.route(
                AttemptRequest(
                    project_id,
                    project_path,
                    job_id,
                    run_id,
                    budget.call_limit,
                    budget.token_limit,
                    budget.cost_limit,
                    budget.cost_scope,
                    ExecutionIdentity("paper", run_id, published),
                ),
                auxiliary_job=auxiliary_job,
            )
            if route.binding.kind != "chatgpt_sponsored" or (
                route.binding.effective_openai_mode() != "api_key"
            ):
                raise projects.ProjectError("Paper provider awaits reviewed execution parity.")
            return paper_inference.PaperRoute(route.binding, route.authority, limits=budget.limits)

        return resolve
