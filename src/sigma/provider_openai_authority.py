"""Concrete store-locked OpenAI credential authority for signed-in accounts.

Only explicitly configured modes with a matching B1 transport may dispatch.
The existing Personal remote worker requires broker-side atomic admission;
an HTTP status check alone cannot serialize disconnect against dispatch.
Default sponsored ChatGPT plan transport requires separate reviewed bound evidence.
No ambient API key fallback and no external requests inside lifecycle locks.
"""

from __future__ import annotations

import hmac
import json
import time
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager, nullcontext

from sigma import (
    ai_store,
    chatgpt_auth,
    cloud_auth,
    cloud_personal,
    cloud_sponsor,
    cloud_workspaces,
    gemini_connection,
)
from sigma.config_secrets import secret_value
from sigma.inference_adapter import (
    AttemptReceipt,
    CredentialLease,
    InferenceBinding,
    WireAdmission,
    openai_reasoning_payload,
)
from sigma.openai_connection import AuthContext, sponsored_auth_context
from sigma.projects import ProjectError
from sigma.provider_admission import AdmissionPolicy, finish_intent, reserve_intent
from sigma.provider_inventory import api_key_scope, opaque_connection_id, openai_scope
from sigma.provider_lifecycle import (
    BrowserAuthority,
    PersonalCompetitionFence,
    ProjectFence,
    SelectionFence,
    locked_quota,
    reject_personal_competition,
    role_fence,
)
from sigma.provider_personal_evidence import VerifiedPersonalBoundSource
from sigma.provider_routing import CatalogScope, ConnectionOption, Kind


def _verified_workspace(browser: BrowserAuthority) -> cloud_workspaces.Workspace:
    verified = BrowserAuthority.verify(browser.proof)
    workspace = cloud_workspaces.current()
    if (
        verified.owner != browser.owner
        or verified.generation != browser.generation
        or workspace is None
        or workspace.guest
        or workspace.verified_subject != browser.owner
    ):
        raise ProjectError("Provider session or workspace changed.")
    return workspace


def _kind(binding: InferenceBinding) -> Kind:
    if (binding.kind, binding.funding) in (("chatgpt", "personal"), ("api_key", "api_key")):
        return "chatgpt"
    if binding.kind == "chatgpt_sponsored" and binding.funding == "sponsored":
        return "chatgpt_sponsored"
    raise ProjectError("Unsupported OpenAI funding binding.")


def context_scope(browser: BrowserAuthority, kind: Kind, context: AuthContext) -> CatalogScope:
    identifier = opaque_connection_id(browser.owner, kind, context["identity"])
    option = ConnectionOption(browser.owner, identifier, kind, "available", True)
    scope = openai_scope(browser.owner, option, context)
    if scope is None:
        raise ProjectError("OpenAI credential unavailable.")
    return scope


@asynccontextmanager
async def _direct_key_fence(
    browser: BrowserAuthority,
) -> AsyncIterator[tuple[AuthContext, CatalogScope]]:
    # The owner vault and its rotation nonce are supplied by the configuration
    # lane. A token fingerprint alone would permit remove/re-enroll ABA.
    from sigma.provider_api_key import credential_fence as owner_key_fence

    async with owner_key_fence(browser) as credential:
        if credential is None:
            raise ProjectError("Direct API-key credential unavailable.")
        context = credential.context
        if context["mode"] != "api_key" or context["status"] != "connected":
            raise ProjectError("Direct API-key credential unavailable.")
        yield context, api_key_scope(browser.owner, credential)


@asynccontextmanager
async def _attempt_credential_fence(
    browser: BrowserAuthority, binding: InferenceBinding
) -> AsyncIterator[tuple[AuthContext, CatalogScope]]:
    if binding.kind == "api_key":
        async with _direct_key_fence(browser) as fresh:
            yield fresh
        return
    kind = _kind(binding)
    fence = (
        sponsored_plan_credential_fence(browser)
        if kind == "chatgpt_sponsored" and binding.effective_openai_mode() == "chatgpt"
        else credential_fence(browser, kind)
    )
    async with fence as context:
        yield context, context_scope(browser, kind, context)


def _matches(binding: InferenceBinding, scope: CatalogScope) -> bool:
    return (
        binding.family == "openai"
        and scope.family == "openai"
        and binding.owner == scope.owner
        and binding.connection_id == scope.connection_id
        and binding.inference_principal == scope.inference_principal
        and binding.authorization_generation == scope.authorization_generation
    )


def _personal_context_from_state(
    workspace: cloud_workspaces.Workspace, state: Mapping
) -> AuthContext:
    selected = state.get("active")
    account = state.get("accounts", {}).get(selected)
    if (
        state.get("mode") != "chatgpt"
        or not account
        or not account.get("access_token")
        or account["expires_at"] <= time.time()
        or not chatgpt_auth.PLAN_SCOPES.issubset(account["scopes"])
    ):
        raise ProjectError("Personal ChatGPT authorization changed.")
    return AuthContext(
        token=account["access_token"],
        mode="chatgpt",
        status="connected",
        identity=f"cloud_personal_chatgpt:{workspace.subject_hash}:{selected}",
        account_label=account.get("email") or account.get("name"),
    )


@asynccontextmanager
async def credential_fence(browser: BrowserAuthority, kind: Kind) -> AsyncIterator[AuthContext]:
    """Re-read actual credential state under the same writer lock as disconnect.

    API-key sponsorship is an operator-owned configuration, not a user-owned
    vault. Restrict it to the explicitly selected deployment transport and
    reread the configured secret; environment/secret rotation must be
    operator-serialized with process lifecycle before activation.
    """
    from sigma import personal_browser

    workspace = _verified_workspace(browser)
    if kind == "chatgpt":
        if not cloud_auth.config().local or personal_browser.enabled():
            raise ProjectError("Personal worker atomic admission is not available.")
        path = ai_store.personal_directory_for_subject(browser.owner)
        denial: ProjectError | None = None
        async with ai_store.transaction_at(path) as state:
            # ProjectError subclasses ValueError. The storage transaction
            # normalizes ValueError to an owned-file error; preserve typed
            # domain denials from this read-only fence after releasing it.
            try:
                yield _personal_context_from_state(workspace, state)
            except ProjectError as exc:
                denial = exc
        if denial is not None:
            raise denial
        return
    if kind != "chatgpt_sponsored":
        raise ProjectError("Unsupported OpenAI credential connection.")
    if cloud_sponsor.inference_provider() != "api_key":
        raise ProjectError("Sponsored ChatGPT plan transport awaits adapter parity.")
    token = secret_value("SIGMA_CLOUD_OPENAI_API_KEY")
    if not token or not cloud_auth.sponsored_access_enabled():
        raise ProjectError("Sponsored API authorization unavailable.")
    yield AuthContext(
        token=token,
        mode="api_key",
        status="connected",
        identity=f"cloud_service_api_key:{workspace.subject_hash}",
    )


def _sponsored_plan_context_from_state(
    workspace: cloud_workspaces.Workspace, state: dict
) -> AuthContext:
    """Read only the operator's currently designated native plan account."""
    email = cloud_sponsor.expected_email()
    selected = cloud_sponsor._designated_account_id(state, email)
    account = state.get("accounts", {}).get(selected)
    if (
        cloud_sponsor.inference_provider() != "chatgpt"
        or state.get("mode") != "chatgpt"
        or not account
        or account.get("email", "").casefold() != email
        or not account.get("access_token")
        or account["expires_at"] <= time.time()
        or not chatgpt_auth.PLAN_SCOPES.issubset(account["scopes"])
    ):
        raise ProjectError("Designated Sponsored ChatGPT authorization changed.")
    return AuthContext(
        token=account["access_token"],
        mode="chatgpt",
        status="connected",
        identity=f"cloud_sponsor:{workspace.subject_hash}:{selected}",
        account_label=account.get("email") or account.get("name"),
    )


@asynccontextmanager
async def sponsored_plan_credential_fence(
    browser: BrowserAuthority,
) -> AsyncIterator[AuthContext]:
    """Hold the designated sponsor writer through the actual native claim.

    Refresh is performed before entering this fence. The deployment must
    serialize environment configuration changes with process lifecycle.
    Never read a Personal store or substitute an API key.
    """
    workspace = _verified_workspace(browser)
    if (
        not cloud_auth.config().local
        or cloud_sponsor.inference_provider() != "chatgpt"
        or not cloud_auth.sponsored_access_enabled()
    ):
        raise ProjectError("Native Sponsored ChatGPT authorization unavailable.")
    denial: ProjectError | None = None
    async with ai_store.sponsor_transaction() as state:
        try:
            yield _sponsored_plan_context_from_state(workspace, state)
        except ProjectError as exc:
            denial = exc
    if denial is not None:
        raise denial


@asynccontextmanager
async def competing_personal_store(
    browser: BrowserAuthority, source: VerifiedPersonalBoundSource
) -> AsyncIterator[Callable[[], bool]]:
    """Hold the real local writer lock across a lower-priority Auto claim."""
    from sigma import personal_browser

    workspace = _verified_workspace(browser)
    if not cloud_auth.config().local or personal_browser.enabled():
        # Hosted/worker Personal is intentionally not a registered candidate.
        yield lambda: False
        return
    path = ai_store.personal_directory_for_subject(browser.owner)
    denial: ProjectError | None = None
    async with ai_store.transaction_at(path) as state:
        # Only expected absence of a usable grant is ineligibility. Secure
        # storage failures must abort the claim rather than authorize fallback.
        def available() -> bool:
            try:
                context = _personal_context_from_state(workspace, state)
            except ProjectError:
                return False
            scope = context_scope(browser, "chatgpt", context)
            return source.verifies_scope(scope)

        try:
            yield available
        except ProjectError as exc:
            denial = exc
    if denial is not None:
        raise denial


@asynccontextmanager
async def competing_vertex_vault(
    browser: BrowserAuthority, required: bool
) -> AsyncIterator[gemini_connection.GeminiService | None]:
    if not required:
        yield None
        return
    principal = cloud_auth.resolve_session(browser.proof)
    if principal is None or principal.subject != browser.owner:
        raise ProjectError("Provider session authorization changed.")
    async with gemini_connection.service_for_verified_principal(
        principal, browser_binding=browser.proof
    ) as service:
        with service._locked():
            service._check_live()
            yield service


def _bounded_personal_text_format(value: object) -> bool:
    if not isinstance(value, dict) or set(value) != {"format"}:
        return False
    fmt = value["format"]
    if not isinstance(fmt, dict):
        return False
    if fmt == {"type": "text"}:
        return True
    return (
        set(fmt) == {"type", "name", "schema", "strict"}
        and fmt["type"] == "json_schema"
        and isinstance(fmt["name"], str)
        and bool(fmt["name"])
        and isinstance(fmt["schema"], dict)
        and fmt["strict"] is True
    )


class OpenAIAttemptAuthority:
    def __init__(
        self,
        browser: BrowserAuthority,
        policy: Callable[[WireAdmission, cloud_auth.Principal], AdmissionPolicy],
        *,
        project_fence: ProjectFence = nullcontext,
        preference_fence: ProjectFence = nullcontext,
        selection_fence: SelectionFence | None = None,
        require_competing_vertex_vault: bool = False,
        personal_bound_verifier: Callable[[InferenceBinding, int], bool] | None = None,
        sponsored_bound_verifier: Callable[[InferenceBinding, int], bool] | None = None,
        personal_competition: PersonalCompetitionFence | None = None,
    ) -> None:
        self.browser = browser
        self.policy = policy
        self.project_fence = project_fence
        self.preference_fence = preference_fence
        self.selection_fence = selection_fence
        self.require_competing_vertex_vault = require_competing_vertex_vault
        self.personal_bound_verifier = personal_bound_verifier
        self.sponsored_bound_verifier = sponsored_bound_verifier
        self.personal_competition = personal_competition

    async def resolve(self, binding: InferenceBinding) -> CredentialLease:
        workspace = _verified_workspace(self.browser)
        kind = _kind(binding)
        if binding.kind == "api_key":
            if self.selection_fence is None or self.project_fence is nullcontext:
                raise ProjectError("Direct API-key dispatch requires exact selection authority.")
            async with _direct_key_fence(self.browser) as (context, scope):
                if not _matches(binding, scope):
                    raise ProjectError("Provider credential binding changed.")
                return CredentialLease(
                    binding,
                    {"mode": "api_key", "status": "connected", "token": context["token"]},
                )
        if kind == "chatgpt_sponsored":
            mode = binding.effective_openai_mode()
            if mode != cloud_sponsor.inference_provider():
                raise ProjectError("Sponsored ChatGPT transport changed.")
            if mode == "chatgpt" and (
                self.sponsored_bound_verifier is None
                or self.selection_fence is None
                or self.project_fence is nullcontext
            ):
                raise ProjectError("Sponsored ChatGPT plan transport awaits verified bounds.")
            context = await sponsored_auth_context(workspace.subject_hash)
            if context["mode"] != mode or context["status"] != "connected":
                raise ProjectError("Sponsored ChatGPT transport changed.")
            if mode == "chatgpt":
                async with sponsored_plan_credential_fence(self.browser) as fresh:
                    if context_scope(self.browser, kind, context) != context_scope(
                        self.browser, kind, fresh
                    ):
                        raise ProjectError("Designated Sponsored ChatGPT authorization changed.")
                    context = fresh
        else:
            context = await cloud_personal.auth_context(workspace.subject_hash)
            if context.get("transport") == "personal_worker":
                raise ProjectError("Personal worker atomic admission is not available.")
            if (
                self.personal_bound_verifier is None
                or binding.effective_openai_mode() != "chatgpt"
                or context["mode"] != "chatgpt"
                or context["status"] != "connected"
            ):
                raise ProjectError("Direct ChatGPT plan transport awaits adapter parity.")
            # Resolve from the same exact local account store used by disconnect.
            # A registered caller must separately supply verified bound evidence.
            async with credential_fence(self.browser, kind) as fresh:
                if context_scope(self.browser, kind, context) != context_scope(
                    self.browser, kind, fresh
                ):
                    raise ProjectError("Personal ChatGPT authorization changed.")
                context = fresh
        if not _matches(binding, context_scope(self.browser, kind, context)):
            raise ProjectError("Provider credential binding changed.")
        return CredentialLease(
            binding,
            {"mode": context["mode"], "status": context["status"], "token": context["token"]},
        )

    async def before_dispatch(
        self, wire: WireAdmission, lease: CredentialLease, claim_id: str
    ) -> None:
        binding = wire.binding
        if lease.binding != binding:
            raise ProjectError("Provider credential binding changed.")
        kind = _kind(binding)
        if binding.reasoning_mode == "pro":
            # Pro requires the current project and exact selection to be
            # revalidated under their fences at the physical claim boundary.
            if (
                kind != "chatgpt_sponsored"
                or binding.openai_mode != "api_key"
                or self.selection_fence is None
                or self.project_fence is nullcontext
            ):
                raise ProjectError("Pro reasoning requires verified API-key selection.")
            try:
                payload = json.loads(wire.body)
            except (ValueError, UnicodeError):
                raise ProjectError("Invalid Pro reasoning request.") from None
            if (
                not isinstance(payload, dict)
                or payload.get("model") != binding.model
                or payload.get("reasoning") != openai_reasoning_payload(binding)
            ):
                raise ProjectError("Pro reasoning request does not match its binding.")
        native_plan = binding.effective_openai_mode() == "chatgpt"
        plan_label = "Personal" if kind == "chatgpt" else "Sponsored"
        verifier = (
            self.personal_bound_verifier if kind == "chatgpt" else self.sponsored_bound_verifier
        )
        if native_plan:
            if verifier is None or (
                kind == "chatgpt_sponsored"
                and (
                    self.selection_fence is None
                    or self.project_fence is nullcontext
                    or cloud_sponsor.inference_provider() != "chatgpt"
                )
            ):
                raise ProjectError("Selected plan transport awaits adapter parity.")
            # Do not trust a caller's declared output limit without inspecting
            # the exact frozen native request body before acquiring any lock.
            try:
                payload = json.loads(wire.body)
            except (ValueError, UnicodeError):
                raise ProjectError(f"Invalid bounded {plan_label} request.") from None
            if (
                not isinstance(payload, dict)
                or payload.get("model") != binding.model
                or payload.get("store") is not False
                or payload.get("stream") is not True
                or type(payload.get("max_output_tokens")) is not int
                or payload["max_output_tokens"] != wire.output_limit
                or payload.get("reasoning") != {"effort": binding.effort}
                or set(payload)
                - {
                    "model",
                    "store",
                    "stream",
                    "reasoning",
                    "max_output_tokens",
                    "input",
                    "instructions",
                    "text",
                }
                or not isinstance(payload.get("input"), list)
                or not payload["input"]
                or any(
                    not isinstance(item, dict)
                    or set(item) != {"role", "content"}
                    or item["role"] not in ("user", "assistant")
                    or not isinstance(item["content"], str)
                    for item in payload["input"]
                )
                or ("instructions" in payload and not isinstance(payload["instructions"], str))
                or ("text" in payload and not _bounded_personal_text_format(payload["text"]))
            ):
                raise ProjectError(f"Invalid bounded {plan_label} request.")
        elif binding.kind == "api_key":
            if self.selection_fence is None or self.project_fence is nullcontext:
                raise ProjectError("Direct API-key dispatch requires exact selection authority.")
        elif (
            kind != "chatgpt_sponsored"
            or binding.effective_openai_mode() != "api_key"
            or cloud_sponsor.inference_provider() != "api_key"
        ):
            raise ProjectError("Selected plan transport awaits adapter parity.")
        async with (
            (
                self.personal_competition()
                if self.personal_competition is not None
                else nullcontext(lambda: False)
            ) as competing_personal,
            competing_vertex_vault(self.browser, self.require_competing_vertex_vault) as service,
            _attempt_credential_fence(self.browser, binding) as (fresh, fresh_scope),
        ):
            with (
                self.project_fence(),
                role_fence(self.browser) as live,
                (
                    self.selection_fence(service, live)
                    if self.selection_fence is not None
                    else self.preference_fence()
                ),
            ):
                reject_personal_competition(live, competing_personal())
                token = lease.credential.get("token")
                if (
                    not isinstance(token, str)
                    or not hmac.compare_digest(token, fresh["token"])
                    or lease.credential.get("mode") != fresh["mode"]
                    or lease.credential.get("status") != "connected"
                    or not _matches(binding, fresh_scope)
                ):
                    raise ProjectError("Provider credential binding changed.")
                if native_plan and (verifier is None or not verifier(binding, wire.output_limit)):
                    raise ProjectError(f"No current verified {plan_label} output-bound evidence.")
                policy = self.policy(wire, live.principal)
                if binding.kind == "chatgpt" and (
                    policy.cost_scope != "metered" or policy.tariff is not None
                ):
                    raise ProjectError("Subscription dollar liability is unknown.")
                if binding.kind == "api_key":
                    from sigma.provider_pricing import reviewed_openai_bounds

                    reviewed = reviewed_openai_bounds(wire)
                    if (
                        reviewed.tariff is None
                        or policy.tariff != reviewed.tariff
                        or policy.input_bound != reviewed.input_tokens
                        or policy.output_bound != reviewed.output_tokens
                        or not policy.complete_billable_bounds
                    ):
                        raise ProjectError("Direct API-key reviewed metered bounds changed.")
                if native_plan and kind == "chatgpt_sponsored" and policy.tariff is None:
                    raise ProjectError("Sponsored internal allowance tariff is unavailable.")
                if policy.session_generation != self.browser.generation:
                    raise ProjectError("Provider session generation changed.")
                reserve_intent(wire, claim_id, policy, quota=locked_quota(live, binding))

    async def finish(
        self, binding: InferenceBinding, receipt: AttemptReceipt, claim_id: str
    ) -> None:
        finish_intent(binding, receipt, claim_id)
