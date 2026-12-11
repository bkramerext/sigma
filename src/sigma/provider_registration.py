"""Explicit server-only registration; no application mount or activation."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request

from sigma import (
    cloud_auth,
    paper_inference,
    projects,
    research_role_ingress,
    research_role_scheduler,
)
from sigma.inference_adapter import Limits
from sigma.provider_catalog_cache import CatalogCache
from sigma.provider_inventory import make_snapshot_fence
from sigma.provider_job_lifecycle import FundedResearchJobs
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_project_fence import ExecutionIdentity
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

    def research_jobs(self, browser: BrowserAuthority) -> FundedResearchJobs:
        return FundedResearchJobs(browser)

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
    ) -> paper_inference.Resolver:
        resolver = self._resolver(browser)

        async def resolve(candidate_id: str | None, candidate_path: str | None, schema: str):
            if candidate_id != project_id or candidate_path != project_path or not schema:
                raise projects.ProjectError("Paper execution binding changed.")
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
                    ExecutionIdentity("paper", run_id),
                )
            )
            if route.binding.kind != "chatgpt_sponsored" or (
                route.binding.effective_openai_mode() != "api_key"
            ):
                raise projects.ProjectError("Paper provider awaits reviewed execution parity.")
            return paper_inference.PaperRoute(route.binding, route.authority, limits=budget.limits)

        return resolve
