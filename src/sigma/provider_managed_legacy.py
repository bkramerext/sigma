"""Explicit native selection for existing legacy domain execution.

This scope carries no paid-call grant and never changes legacy account
preferences. The existing domain must still reserve its own authorized
allowance at the physical dispatch boundary.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sigma import projects

if TYPE_CHECKING:
    from sigma.openai_connection import AuthContext
    from sigma.provider_lifecycle import BrowserAuthority
    from sigma.provider_registration import ProviderRegistration
    from sigma.provider_router import SelectedProvider


@dataclass(frozen=True)
class NativeLegacySelection:
    registration: ProviderRegistration
    browser: BrowserAuthority
    selected: SelectedProvider
    project_id: str
    path: str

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
            or await registration.managed_launch_selection(browser) != selected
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
                    with registration.store.dispatch_fence(
                        browser.owner,
                        selected.connection_id,
                        selected.selection_revision,
                        selected.preference_revision,
                        selected.model,
                        selected.effort,
                    ):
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
