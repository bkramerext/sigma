"""Explicit server-only registration; no application mount or activation."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import ExitStack, asynccontextmanager, nullcontext
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, Protocol, cast
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request

from sigma import (
    agentic,
    chat,
    cloud_auth,
    cloud_research,
    paper_inference,
    projects,
    proposals,
    research_role_ingress,
    research_role_scheduler,
)
from sigma.inference_adapter import Limits
from sigma.inference_vertex import VertexCapability
from sigma.openai_connection import AuthContext
from sigma.provider_agentic_lifecycle import agentic_run_scope
from sigma.provider_auxiliary_jobs import (
    AuxiliaryFunding,
    AuxiliaryJob,
    finish_auxiliary,
    start_auxiliary,
)
from sigma.provider_catalog_cache import CatalogCache
from sigma.provider_gateway import GatewayProviderRegistration
from sigma.provider_inventory import (
    VertexScopeVerifier,
    make_snapshot_fence,
    opaque_connection_id,
    reviewed_vertex_capability,
)
from sigma.provider_job_lifecycle import FundedResearchJobs
from sigma.provider_lifecycle import BrowserAuthority, FencedRole, locked_job_quota, role_fence
from sigma.provider_personal_evidence import VerifiedPersonalBoundSource
from sigma.provider_pmt import PMTSlot, role_slot
from sigma.provider_pricing import research_headroom_upper_bound
from sigma.provider_project_fence import (
    ExecutionIdentity,
    execution_locator,
    project_admission_fence,
)
from sigma.provider_research_auxiliary import ResearchAuxiliaryIntent, research_auxiliary_scope
from sigma.provider_resolver import AdmittedRoute, AttemptRequest, RouteResolver, reviewed_policy
from sigma.provider_router import (
    SelectedProvider,
    SnapshotFence,
    VerifiedSession,
    initialize_verified_sponsored_default,
    make_provider_router,
    read_selection,
)
from sigma.provider_settings import ProviderSettings
from sigma.provider_vertex_preflight import EntitlementSource
from sigma.provider_workspace_operations import WorkspaceJob, WorkspaceOperation, verified_workspace


# A trusted synchronous port, called with the existing auth transaction.
# It must reserve the original native allowance, not synthesize hard bounds.
class NativeWorkspaceClaim(Protocol):
    def __call__(
        self,
        live: FencedRole,
        selected: SelectedProvider,
        operation_id: str,
        payload: dict[str, Any],
        output_tokens: int,
        *,
        operation: WorkspaceOperation,
    ) -> cloud_research.ProviderAttempt: ...


@dataclass(frozen=True)
class ExecutionBudget:
    """Trusted domain bounds, never supplied by the provider settings DTO."""

    call_limit: int
    token_limit: int
    cost_limit: Decimal | None
    cost_scope: Literal["all_provider", "metered"]
    limits: Limits
    cumulative_input_limit: int | None = None

    def auxiliary_budget(
        self,
    ) -> tuple[int, int, Literal["all_provider", "metered"], Decimal | None]:
        return self.call_limit, self.token_limit, self.cost_scope, self.cost_limit


class ProviderRegistration:
    def __init__(
        self,
        state_directory: Path,
        *,
        vertex_source: EntitlementSource | None = None,
        bounded_vertex_admission: bool = False,
        vertex_scope_verifier: VertexScopeVerifier | None = None,
        personal_source: VerifiedPersonalBoundSource | None = None,
        managed_local_candidate: bool = False,
        gateway_registration: GatewayProviderRegistration
        | Callable[[BrowserAuthority], GatewayProviderRegistration | None]
        | None = None,
    ) -> None:
        if bounded_vertex_admission and (
            vertex_source is not None or vertex_scope_verifier is not None
        ):
            raise ValueError("Ambiguous Vertex admission mode.")
        if managed_local_candidate and not bounded_vertex_admission:
            raise ValueError("Managed local composition requires bounded Vertex admission.")
        self.managed_local_candidate = managed_local_candidate
        self._bounded_vertex_admission = bounded_vertex_admission
        self.store = ProviderSettings(
            state_directory / "provider-settings.sqlite3", explicit_only=bounded_vertex_admission
        )
        self.cache = CatalogCache()
        self._personal_source = personal_source
        self._vertex_source = vertex_source
        self._vertex_scope_verifier = vertex_scope_verifier if vertex_source is not None else None
        self._gateway_registration = gateway_registration

    def _request_fence(self, request: Request, session: VerifiedSession) -> SnapshotFence:
        try:
            browser = BrowserAuthority.verify(cloud_auth._raw_session(request, cloud_auth.config()))
        except projects.ProjectError:
            raise HTTPException(401, "Verified SIGMA session required.") from None
        if (browser.owner, browser.generation) != (session.owner, session.generation):
            raise HTTPException(401, "Verified SIGMA session changed.")
        if self.managed_local_candidate:
            return self._managed_snapshot_fence(browser)
        return self.snapshot_fence(browser)

    def _gateway_for(self, browser: BrowserAuthority) -> GatewayProviderRegistration | None:
        source = self._gateway_registration
        return source(browser) if callable(source) else source

    def _with_gateway(self, browser: BrowserAuthority, base: SnapshotFence) -> SnapshotFence:
        if self._gateway_registration is None:
            return base

        @asynccontextmanager
        async def composed(session: VerifiedSession, connection_id: str | None):
            async with base(session, connection_id) as snapshot:
                if session.owner != browser.owner or session.generation != browser.generation:
                    raise projects.ProjectError("Gateway registration session changed.")
                registration = self._gateway_for(browser)
                if registration is None:
                    yield snapshot
                    return
                option = registration.option(browser)
                scope = registration.scope(browser)
                if any(row.connection_id == option.connection_id for row in snapshot.options):
                    raise projects.ProjectError(
                        "Gateway connection identity conflicts with inventory."
                    )
                options = (*snapshot.options, option)
                scopes = (*snapshot.connection_scopes, scope)
                if connection_id == option.connection_id:
                    yield replace(
                        snapshot,
                        options=options,
                        scope=scope,
                        models=registration.catalog(scope),
                        transport_mode="gateway",
                        catalog_current=lambda: self._gateway_for(browser) == registration,
                        connection_scopes=scopes,
                    )
                else:
                    yield replace(snapshot, options=options, connection_scopes=scopes)

        return composed

    def _managed_snapshot_fence(self, browser: BrowserAuthority) -> SnapshotFence:
        base = make_snapshot_fence(
            browser,
            self.cache,
            bounded_vertex_admission=True,
            legacy_native_selection=True,
        )
        return self._with_gateway(browser, base)

    def snapshot_fence(self, browser: BrowserAuthority) -> SnapshotFence:
        if (
            not self._bounded_vertex_admission
            and self._vertex_scope_verifier is None
            and self._personal_source is None
        ):
            base = make_snapshot_fence(browser, self.cache)
        else:
            base = make_snapshot_fence(
                browser,
                self.cache,
                vertex_scope_verifier=self._vertex_scope_verifier,
                bounded_vertex_admission=self._bounded_vertex_admission,
                personal_source=self._personal_source,
            )
        return self._with_gateway(browser, base)

    async def managed_launch_selection(
        self, browser: BrowserAuthority, *, slot: PMTSlot = "primary", task: str | None = None
    ) -> SelectedProvider:
        """Read the ordinary local choice without asserting native hard bounds.

        A native subscription selection must use its separate legacy claim
        path; this method is not an execution grant or a production mount.
        """
        from sigma import personal_browser

        if (
            not self.store.explicit_only
            or not self._bounded_vertex_admission
            or not cloud_auth.config().local
            or personal_browser.enabled()
        ):
            raise projects.ProjectError("Managed local provider selection is unavailable.")
        try:
            fence = self._managed_snapshot_fence(browser)
            session = VerifiedSession(browser.owner, browser.generation)
            if self.managed_local_candidate:
                await initialize_verified_sponsored_default(self.store, fence, session)
            selected = await read_selection(self.store, fence, session, slot=slot, task=task)
        except ValueError as exc:
            raise projects.ProjectError("Verified provider selection is unavailable.") from exc
        self.managed_launch_route(selected)
        return selected

    @staticmethod
    def managed_launch_route(
        selected: SelectedProvider,
    ) -> Literal["registered", "native_personal", "native_sponsored"]:
        """Do not route an unknown or contradictory transport to legacy auth."""
        if selected.family == "vertex" and selected.kind == "gemini":
            if selected.transport_mode == "gemini":
                return "registered"
        elif selected.family == "openai":
            if selected.kind == "chatgpt":
                if selected.transport_mode == "chatgpt":
                    return "native_personal"
                if selected.transport_mode == "api_key":
                    scope = selected.scope
                    if (
                        scope.family == "openai"
                        and scope.connection_id == selected.connection_id
                        and scope.inference_principal.startswith("cloud_personal_api_key:")
                        and scope.connection_id
                        == opaque_connection_id(scope.owner, "chatgpt", scope.inference_principal)
                    ):
                        return "registered"
            if selected.kind == "chatgpt_sponsored":
                if selected.transport_mode == "chatgpt":
                    return "native_sponsored"
                if selected.transport_mode == "api_key":
                    return "registered"
        elif (
            selected.family == "gateway"
            and selected.kind == "gateway"
            and selected.transport_mode == "gateway"
        ):
            return "registered"
        raise projects.ProjectError("Verified provider transport is unavailable.")

    async def research_selection(
        self,
        browser: BrowserAuthority,
        project_id: str,
        path: str,
        *,
        slot: PMTSlot = "primary",
        task: str | None = None,
    ) -> SelectedProvider:
        """Resolve actual session payer without imposing bounded native transport."""
        if self.managed_local_candidate:
            if projects.inspect_project(path).project.id != project_id:
                raise projects.ProjectError("Research project identity changed.")
            selected = await self.managed_launch_selection(browser, slot=slot, task=task)
            if self.managed_launch_route(selected) != "registered":
                return selected
        return await self._resolver(browser).selection(project_id, path, slot=slot, task=task)

    async def prefer_registered_research_start(
        self,
        browser: BrowserAuthority,
        project_id: str,
        path: str,
        expected_binding: str,
    ) -> bool:
        """A mixed new session uses the common scheduler and original job cap."""
        if not self.managed_local_candidate:
            return False
        primary = await self.research_selection(browser, project_id, path)
        if primary.connection_id != expected_binding:
            raise projects.ProjectError("AI connection changed before research admission.")
        if self.managed_launch_route(primary) == "registered":
            return True
        secondary = await self.research_selection(browser, project_id, path, slot="secondary")
        return (
            not secondary.require_secondary_absent
            and self.managed_launch_route(secondary) == "registered"
        )

    async def managed_workspace_response(
        self,
        browser: BrowserAuthority,
        selected: SelectedProvider,
        *,
        operation: WorkspaceOperation,
        speaker: chat.Speaker,
        messages: list[dict[str, Any]],
        research_objective: str,
        native_claim: NativeWorkspaceClaim,
        registered_handler: Callable[[], Awaitable[str]],
    ) -> str:
        """Compatibility wrapper for the chat-turn text response."""

        async def registered_result() -> dict[str, Any]:
            return {"text": await registered_handler()}

        result = await self.managed_workspace_domain(
            browser,
            selected,
            operation=operation,
            speaker=speaker,
            messages=messages,
            research_objective=research_objective,
            native_claim=native_claim,
            registered_handler=registered_result,
        )
        text = result.get("text")
        if not isinstance(text, str) or not text.strip():
            raise projects.ProjectError("Managed chat result is invalid.")
        return text

    async def managed_workspace_domain(
        self,
        browser: BrowserAuthority,
        selected: SelectedProvider,
        *,
        operation: WorkspaceOperation,
        speaker: chat.Speaker,
        messages: list[dict[str, Any]],
        research_objective: str,
        native_claim: NativeWorkspaceClaim,
        registered_handler: Callable[[], Awaitable[dict[str, Any]]],
        supervisor_latched: bool = False,
    ) -> dict[str, Any]:
        """Dispatch chat or process-only supervision under the original native claim.

        Lean dossiers require an additional source/resource fence and are not
        admitted here. Research and paper jobs have separate lifecycle contracts.
        """
        from sigma.provider_openai_authority import (
            context_scope,
            credential_fence,
            sponsored_plan_credential_fence,
        )

        workspace = verified_workspace(browser)
        try:
            conversation_id = str(UUID(operation.resource_id))
        except (TypeError, ValueError, AttributeError) as exc:
            raise projects.ProjectError("Invalid managed chat conversation identity.") from exc
        if (
            operation.workspace_id != workspace.workspace_id
            or operation.kind not in ("chat_turn", "chat_supervisor")
            or (operation.kind == "chat_supervisor") != (speaker == "supervisor")
            or (operation.kind != "chat_supervisor" and supervisor_latched)
            or operation.resource_id != conversation_id
            or operation.semantic_v2_sha256 is None
            or selected.scope.owner != browser.owner
            or await self.managed_launch_selection(browser) != selected
        ):
            raise projects.ProjectError("Managed chat intent or provider selection changed.")
        route = self.managed_launch_route(selected)
        if route == "registered":
            return await registered_handler()
        sponsored = route == "native_sponsored"

        def credential_writer():
            if sponsored:
                return sponsored_plan_credential_fence(browser)
            return credential_fence(browser, "chatgpt")

        def require_scope(credential):
            if (
                credential["mode"] != "chatgpt"
                or credential.get("transport") is not None
                or credential["status"] != "connected"
                or not credential["token"]
                or context_scope(browser, selected.kind, credential) != selected.scope
            ):
                raise projects.ProjectError("Managed native credential changed.")

        async with credential_writer() as fresh:
            require_scope(fresh)
            frozen = AuthContext(
                token=fresh["token"],
                mode=fresh["mode"],
                status=fresh["status"],
                identity=fresh["identity"],
                account_label=fresh.get("account_label"),
            )

        claimed = False
        winning_attempt: cloud_research.ProviderAttempt | None = None

        async def claim(
            payload: dict[str, Any], output_tokens: int
        ) -> cloud_research.ProviderAttempt:
            nonlocal claimed, winning_attempt
            if claimed:
                raise projects.ProjectError("Managed native claim cannot be repeated.")
            claimed = True
            # Provider discovery/refresh happened before this short writer
            # sequence. No network or await while holding the auth writer.
            async with credential_writer() as fresh:
                require_scope(fresh)
                if fresh["token"] != frozen["token"]:
                    raise projects.ProjectError("Managed native credential changed.")
                with role_fence(browser) as live, ExitStack() as stack:
                    quota = locked_job_quota(live, browser.owner, self.funding_for(selected))
                    if quota.workspace != workspace:
                        raise projects.ProjectError("Managed native workspace changed.")
                    try:
                        stack.enter_context(selected.dispatch_fence(self.store, browser.owner))
                    except ValueError as exc:
                        raise projects.ProjectError("Managed native selection changed.") from exc
                    attempt = native_claim(
                        live,
                        selected,
                        operation.operation_id,
                        payload,
                        output_tokens,
                        operation=operation,
                    )
                    # Both subscription payers must have a durable non-reusable
                    # claim handle, even when no sponsored accounting row exists.
                    # A legacy None result is not a managed execution grant.
                    identity = attempt.native_claim if attempt is not None else None
                    if (
                        attempt is None
                        or identity is None
                        or identity[:3]
                        != (workspace.workspace_id, operation.operation_id, browser.owner)
                        or attempt.model != selected.model
                        or attempt.native_funding != self.funding_for(selected)
                        or attempt.dispatched
                        or attempt.settled
                    ):
                        raise projects.ProjectError("Managed native claim identity unavailable.")
                    winning_attempt = attempt
                    return attempt

        text = await chat.respond(
            speaker=speaker,
            messages=messages,
            conversation_id=conversation_id,
            model=selected.model,
            reasoning_effort=selected.effort,
            research_objective=research_objective,
            supervisor_latched=supervisor_latched,
            native_launch=chat.NativeChatLaunch(
                frozen, selected.model, selected.effort, sponsored, claim
            ),
        )
        if winning_attempt is None or not winning_attempt.dispatched or not winning_attempt.settled:
            raise projects.ProjectError("Managed native result has no settled original claim.")
        # Transport has completed and finalized the original attempt. Publish
        # synchronously under the native receipt/role transaction before returning
        # a successful result to the client, without querying today's payer.
        from sigma.provider_native_claims import complete_native_workspace

        if operation.kind == "chat_supervisor":
            from sigma.chat_supervisor import parse_assessment
            from sigma.provider_native_claims import complete_native_domain

            # Validate before publication as well as inside the native journal.
            assessment = parse_assessment(text)
            result = complete_native_domain(
                browser,
                operation,
                winning_attempt,
                text=text,
                publish=parse_assessment,
                resource_fence=nullcontext,
            )
            if result != assessment:
                raise projects.ProjectError("Managed native supervisor receipt changed.")
            return result
        result = complete_native_workspace(browser, operation, winning_attempt, text=text)
        if result.get("text") != text:
            raise projects.ProjectError("Managed native result receipt changed.")
        return result

    @staticmethod
    def funding_for(selected: SelectedProvider) -> AuxiliaryFunding:
        if selected.kind == "chatgpt_sponsored":
            return "sponsored"
        if selected.kind == "gemini":
            return "google_project"
        if selected.kind == "chatgpt":
            return "api_key" if selected.transport_mode == "api_key" else "personal"
        if selected.kind == "gateway":
            return "api_key"
        raise projects.ProjectError("Selected provider awaits reviewed execution parity.")

    def _capability(self, route: AdmittedRoute) -> VertexCapability | None:
        binding = route.binding
        if binding.family == "gateway":
            return None
        if binding.kind == "gemini" and (
            self._bounded_vertex_admission or self._vertex_source is not None
        ):
            return reviewed_vertex_capability(binding)
        if (
            binding.kind in ("chatgpt_sponsored", "api_key")
            and binding.effective_openai_mode() == "api_key"
        ):
            return None
        if (
            self._personal_source is not None
            and binding.kind == "chatgpt"
            and binding.funding == "personal"
            and binding.effective_openai_mode() == "chatgpt"
        ):
            return None
        raise projects.ProjectError("Selected provider awaits reviewed execution parity.")

    def router(self) -> APIRouter:
        from sigma.provider_model_test import model_test_router

        router = make_provider_router(
            self.store,
            request_fence=self._request_fence,
            managed_sponsored_default=self.managed_local_candidate,
        )
        router.include_router(model_test_router(self))
        return router

    def _resolver(self, browser: BrowserAuthority) -> RouteResolver:
        gateway_registration = self._gateway_for(browser)
        return RouteResolver(
            browser,
            self.store,
            self.snapshot_fence(browser),
            lambda request, wire, principal: reviewed_policy(
                browser,
                request,
                wire,
                principal,
                gateway_tariffs=(
                    gateway_registration.tariffs_for(wire.binding.model, wire.binding.effort)
                    if gateway_registration is not None and wire.binding.family == "gateway"
                    else None
                ),
                gateway_input_bound=(
                    gateway_registration.input_tokens_bound(wire)
                    if gateway_registration is not None and wire.binding.family == "gateway"
                    else None
                ),
            ),
            vertex_source=self._vertex_source,
            bounded_vertex_admission=self._bounded_vertex_admission,
            vertex_scope_verifier=self._vertex_scope_verifier,
            personal_source=self._personal_source,
            gateway_registration=gateway_registration,
            gateway_registration_current=lambda: self._gateway_for(browser) == gateway_registration,
        )

    async def workspace_selection(self, browser: BrowserAuthority) -> SelectedProvider:
        return await self._resolver(browser).workspace_selection()

    async def workspace_route(
        self, browser: BrowserAuthority, job: WorkspaceJob, budget: ExecutionBudget
    ) -> chat.AdmittedChatRoute:
        op = job.operation
        if budget.auxiliary_budget() != job.budget:
            raise projects.ProjectError("Workspace route budget changed.")
        route = await self._resolver(browser).route(
            AttemptRequest(
                op.scope_key,
                op.scope_key,
                job.job_id,
                op.operation_id,
                budget.call_limit,
                budget.token_limit,
                budget.cost_limit,
                budget.cost_scope,
                attempt_id=job.attempt_id,
                workspace_job=job,
            )
        )
        return chat.AdmittedChatRoute(
            route.binding, route.authority, budget.limits, capability=self._capability(route)
        )

    def agentic_run_scope(
        self, browser: BrowserAuthority, budget: ExecutionBudget
    ) -> agentic.AgenticRunScope:
        resolver = self._resolver(browser)

        @asynccontextmanager
        async def scope(path: str, project_id: str, run_id: str, call_limit: int):
            funding = self.funding_for(await resolver.selection(project_id, path))

            def adapt(route: AdmittedRoute) -> agentic.AdmittedAgenticRoute:
                return agentic.AdmittedAgenticRoute(
                    route.binding,
                    route.authority,
                    capability=self._capability(route),
                    limits=budget.limits,
                )

            lifecycle = agentic_run_scope(
                browser, budget, resolver, funding=funding, adapt_route=adapt
            )
            async with lifecycle(path, project_id, run_id, call_limit) as admitted:
                yield admitted

        return scope

    def research_jobs(
        self,
        browser: BrowserAuthority,
        *,
        budget: ExecutionBudget,
        funding: AuxiliaryFunding = "sponsored",
    ) -> FundedResearchJobs:
        def auxiliary_lifecycle(
            intent: ResearchAuxiliaryIntent, *, verify_checkpoint: Callable[[], None]
        ):
            return self.research_auxiliary_lifecycle(
                browser, budget, intent, verify_checkpoint=verify_checkpoint
            )

        gateway_registration = self._gateway_for(browser)
        return FundedResearchJobs(
            browser,
            budget.auxiliary_budget(),
            funding=funding,
            cumulative_input_limit=budget.cumulative_input_limit,
            auxiliary_lifecycle=auxiliary_lifecycle,
            auxiliary_upper_bound=research_headroom_upper_bound(
                budget.limits,
                vertex_enabled=self._bounded_vertex_admission
                or (self._vertex_source is not None and self._vertex_scope_verifier is not None),
                gateway_tariffs=(
                    gateway_registration.tariffs if gateway_registration is not None else None
                ),
                gateway_input_capacity=(
                    gateway_registration.reviewed_input_capacity
                    if gateway_registration is not None
                    else None
                ),
            ),
        )

    def research_resolver(
        self, browser: BrowserAuthority, budget: ExecutionBudget
    ) -> research_role_scheduler.RouteResolver:
        resolver = self._resolver(browser)

        async def resolve(identity: research_role_scheduler.RoleIdentity):
            request = AttemptRequest(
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
                cumulative_input_limit=budget.cumulative_input_limit,
                slot=role_slot(identity.role),
            )

            def require_intent(binding):
                research_role_scheduler.require_saved_role_intent(identity, binding)

            if self.managed_local_candidate:
                selected = await self.research_selection(
                    browser, identity.project_id, identity.path, slot=request.slot
                )
                if self.managed_launch_route(selected) != "registered":
                    from sigma.provider_native_session_allowance import (
                        NativeSessionAllowanceAuthority,
                    )
                    from sigma.provider_resolver import binding_for

                    if budget.cost_scope != "metered" or budget.cumulative_input_limit is not None:
                        raise projects.ProjectError(
                            "Native Session cannot prove the requested hard cumulative cap."
                        )
                    return research_role_ingress.ResearchRoleRoute(
                        binding_for(browser, selected, request),
                        NativeSessionAllowanceAuthority(
                            browser, self.store, selected, identity.path, budget, require_intent
                        ),
                        budget.limits,
                        native_allowance=True,
                    )
            route = await resolver.route(request, require_intent=require_intent)
            return research_role_ingress.ResearchRoleRoute(
                route.binding,
                route.authority,
                budget.limits,
                vertex_capability=self._capability(route),
            )

        return resolve

    @asynccontextmanager
    async def research_auxiliary_lifecycle(
        self,
        browser: BrowserAuthority,
        budget: ExecutionBudget,
        intent: ResearchAuxiliaryIntent,
        *,
        verify_checkpoint: Callable[[], None],
    ):
        """One registered semantic task in the existing funded research job."""
        resolver = self._resolver(browser)
        task = intent.purpose
        selected = await self.research_selection(browser, intent.project_id, intent.path, task=task)
        funding = self.funding_for(selected)
        native_allowance = (
            self.managed_local_candidate and self.managed_launch_route(selected) != "registered"
        )
        if native_allowance and (
            budget.cost_scope != "metered" or budget.cumulative_input_limit is not None
        ):
            raise projects.ProjectError(
                "Native auxiliary task cannot prove the requested hard cumulative cap."
            )
        request = AttemptRequest(
            intent.project_id,
            intent.path,
            intent.session_id,
            intent.session_id,
            budget.call_limit,
            budget.token_limit,
            budget.cost_limit,
            budget.cost_scope,
            ExecutionIdentity("session", intent.session_id),
            intent.attempt_id,
            cumulative_input_limit=budget.cumulative_input_limit,
            task=task,
        )
        with research_auxiliary_scope(
            browser,
            intent,
            budget=budget.auxiliary_budget(),
            funding=funding,
            verify_checkpoint=verify_checkpoint,
        ):
            if native_allowance:
                from sigma.provider_native_session_allowance import NativeSessionAllowanceAuthority
                from sigma.provider_resolver import binding_for

                route = AdmittedRoute(
                    binding_for(browser, selected, request),
                    NativeSessionAllowanceAuthority(
                        browser,
                        self.store,
                        selected,
                        intent.path,
                        budget,
                        lambda _binding: verify_checkpoint(),
                    ),
                )
            else:
                route = await resolver.route(
                    request,
                    require_intent=lambda binding: verify_checkpoint(),
                    research_auxiliary=intent,
                )
            yield research_role_ingress.ResearchRoleRoute(
                route.binding,
                route.authority,
                budget.limits,
                vertex_capability=self._capability(route) if not native_allowance else None,
                native_allowance=native_allowance,
            )

    def proposal_lifecycle(self, browser: BrowserAuthority, budget: ExecutionBudget):
        resolver = self._resolver(browser)

        @asynccontextmanager
        async def lifecycle(path: str, project_id: str, request_id: str, owner: str):
            execution = ExecutionIdentity("proposal", request_id)
            locator = execution_locator(browser, path)
            funding = self.funding_for(await resolver.selection(project_id, path))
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
                    funding=funding,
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
                yield proposals.AdmittedProposalRoute(
                    route.binding,
                    route.authority,
                    budget.limits,
                    capability=self._capability(route),
                )
            finally:
                finish_auxiliary(job)

        return lifecycle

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
        require_new_paper: bool = False,
    ):
        published = paper_inference.current_automatic_score()
        if published is not None and not continue_paper:
            raise projects.ProjectError("Published scoring requires funded continuation.")
        execution = ExecutionIdentity("paper", run_id, published)
        locator = execution_locator(browser, project_path)
        selected = await self.research_selection(browser, project_id, project_path)
        funding = self.funding_for(selected)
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
                funding=funding,
                require_new_paper=require_new_paper,
            )
        try:
            resolver = self.paper_resolver(
                browser,
                project_id=project_id,
                project_path=project_path,
                run_id=run_id,
                job_id=job.job_id,
                budget=budget,
                auxiliary_job=job,
            )
            # Native paper dispatch must claim against this exact job and budget;
            # expose them on the callable resolver without changing its call API.
            cast(Any, resolver).auxiliary_job = job
            cast(Any, resolver).execution_budget = budget
            yield resolver
        finally:
            finish_auxiliary(job)

    def paper_auxiliary(
        self, browser: BrowserAuthority, budget: ExecutionBudget, *, task: str | None = None
    ) -> paper_inference.PaperAuxiliaryAdmission:
        resolver = self._resolver(browser)

        @asynccontextmanager
        async def lifecycle(identity: paper_inference.PaperAuxiliaryIdentity):
            if identity.kind not in ("score", "eli5", "preview"):
                raise projects.ProjectError("Paper auxiliary operation unavailable.")
            execution = ExecutionIdentity(identity.kind, identity.operation_id)
            locator = execution_locator(browser, identity.path)
            funding = self.funding_for(
                await resolver.selection(identity.project_id, identity.path, task=task)
            )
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
                    funding=funding,
                )
            try:

                async def resolve(project_id: str | None, path: str | None, schema: str):
                    expected = paper_inference.auxiliary_schema(identity)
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
                            task=task,
                        ),
                        require_intent=lambda binding: paper_inference.require_auxiliary_intent(
                            identity
                        ),
                        auxiliary_job=job,
                    )
                    return paper_inference.PaperRoute(
                        route.binding,
                        route.authority,
                        capability=self._capability(route),
                        limits=budget.limits,
                    )

                yield resolve
            finally:
                finish_auxiliary(job)

        return paper_inference.PaperAuxiliaryAdmission(
            self.paper_selection(browser, task=task), lifecycle
        )

    def paper_selection(
        self, browser: BrowserAuthority, *, task: str | None = None
    ) -> paper_inference.SelectionResolver:
        resolver = self._resolver(browser)

        async def select(project_id: str, project_path: str):
            selected = await resolver.selection(project_id, project_path, task=task)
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
            return paper_inference.PaperRoute(
                route.binding,
                route.authority,
                capability=self._capability(route),
                limits=budget.limits,
            )

        return resolve
