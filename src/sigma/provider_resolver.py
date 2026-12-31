"""Detached server-side selection and project admission resolver.

Only trusted domain callers construct AttemptRequest; no API request DTO.
Exact project path authorization and the domain's execution lease must be
held through intent commit. No selection from archived project history.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from sigma import cloud_auth, cloud_workspaces, gemini_connection, projects
from sigma.inference_adapter import AttemptAuthority, InferenceBinding, WireAdmission
from sigma.provider_accounting import CandidateTariffs
from sigma.provider_admission import AdmissionPolicy
from sigma.provider_gateway import GatewayAttemptAuthority, GatewayProviderRegistration
from sigma.provider_inventory import (
    VertexScopeVerifier,
    auto_dispatch_authorized,
    supported_dispatch_kinds,
)
from sigma.provider_lifecycle import (
    BrowserAuthority,
    FencedRole,
    GeminiAttemptAuthority,
    PersonalCompetitionFence,
)
from sigma.provider_openai_authority import OpenAIAttemptAuthority, competing_personal_store
from sigma.provider_personal_evidence import VerifiedPersonalBoundSource
from sigma.provider_pmt import PMTSlot
from sigma.provider_pricing import reviewed_gateway_bounds, reviewed_openai_bounds
from sigma.provider_project_fence import (
    ExecutionIdentity,
    execution_locator,
    project_admission_fence,
)
from sigma.provider_router import (
    SelectedProvider,
    SnapshotFence,
    VerifiedSession,
    read_selection,
)
from sigma.provider_routing import CatalogScope, Kind
from sigma.provider_settings import ProviderSettings, SavedSelection
from sigma.provider_vertex_preflight import EntitlementSource, PreparedVertexEvidence
from sigma.provider_workspace_operations import (
    WorkspaceJob,
    is_workspace_scope,
    require_selection,
    verified_workspace,
    workspace_fence,
    workspace_scope_key,
)

if TYPE_CHECKING:
    from sigma.provider_auxiliary_jobs import AuxiliaryJob
    from sigma.provider_research_auxiliary import ResearchAuxiliaryIntent


@dataclass(frozen=True)
class AttemptRequest:
    project_id: str
    project_path: str
    job_id: str
    operation_id: str
    call_limit: int
    token_limit: int
    cost_limit: Decimal | None
    cost_scope: Literal["all_provider", "metered"]
    execution: ExecutionIdentity | None = None
    attempt_id: str | None = None
    workspace_job: WorkspaceJob | None = None
    cumulative_input_limit: int | None = None
    slot: PMTSlot = "primary"
    task: str | None = None


@dataclass(frozen=True)
class AdmittedRoute:
    binding: InferenceBinding
    authority: AttemptAuthority


def binding_for(
    browser: BrowserAuthority,
    selected: SelectedProvider,
    request: AttemptRequest,
    *,
    gateway_registration: GatewayProviderRegistration | None = None,
) -> InferenceBinding:
    scope = selected.scope
    if (
        scope.owner != browser.owner
        or scope.connection_id != selected.connection_id
        or scope.family != selected.family
    ):
        raise projects.ProjectError("Selected provider scope changed.")
    if selected.reasoning_mode != "standard" and (
        selected.reasoning_mode != "pro"
        or selected.kind != "chatgpt_sponsored"
        or selected.transport_mode != "api_key"
        or selected.catalog_current is None
        or not selected.catalog_current()
    ):
        raise projects.ProjectError("Pro reasoning requires verified Sponsored API-key selection.")
    if selected.kind == "gateway":
        if (
            gateway_registration is None
            or scope != gateway_registration.scope(browser)
            or selected.transport_mode != "gateway"
            or not gateway_registration.allows_choice(selected.model, selected.effort)
        ):
            raise projects.ProjectError("Registered gateway selection changed.")
        tariffs = gateway_registration.tariffs_for(selected.model, selected.effort)
        return InferenceBinding(
            browser.owner,
            request.project_id,
            request.operation_id,
            request.attempt_id or uuid4().hex,
            scope.connection_id,
            "gateway",
            "gateway",
            "api_key",
            scope.inference_principal,
            None,
            None,
            scope.authorization_generation,
            selected.model,
            selected.effort,
            candidate_models=tuple(dict.fromkeys(row.model for row in tariffs.candidates)),
            default_candidate_model=(
                gateway_registration.default_candidate_model
                if selected.model == gateway_registration.model
                else selected.model
            ),
        )
    builder = _BINDING_BUILDERS.get(selected.kind)
    if builder is None:
        raise projects.ProjectError("Selected provider transport changed.")
    return builder(browser, selected, request)


def _gemini_binding(
    browser: BrowserAuthority, selected: SelectedProvider, request: AttemptRequest
) -> InferenceBinding:
    scope = selected.scope
    if scope.family != "vertex" or selected.transport_mode not in (None, "gemini"):
        raise projects.ProjectError("Selected provider transport changed.")
    return InferenceBinding(
        browser.owner,
        request.project_id,
        request.operation_id,
        request.attempt_id or uuid4().hex,
        scope.connection_id,
        "vertex",
        "gemini",
        "google_project",
        scope.inference_principal,
        scope.billing_project,
        scope.location,
        scope.authorization_generation,
        selected.model,
        selected.effort,
        reasoning_mode=selected.reasoning_mode,
    )


def _personal_binding(
    browser: BrowserAuthority, selected: SelectedProvider, request: AttemptRequest
) -> InferenceBinding:
    scope = selected.scope
    if scope.family != "openai" or selected.transport_mode not in (None, "chatgpt", "api_key"):
        raise projects.ProjectError("Selected provider transport changed.")
    direct_key = selected.transport_mode == "api_key"
    if direct_key != scope.inference_principal.startswith("cloud_personal_api_key:"):
        raise projects.ProjectError("Selected provider credential method changed.")
    return InferenceBinding(
        browser.owner,
        request.project_id,
        request.operation_id,
        request.attempt_id or uuid4().hex,
        scope.connection_id,
        "openai",
        "api_key" if direct_key else "chatgpt",
        "api_key" if direct_key else "personal",
        scope.inference_principal,
        None,
        None,
        scope.authorization_generation,
        selected.model,
        selected.effort,
        reasoning_mode=selected.reasoning_mode,
    )


def _sponsored_binding(
    browser: BrowserAuthority, selected: SelectedProvider, request: AttemptRequest
) -> InferenceBinding:
    scope = selected.scope
    if scope.family != "openai" or selected.transport_mode not in (None, "api_key", "chatgpt"):
        raise projects.ProjectError("Selected provider transport changed.")
    return InferenceBinding(
        browser.owner,
        request.project_id,
        request.operation_id,
        request.attempt_id or uuid4().hex,
        scope.connection_id,
        "openai",
        "chatgpt_sponsored",
        "sponsored",
        scope.inference_principal,
        None,
        None,
        scope.authorization_generation,
        selected.model,
        selected.effort,
        # The absent transport is retained only for detached legacy bindings.
        # Never infer an explicit API-key transport from Sponsored funding.
        openai_mode=selected.transport_mode,
        reasoning_mode=selected.reasoning_mode,
    )


# The resolver owns exact scope and policy validation. Provider builders own
# transport, funding and physical credential identity; no default builder.
_BINDING_BUILDERS: dict[
    Kind, Callable[[BrowserAuthority, SelectedProvider, AttemptRequest], InferenceBinding]
] = {
    "gemini": _gemini_binding,
    "chatgpt": _personal_binding,
    "chatgpt_sponsored": _sponsored_binding,
}


class RouteResolver:
    """Domain-specific authority consumes fresh reviewed selection.

    The domain supplies a lock-held project authorization callback, NOT merely
    an ACL lookup. Until that project/lease fence is implemented and reviewed,
    no domain registration is allowed. The resolver never switches billing.
    """

    def __init__(
        self,
        browser: BrowserAuthority,
        store: ProviderSettings,
        snapshot: SnapshotFence,
        policy_factory: Callable[
            [AttemptRequest, WireAdmission, cloud_auth.Principal], AdmissionPolicy
        ],
        *,
        vertex_source: EntitlementSource | None = None,
        bounded_vertex_admission: bool = False,
        vertex_scope_verifier: VertexScopeVerifier | None = None,
        personal_source: VerifiedPersonalBoundSource | None = None,
        sponsored_bound_verifier: Callable[[InferenceBinding, int], bool] | None = None,
        gateway_registration: GatewayProviderRegistration | None = None,
        gateway_registration_current: Callable[[], bool] | None = None,
    ) -> None:
        self.browser = browser
        self.store = store
        self.snapshot = snapshot
        self.policy_factory = policy_factory
        self.vertex_source = vertex_source
        self.bounded_vertex_admission = bounded_vertex_admission
        self.vertex_scope_verifier = vertex_scope_verifier
        self.personal_source = personal_source
        self.sponsored_bound_verifier = sponsored_bound_verifier
        self.gateway_registration = gateway_registration
        self.gateway_registration_current = gateway_registration_current

    async def selection(
        self,
        project_id: str,
        project_path: str,
        *,
        slot: PMTSlot = "primary",
        task: str | None = None,
    ) -> SelectedProvider:
        # Read-only preflight, same verified project identity; no attempt ID.
        view = projects.inspect_project(project_path)
        if view.project.id != project_id or is_workspace_scope(project_id):
            raise projects.ProjectError("Project identity changed.")
        return await self._selection_for_scope(project_id, slot=slot, task=task)

    async def workspace_selection(self) -> SelectedProvider:
        workspace = verified_workspace(self.browser)
        return await self._selection_for_scope(workspace_scope_key(workspace.workspace_id))

    async def _selection_for_scope(
        self, project_id: str, *, slot: PMTSlot = "primary", task: str | None = None
    ) -> SelectedProvider:
        def personal_pair_authorized(scope: CatalogScope, model: str, effort: str) -> bool:
            return self.personal_source is not None and self.personal_source.verifies_scope(
                scope, project_id, model, effort
            )

        try:
            selected = await read_selection(
                self.store,
                self.snapshot,
                VerifiedSession(self.browser.owner, self.browser.generation),
                slot=slot,
                task=task,
                personal_pair_authorized=personal_pair_authorized,
            )
        except ValueError as exc:
            message = "Select an authorized provider connection."
            if str(exc) == "No verified Personal scope output-bound evidence.":
                message = str(exc)
            elif str(exc) != message:
                message = "Verified provider selection is unavailable."
            raise projects.ProjectError(message) from None
        if (
            self.bounded_vertex_admission
            or self.vertex_scope_verifier is not None
            or self.personal_source is not None
        ):
            saved = (
                self.store.initialize(self.browser.owner)
                if selected.slot == "primary"
                else self.store.selection(self.browser.owner, slot=selected.slot)
            )
            if (
                saved.requested not in (None, selected.connection_id)
                or saved.revision != selected.selection_revision
                or (self.bounded_vertex_admission and saved.requested != selected.connection_id)
            ):
                raise projects.ProjectError("Saved provider selection changed.")
        if selected.transport_mode is None:
            raise projects.ProjectError("Verified provider transport is unavailable.")
        if selected.kind == "gateway" and (
            self.gateway_registration is None
            or selected.transport_mode != "gateway"
            or selected.scope != self.gateway_registration.scope(self.browser)
            or not self.gateway_registration.allows_choice(selected.model, selected.effort)
            or selected.catalog_current is None
            or not selected.catalog_current()
            or (
                self.gateway_registration_current is not None
                and not self.gateway_registration_current()
            )
        ):
            raise projects.ProjectError("Registered gateway selection is unavailable.")
        if (
            selected.kind == "chatgpt_sponsored"
            and selected.transport_mode == "chatgpt"
            and self.sponsored_bound_verifier is None
        ):
            raise projects.ProjectError("No verified Sponsored plan output-bound evidence.")
        if selected.kind == "chatgpt" and selected.transport_mode == "api_key":
            saved_key = (
                self.store.initialize(self.browser.owner)
                if selected.slot == "primary"
                else self.store.selection(self.browser.owner, slot=selected.slot)
            )
            if (
                saved_key.requested != selected.connection_id
                or saved_key.revision != selected.selection_revision
                or selected.catalog_current is None
                or not selected.catalog_current()
            ):
                raise projects.ProjectError(
                    "Direct API-key selection must be explicit and verified."
                )
        if (
            selected.kind == "chatgpt"
            and selected.transport_mode != "api_key"
            and (
                self.personal_source is None
                or not self.personal_source.verifies_scope(
                    selected.scope, project_id, selected.model, selected.effort
                )
            )
        ):
            # A tagged workspace scope needs its own verified observation.
            # A grant for any individual project is not transferable.
            raise projects.ProjectError("No verified Personal scope output-bound evidence.")
        if (
            selected.kind == "gemini"
            and not self.bounded_vertex_admission
            and (
                selected.model != "gemini-3.5-flash"
                or selected.effort != "high"
                or self.vertex_source is None
                or self.vertex_scope_verifier is None
                or not self.vertex_scope_verifier(selected.scope, project_id)
            )
        ):
            raise projects.ProjectError("No verified Vertex project entitlement.")
        return selected

    async def route(
        self,
        request: AttemptRequest,
        *,
        require_intent: Callable[[InferenceBinding], None] | None = None,
        auxiliary_job: AuxiliaryJob | None = None,
        research_auxiliary: ResearchAuxiliaryIntent | None = None,
    ) -> AdmittedRoute:
        workspace_job = request.workspace_job
        if workspace_job is not None:
            op = workspace_job.operation
            if op.kind == "test_model":
                raise projects.ProjectError("Diagnostic model dispatch is not enabled.")
            if (
                request.execution is not None
                or auxiliary_job is not None
                or research_auxiliary is not None
                or require_intent is not None
                or (
                    request.project_id,
                    request.project_path,
                    request.job_id,
                    request.operation_id,
                    request.attempt_id,
                )
                != (
                    op.scope_key,
                    op.scope_key,
                    workspace_job.job_id,
                    op.operation_id,
                    workspace_job.attempt_id,
                )
                or (request.call_limit, request.token_limit, request.cost_scope, request.cost_limit)
                != workspace_job.budget
                or workspace_job.owner != self.browser.owner
            ):
                raise projects.ProjectError("Workspace route identity changed.")
        elif request.execution is None or is_workspace_scope(request.project_id):
            raise projects.ProjectError("Verified project execution identity is required.")
        if research_auxiliary is not None and (
            request.execution is None
            or request.execution.kind != "session"
            or require_intent is None
            or auxiliary_job is not None
            or (
                request.project_path,
                request.project_id,
                request.job_id,
                request.operation_id,
                request.execution.run_id,
                request.attempt_id,
            )
            != (
                research_auxiliary.path,
                research_auxiliary.project_id,
                research_auxiliary.session_id,
                research_auxiliary.session_id,
                research_auxiliary.session_id,
                research_auxiliary.attempt_id,
            )
        ):
            raise projects.ProjectError("Research auxiliary route identity changed.")
        selection = (
            await self.workspace_selection()
            if workspace_job is not None
            else await self.selection(
                request.project_id, request.project_path, slot=request.slot, task=request.task
            )
        )
        if workspace_job is not None:
            require_selection(workspace_job, selection)
        binding = binding_for(
            self.browser, selection, request, gateway_registration=self.gateway_registration
        )
        saved = (
            self.store.initialize(self.browser.owner)
            if selection.slot == "primary"
            else self.store.selection(self.browser.owner, slot=selection.slot)
        )
        if saved.revision != selection.selection_revision or (
            self.bounded_vertex_admission and saved.requested != selection.connection_id
        ):
            raise projects.ProjectError("Saved provider selection changed.")
        auto = saved.requested is None and self.vertex_scope_verifier is not None
        personal_source = self.personal_source
        personal_competition: PersonalCompetitionFence | None = None
        if saved.requested is None and personal_source is not None and binding.kind != "chatgpt":

            def compete():
                return competing_personal_store(self.browser, personal_source)

            personal_competition = compete

        execution = request.execution
        if (
            execution is not None
            and execution.kind == "session"
            and (execution.run_id != request.operation_id or execution.run_id != request.job_id)
        ):
            raise projects.ProjectError("Research operation and job identity changed.")
        if (
            execution is not None
            and execution.kind
            in (
                "proposal",
                "score",
                "eli5",
                "preview",
                "agentic",
                "research_qa",
                "text_conversion",
            )
            and (auxiliary_job is None or require_intent is None)
        ):
            raise projects.ProjectError("Operation requires registered auxiliary authority.")
        if auxiliary_job is not None and (
            execution is None
            or execution.kind != auxiliary_job.kind
            or execution.run_id != auxiliary_job.operation_id
            or request.operation_id != auxiliary_job.operation_id
            or request.job_id != auxiliary_job.job_id
            or request.project_id != auxiliary_job.project_id
            or self.browser.owner != auxiliary_job.owner
        ):
            raise projects.ProjectError("Auxiliary operation and job identity changed.")
        # Capture the canonical project locator before the provider/role fence.
        # Revalidate it under the actual project lock at intent time.
        locator = (
            workspace_job.operation.scope_key
            if workspace_job is not None
            else execution_locator(self.browser, request.project_path)
        )

        @contextmanager
        def project_fence():
            if workspace_job is not None:
                with workspace_fence(self.browser, workspace_job):
                    yield
                return
            assert execution is not None
            with project_admission_fence(
                self.browser, request.project_id, request.project_path, execution, locator
            ):
                if require_intent is not None:
                    require_intent(binding)
                yield

        def checked_policy(wire: WireAdmission, result: AdmissionPolicy) -> AdmissionPolicy:
            if wire.binding != binding:
                raise projects.ProjectError("Inference binding changed.")
            if (
                result.job_id != request.job_id
                or result.call_limit != request.call_limit
                or result.token_limit != request.token_limit
                or result.cost_limit != request.cost_limit
                or result.cost_scope != request.cost_scope
                or result.cumulative_input_limit != request.cumulative_input_limit
            ):
                raise projects.ProjectError("Provider budget policy changed.")
            return replace(
                result,
                project_relpath=locator,
                job_kind=(
                    "workspace"
                    if workspace_job is not None
                    else "research"
                    if execution is not None and execution.kind == "session"
                    else "auxiliary"
                ),
                auxiliary_job=auxiliary_job,
                research_auxiliary=research_auxiliary,
                workspace_job=workspace_job,
            )

        def policy(wire: WireAdmission, principal: cloud_auth.Principal) -> AdmissionPolicy:
            if wire.binding != binding:
                raise projects.ProjectError("Inference binding changed.")
            return checked_policy(wire, self.policy_factory(request, wire, principal))

        def vertex_policy(
            wire: WireAdmission,
            principal: cloud_auth.Principal,
            prepared: PreparedVertexEvidence,
        ) -> AdmissionPolicy:
            if wire.binding != binding:
                raise projects.ProjectError("Inference binding changed.")
            result = reviewed_policy(
                self.browser, request, wire, principal, vertex_evidence=prepared
            )
            return checked_policy(wire, result)

        @contextmanager
        def selection_fence(service: gemini_connection.GeminiService | None, live: FencedRole):
            if (
                binding.family == "vertex"
                and not self.bounded_vertex_admission
                and (
                    self.vertex_scope_verifier is None
                    or not self.vertex_scope_verifier(selection.scope, request.project_id)
                )
            ):
                raise projects.ProjectError("Vertex project entitlement expired or changed.")

            if (
                binding.kind == "chatgpt"
                and selection.task is not None
                and (
                    personal_source is None
                    or not personal_source.verifies_scope(
                        selection.scope, request.project_id, *selection.preference_pair
                    )
                    or not personal_source.verifies_scope(
                        selection.scope, request.project_id, binding.model, binding.effort
                    )
                )
            ):
                raise projects.ProjectError("Personal project entitlement expired or changed.")

            def authorized(saved: SavedSelection) -> bool:
                if binding.kind == "gateway":
                    # Gateway credentials are explicitly selected; never Auto-fallback.
                    return False
                if self.bounded_vertex_admission:
                    # No Auto dispatch in the new explicitly selected mode.
                    return False
                if binding.kind == "chatgpt":
                    return personal_source is not None and personal_source.verifies_scope(
                        selection.scope, request.project_id, binding.model, binding.effort
                    )
                if not auto:
                    return (
                        binding.kind == "chatgpt_sponsored"
                        and self.vertex_scope_verifier is None
                        and supported_dispatch_kinds() == frozenset({"chatgpt_sponsored"})
                    )
                if service is None or self.vertex_scope_verifier is None:
                    return False
                return auto_dispatch_authorized(
                    self.browser,
                    service,
                    live,
                    binding,
                    saved.last_selected,
                    self.vertex_scope_verifier,
                )

            with ExitStack() as stack:
                try:
                    stack.enter_context(
                        selection.dispatch_fence(
                            self.store, binding.owner, auto_selection=authorized
                        )
                    )
                except ValueError as exc:
                    raise projects.ProjectError("Saved provider selection changed.") from exc
                if binding.kind == "api_key" and (
                    selection.catalog_current is None or not selection.catalog_current()
                ):
                    raise projects.ProjectError("Direct API-key model evidence changed.")
                if binding.kind == "gateway" and (
                    selection.catalog_current is None
                    or not selection.catalog_current()
                    or (
                        self.gateway_registration_current is not None
                        and not self.gateway_registration_current()
                    )
                ):
                    raise projects.ProjectError("Gateway registration changed before dispatch.")
                yield

        authority: AttemptAuthority
        if binding.family == "gateway":
            if self.gateway_registration is None:
                raise projects.ProjectError("No registered gateway authority.")
            authority = GatewayAttemptAuthority(
                self.browser,
                self.gateway_registration,
                policy,
                project_fence=project_fence,
                selection_fence=selection_fence,
            )
        elif binding.family == "vertex":
            authority = GeminiAttemptAuthority(
                self.browser,
                vertex_policy,
                entitlement_source=self.vertex_source,
                bounded_vertex_admission=self.bounded_vertex_admission,
                project_fence=project_fence,
                selection_fence=selection_fence,
                personal_competition=personal_competition,
            )
        else:
            authority = OpenAIAttemptAuthority(
                self.browser,
                policy,
                project_fence=project_fence,
                selection_fence=selection_fence,
                require_competing_vertex_vault=auto and binding.kind != "chatgpt",
                personal_bound_verifier=self.personal_source,
                sponsored_bound_verifier=self.sponsored_bound_verifier,
                personal_competition=personal_competition,
            )
        return AdmittedRoute(binding, authority)


def reviewed_policy(
    browser: BrowserAuthority,
    request: AttemptRequest,
    wire: WireAdmission,
    principal: cloud_auth.Principal,
    *,
    vertex_evidence: PreparedVertexEvidence | None = None,
    gateway_tariffs: CandidateTariffs | None = None,
    gateway_input_bound: int | None = None,
) -> AdmissionPolicy:
    """Pure quota policy after independent project/execution authorization.

    Vertex requires exact preflight evidence and retains full-capacity bounds.
    """
    workspace = cloud_workspaces.current()
    if (
        workspace is None
        or workspace.verified_subject != browser.owner
        or principal.subject != browser.owner
        or wire.binding.project != request.project_id
        or wire.binding.operation_id != request.operation_id
    ):
        raise projects.ProjectError("Provider project authority changed.")
    if wire.binding.family == "vertex":
        if vertex_evidence is None:
            raise projects.ProjectError("No reviewed Vertex entitlement evidence.")
        bounds = vertex_evidence.bounds(wire, now=int(time.time()))
    elif wire.binding.family == "gateway":
        if gateway_tariffs is None:
            raise projects.ProjectError("No reviewed gateway tariff evidence.")
        bounds = reviewed_gateway_bounds(wire, gateway_tariffs, input_bound=gateway_input_bound)
    else:
        bounds = reviewed_openai_bounds(wire)
    return AdmissionPolicy(
        request.job_id,
        workspace.workspace_id,
        bounds.input_tokens,
        bounds.output_tokens,
        request.call_limit,
        request.token_limit,
        request.cost_limit,
        bounds.tariff,
        True,
        request.cost_scope,
        browser.generation,
        cumulative_input_limit=request.cumulative_input_limit,
    )
