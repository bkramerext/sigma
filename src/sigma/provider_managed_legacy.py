"""Explicit native selection for existing legacy domain execution.

This scope carries no paid-call grant and never changes legacy account
preferences. The existing domain must still reserve its own authorized
allowance at the physical dispatch boundary.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from sigma import projects
from sigma.provider_pmt import PMTSlot

if TYPE_CHECKING:
    from sigma.cloud_research import ProviderAttempt
    from sigma.openai_connection import AuthContext
    from sigma.provider_auxiliary_jobs import AuxiliaryJob
    from sigma.provider_lifecycle import BrowserAuthority, FencedRole
    from sigma.provider_project_fence import ExecutionIdentity
    from sigma.provider_registration import ExecutionBudget, ProviderRegistration
    from sigma.provider_router import SelectedProvider

    NativeProjectClaim = Callable[
        [FencedRole, SelectedProvider, str, str, dict[str, Any], int],
        ProviderAttempt | None,
    ]
    NativeSessionReservation = Callable[[FencedRole, SelectedProvider, str, str], None]
    NativeAuxiliaryClaim = Callable[
        [FencedRole, SelectedProvider, AuxiliaryJob, ExecutionBudget, dict[str, Any], int],
        ProviderAttempt,
    ]


@dataclass(frozen=True)
class NativeLegacySelection:
    registration: ProviderRegistration
    browser: BrowserAuthority
    selected: SelectedProvider
    project_id: str
    path: str
    execution: ExecutionIdentity | None = None
    claim_port: NativeProjectClaim | None = None
    session_reservation_port: NativeSessionReservation | None = None
    auxiliary_claim_port: NativeAuxiliaryClaim | None = None
    auxiliary_job: AuxiliaryJob | None = None
    execution_budget: ExecutionBudget | None = None

    async def refresh_for_attempt(
        self, *, slot: PMTSlot = "primary", task: str | None = None
    ) -> NativeLegacySelection:
        """Resolve future work without changing an already frozen attempt.

        Cross-funding changes require a separately admitted continuation.
        """
        registration = self.registration
        selected = await registration.managed_launch_selection(self.browser, slot=slot, task=task)
        if (
            registration.managed_launch_route(selected)
            != registration.managed_launch_route(self.selected)
            or selected.scope.owner != self.browser.owner
            or selected.connection_id != self.selected.connection_id
        ):
            raise projects.ProjectError(
                "Provider or payer change requires a newly admitted continuation."
            )
        return replace(self, selected=selected)

    async def resolve(self) -> AuthContext:
        """Re-read the exact selected native credential; never ambient auth."""
        from sigma import cloud_auth
        from sigma.openai_connection import AuthContext
        from sigma.provider_lifecycle import locked_job_quota, role_fence
        from sigma.provider_openai_authority import (
            context_scope,
            credential_fence,
            sponsored_plan_credential_fence,
        )
        from sigma.provider_workspace_operations import verified_workspace

        registration, browser, selected = self.registration, self.browser, self.selected
        if (
            not registration.managed_local_candidate
            or not cloud_auth.config().local
            or registration.managed_launch_route(selected) == "registered"
            or selected.scope.owner != browser.owner
            or projects.inspect_project(self.path).project.id != self.project_id
            or await registration.managed_launch_selection(
                browser, slot=selected.requested_slot, task=selected.task
            )
            != selected
        ):
            raise projects.ProjectError("Managed native project selection changed.")
        workspace = verified_workspace(browser)
        writer = (
            sponsored_plan_credential_fence(browser)
            if selected.kind == "chatgpt_sponsored"
            else credential_fence(browser, "chatgpt")
        )
        async with writer as fresh:
            if (
                fresh["mode"] != "chatgpt"
                or fresh.get("transport") is not None
                or fresh["status"] != "connected"
                or not fresh["token"]
                or context_scope(browser, selected.kind, fresh) != selected.scope
            ):
                raise projects.ProjectError("Managed native credential changed.")
            with role_fence(browser) as live:
                quota = locked_job_quota(live, browser.owner, registration.funding_for(selected))
                if quota.workspace != workspace:
                    raise projects.ProjectError("Managed native workspace changed.")
                try:
                    with selected.dispatch_fence(registration.store, browser.owner):
                        return AuthContext(
                            token=fresh["token"],
                            mode=fresh["mode"],
                            status=fresh["status"],
                            identity=fresh["identity"],
                            account_label=fresh.get("account_label"),
                        )
                except ValueError as exc:
                    raise projects.ProjectError("Managed native selection changed.") from exc

    async def verify_context(self, context: Mapping[str, Any]) -> AuthContext:
        fresh = await self.resolve()
        if (
            context.get("identity") != fresh["identity"]
            or context.get("mode") != fresh["mode"]
            or context.get("token") != fresh["token"]
            or context.get("transport") is not None
        ):
            raise projects.ProjectError("Managed native credential changed.")
        return fresh

    async def claim_project_attempt(
        self,
        context: Mapping[str, Any],
        project_id: str | None,
        path: str | None,
        payload: dict[str, Any],
        output_tokens: int,
    ) -> ProviderAttempt | None:
        """Fence a legacy structured call using its original allowance port."""
        from sigma.provider_lifecycle import locked_job_quota, role_fence
        from sigma.provider_openai_authority import (
            context_scope,
            credential_fence,
            sponsored_plan_credential_fence,
        )
        from sigma.provider_project_fence import execution_locator, project_admission_fence

        registration, browser, selected = self.registration, self.browser, self.selected
        if (
            self.execution is None
            or self.claim_port is None
            or project_id != self.project_id
            or path != self.path
            or payload.get("model") != selected.model
            or payload.get("reasoning") != {"effort": selected.effort}
            or "max_output_tokens" in payload
            or payload.get("stream") is not True
        ):
            raise projects.ProjectError("Managed native project claim is unavailable.")
        frozen = await self.verify_context(context)
        locator = execution_locator(browser, self.path)
        writer = (
            sponsored_plan_credential_fence(browser)
            if selected.kind == "chatgpt_sponsored"
            else credential_fence(browser, "chatgpt")
        )
        async with writer as fresh:
            if (
                context_scope(browser, selected.kind, fresh) != selected.scope
                or fresh["token"] != frozen["token"]
                or fresh["identity"] != frozen["identity"]
                or fresh["mode"] != "chatgpt"
            ):
                raise projects.ProjectError("Managed native credential changed before claim.")
            with (
                project_admission_fence(
                    browser, self.project_id, self.path, self.execution, locator
                ),
                role_fence(browser) as live,
            ):
                quota = locked_job_quota(live, browser.owner, registration.funding_for(selected))
                try:
                    with selected.dispatch_fence(registration.store, browser.owner):
                        attempt = self.claim_port(
                            live, selected, self.project_id, self.path, payload, output_tokens
                        )
                except ValueError as exc:
                    raise projects.ProjectError("Managed native project claim changed.") from exc
        if selected.kind == "chatgpt_sponsored" and (
            attempt is None
            or attempt.native_project_claim is None
            or attempt.native_funding != "sponsored"
            or attempt.native_claim is not None
            or attempt.native_project_claim.job_id != attempt.job_id
            or attempt.native_project_claim.call_id != attempt.call_id
            or attempt.native_project_claim.workspace_id != quota.workspace.workspace_id
            or attempt.native_project_claim.owner != browser.owner
            or attempt.native_project_claim.project_id != self.project_id
            or attempt.native_project_claim.locator != locator
            or attempt.model != selected.model
            or attempt.dispatched
            or attempt.settled
        ):
            raise projects.ProjectError("Managed Sponsored allowance claim unavailable.")
        if selected.kind == "chatgpt" and attempt is not None:
            raise projects.ProjectError("Personal execution cannot use a Sponsored reservation.")
        return attempt

    async def claim_auxiliary_attempt(
        self,
        context: Mapping[str, Any],
        job: AuxiliaryJob,
        budget: ExecutionBudget,
        payload: dict[str, Any],
        output_tokens: int,
    ) -> ProviderAttempt:
        """Claim a paper native attempt on the exact registered auxiliary job."""
        from sigma.provider_lifecycle import locked_job_quota, role_fence
        from sigma.provider_openai_authority import (
            context_scope,
            credential_fence,
            sponsored_plan_credential_fence,
        )
        from sigma.provider_project_fence import execution_locator, project_admission_fence

        registration, browser, selected = self.registration, self.browser, self.selected
        if (
            self.execution is None
            or self.execution.kind != "paper"
            or self.auxiliary_claim_port is None
            or job.kind != "paper"
            or job.project_id != self.project_id
            or job.operation_id != self.execution.run_id
            or payload.get("model") != selected.model
            or payload.get("reasoning") != {"effort": selected.effort}
            or payload.get("stream") is not True
            or "max_output_tokens" in payload
        ):
            raise projects.ProjectError("Managed native paper auxiliary claim unavailable.")
        fresh_context = await self.verify_context(context)
        locator = execution_locator(browser, self.path)
        if job.locator != locator:
            raise projects.ProjectError("Original paper project locator changed.")
        writer = (
            sponsored_plan_credential_fence(browser)
            if selected.kind == "chatgpt_sponsored"
            else credential_fence(browser, "chatgpt")
        )
        async with writer as fresh:
            if (
                fresh["token"] != fresh_context["token"]
                or fresh["identity"] != fresh_context["identity"]
                or context_scope(browser, selected.kind, fresh) != selected.scope
                or fresh["mode"] != "chatgpt"
                or fresh["status"] != "connected"
            ):
                raise projects.ProjectError("Managed native paper credential changed.")
            with (
                project_admission_fence(
                    browser, self.project_id, self.path, self.execution, locator
                ),
                role_fence(browser) as live,
            ):
                quota = locked_job_quota(live, browser.owner, registration.funding_for(selected))
                if quota.workspace.workspace_id != job.workspace_id:
                    raise projects.ProjectError("Paper auxiliary payer workspace changed.")
                try:
                    with selected.dispatch_fence(registration.store, browser.owner):
                        attempt = self.auxiliary_claim_port(
                            live, selected, job, budget, payload, output_tokens
                        )
                except projects.ProjectError:
                    raise
                except ValueError as exc:
                    raise projects.ProjectError(
                        "Paper auxiliary provider selection changed."
                    ) from exc
        if (
            attempt.job_id != job.job_id
            or not attempt.call_id
            or attempt.native_auxiliary_claim is None
            or attempt.native_funding != registration.funding_for(selected)
            or attempt.dispatched
            or attempt.settled
        ):
            raise projects.ProjectError("Paper auxiliary native claim identity unavailable.")
        return attempt

    async def require_session_reservation(
        self, context: Mapping[str, Any], session_id: str, call_id: str
    ) -> None:
        """Validate the existing reserved session call, never create a second charge."""
        from sigma.provider_lifecycle import locked_job_quota, role_fence
        from sigma.provider_openai_authority import (
            context_scope,
            credential_fence,
            sponsored_plan_credential_fence,
        )
        from sigma.provider_project_fence import (
            ExecutionIdentity,
            execution_locator,
            project_admission_fence,
        )

        registration, browser, selected = self.registration, self.browser, self.selected
        if self.session_reservation_port is None or not session_id or not call_id:
            raise projects.ProjectError("Managed native session reservation unavailable.")
        frozen = await self.verify_context(context)
        locator = execution_locator(browser, self.path)
        writer = (
            sponsored_plan_credential_fence(browser)
            if selected.kind == "chatgpt_sponsored"
            else credential_fence(browser, "chatgpt")
        )
        async with writer as fresh:
            if (
                context_scope(browser, selected.kind, fresh) != selected.scope
                or fresh["token"] != frozen["token"]
                or fresh["identity"] != frozen["identity"]
                or fresh["mode"] != "chatgpt"
                or fresh["status"] != "connected"
                or fresh.get("transport") is not None
            ):
                raise projects.ProjectError("Managed native session credential changed.")
            with (
                project_admission_fence(
                    browser,
                    self.project_id,
                    self.path,
                    ExecutionIdentity("session", session_id),
                    locator,
                ),
                role_fence(browser) as live,
            ):
                locked_job_quota(live, browser.owner, registration.funding_for(selected))
                try:
                    with selected.dispatch_fence(registration.store, browser.owner):
                        self.session_reservation_port(live, selected, session_id, call_id)
                except ValueError as exc:
                    raise projects.ProjectError(
                        "Managed native session reservation changed."
                    ) from exc


def require_unfunded_native_paper(authority: NativeLegacySelection, run_id: str) -> None:
    """Never reopen a previously bounded paper job through legacy transport."""
    from sigma import cloud_research
    from sigma.provider_lifecycle import role_fence
    from sigma.provider_workspace_operations import verified_workspace

    if (
        authority.execution is None
        or authority.execution.kind != "paper"
        or authority.execution.run_id != run_id
        or not run_id
    ):
        raise projects.ProjectError("Native paper execution identity changed.")
    workspace = verified_workspace(authority.browser)
    with role_fence(authority.browser), cloud_research._transaction() as db:
        table = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='admitted_auxiliary_jobs_v1'"
        ).fetchone()
        if (
            table is not None
            and db.execute(
                "SELECT 1 FROM admitted_auxiliary_jobs_v1 "
                "WHERE workspace_id=? AND project_id=? AND kind='paper' AND operation_id=?",
                (workspace.workspace_id, authority.project_id, run_id),
            ).fetchone()
        ):
            raise projects.ProjectError(
                "Paper continuation requires its original bounded execution authority."
            )


_native: ContextVar[NativeLegacySelection | None] = ContextVar(
    "managed_native_legacy_selection", default=None
)


def current_native_selection() -> NativeLegacySelection | None:
    return _native.get()


@contextmanager
def use_native_selection(authority: NativeLegacySelection) -> Iterator[None]:
    """Explicit scoped authority inherited by the existing domain's tasks."""
    if _native.get() is not None:
        raise projects.ProjectError("Nested managed native execution authority.")
    token = _native.set(authority)
    try:
        yield
    finally:
        _native.reset(token)


@contextmanager
def use_native_attempt(
    parent: NativeLegacySelection, attempt: NativeLegacySelection
) -> Iterator[None]:
    """Replace only the selected PMT for this task, never its domain authority."""
    if (
        _native.get() is not parent
        or replace(attempt, selected=parent.selected) != parent
        or attempt.selected.connection_id != parent.selected.connection_id
        or attempt.selected.kind != parent.selected.kind
        or attempt.selected.family != parent.selected.family
        or attempt.selected.transport_mode != parent.selected.transport_mode
    ):
        raise projects.ProjectError("Managed native attempt authority changed.")
    token = _native.set(attempt)
    try:
        yield
    finally:
        _native.reset(token)
