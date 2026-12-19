"""Detached read-only owner-scoped provider inventory source.

No inferred catalog permission from a static model name or Gemini IAM.
No credentials, account subjects, native state or tokens in public rows.
This source does not yet serve a mutation fence or authorize dispatch.
"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace

from sigma import (
    cloud_auth,
    cloud_personal,
    cloud_sponsor,
    cloud_workspaces,
    gemini_connection,
    model_catalog,
    openai_connection,
)
from sigma.inference_adapter import InferenceBinding
from sigma.inference_vertex import VertexCapability
from sigma.openai_connection import AuthContext, models, sponsored_auth_context
from sigma.provider_api_key import ApiKeyCredential
from sigma.provider_api_key import credential_fence as api_key_fence
from sigma.provider_catalog_cache import CatalogCache, CatalogRows
from sigma.provider_lifecycle import BrowserAuthority, FencedRole, role_fence
from sigma.provider_personal_evidence import VerifiedPersonalBoundSource
from sigma.provider_router import (
    ProviderSnapshot,
    SelectedTransportMode,
    SnapshotFence,
    VerifiedSession,
)
from sigma.provider_routing import (
    CatalogScope,
    ConnectionOption,
    Health,
    Kind,
    ModelEvidence,
    ReviewedCapability,
    resolve_selection,
)
from sigma.provider_vertex_models import VERTEX_MODELS

# Exact initial offline adapter fixture and public model documentation. This
# catalog revision is compatibility evidence, not account access or approval
# to dispatch. Other models/efforts/locations require independent review.
_VERTEX_REVISION = "vertex-global-reviewed-text-2026-12-12"
_VERTEX_MODEL = "gemini-3.5-flash"
_VERTEX_CAPABILITY = ReviewedCapability(
    _VERTEX_MODEL, "Gemini 3.5 Flash", (("high", "High"),), True, True
)
_VERTEX_RESOURCE = "publishers/google/models/" + _VERTEX_MODEL
_VERTEX_LIST = gemini_connection.VERTEX_PUBLISHER_MODELS


def reviewed_vertex_capability(binding: InferenceBinding) -> VertexCapability:
    """Adapter compatibility only; never evidence of a verified selection."""
    model = VERTEX_MODELS.get(binding.model)
    if (
        model is None
        or binding.family != "vertex"
        or binding.kind != "gemini"
        or binding.funding != "google_project"
        or binding.location != "global"
        or binding.effort not in model.efforts
    ):
        raise ValueError("Unreviewed Vertex capability.")
    return VertexCapability(
        binding.connection_id,
        binding.model,
        "global",
        binding.effort,
        binding.effort.upper(),
        (binding.model,),
        True,
        supports_text=True,
    )


def opaque_connection_id(owner: str, kind: Kind, identity: str) -> str:
    """Stable account-scoped public selection ID, never a credential."""
    return hashlib.sha256(
        ("sigma-provider-connection-v1\0" + owner + "\0" + kind + "\0" + identity).encode()
    ).hexdigest()


@dataclass(frozen=True)
class DiscoveredConnection:
    option: ConnectionOption
    scope: CatalogScope | None
    verification_pending: bool = False


def openai_scope(owner: str, option: ConnectionOption, context: AuthContext) -> CatalogScope | None:
    if context["status"] != "connected":
        return None
    # Credential fingerprint is internal, not an authorization generation
    # proof: rotation invalidates all cached evidence. Never persist a token.
    if context.get("transport") == "personal_worker":
        generation = context.get("worker_binding")
    else:
        token = context.get("token")
        generation = (
            hashlib.sha256(("sigma-catalog-generation-v1:" + token).encode()).hexdigest()
            if isinstance(token, str) and token
            else None
        )
    if not isinstance(generation, str) or not generation:
        return None
    return CatalogScope(
        owner,
        option.connection_id,
        "openai",
        context["identity"],
        None,
        None,
        generation,
        "openai-reviewed-2026-10-23",
    )


def api_key_scope(owner: str, credential: ApiKeyCredential) -> CatalogScope:
    """The exact owner credential generation, including same-key rotation."""
    context = credential.context
    return CatalogScope(
        owner,
        opaque_connection_id(owner, "chatgpt", context["identity"]),
        "openai",
        context["identity"],
        None,
        None,
        credential.generation,
        "openai-reviewed-2026-10-23",
    )


async def _api_key_row(authority: BrowserAuthority, *, forced: bool) -> DiscoveredConnection:
    workspace = cloud_workspaces.current()
    if workspace is None or workspace.verified_subject != authority.owner:
        raise ValueError("Verified provider workspace required.")
    identifier = opaque_connection_id(
        authority.owner, "chatgpt", f"cloud_personal_api_key:{workspace.subject_hash}"
    )
    async with api_key_fence(authority) as credential:
        scope = api_key_scope(authority.owner, credential) if credential is not None else None
        return DiscoveredConnection(
            ConnectionOption(
                authority.owner,
                identifier,
                "chatgpt",
                "available" if scope is not None else "unavailable",
                not forced,
                connection_method="api_key",
            ),
            scope,
        )


def gemini_snapshot(
    authority: BrowserAuthority, service: gemini_connection.GeminiService, *, forced: bool
) -> tuple[DiscoveredConnection, ...]:
    """Private metadata only under the real vault lock; no credential refresh."""
    with service._locked():
        service._check_live()
        rows = _gemini_rows_locked(authority, service, forced=forced)
        service._check_live()
    return rows


def _gemini_rows_locked(
    authority: BrowserAuthority, service: gemini_connection.GeminiService, *, forced: bool
) -> tuple[DiscoveredConnection, ...]:
    rows: list[DiscoveredConnection] = []
    state = service._read()
    if len(state["connections"]) > 64:
        raise ValueError("Provider inventory capacity exceeded.")
    for connection_id, connection in sorted(state["connections"].items()):
        account = state["accounts"][connection["subject"]]
        valid = not account.get("invalid") and not account.get("verification_pending")
        option = ConnectionOption(
            authority.owner,
            connection_id,
            "gemini",
            "available" if valid else "unavailable",
            not forced,
            account["email"],
            connection["project_id"],
        )
        scope = CatalogScope(
            authority.owner,
            connection_id,
            "vertex",
            connection["subject"],
            connection["project_id"],
            connection["location"],
            account["generation"],
            _VERTEX_REVISION,
        )
        rows.append(DiscoveredConnection(option, scope, bool(account.get("verification_pending"))))
    return tuple(rows)


async def discover_inventory(
    authority: BrowserAuthority,
    *,
    on_incomplete: Callable[[], None] | None = None,
    direct_key_enabled: bool = False,
) -> tuple[tuple[DiscoveredConnection, ...], bool, bool, Kind | None]:
    """Collect actual independent owner-bound connection status.

    No ambient selected-mode fallback. The role snapshot is rechecked after
    external metadata calls; this is read-only discovery, not a write fence.
    A subsequent mutation/dispatch must revalidate under lifecycle locks.
    """
    principal = cloud_auth.resolve_session(authority.proof)
    if (
        principal is None
        or principal.subject != authority.owner
        or cloud_auth.verified_provider_session_generation(authority.proof) != authority.generation
    ):
        raise ValueError("Provider session changed.")
    workspace = cloud_workspaces.current()
    if workspace is None or workspace.guest or workspace.verified_subject != authority.owner:
        raise ValueError("Verified provider workspace required.")
    with role_fence(authority) as live:
        cfg = cloud_auth.config()
        eligible = bool(
            cloud_auth._sponsorship_eligibility_in_db(
                live.database, cfg, principal.subject, principal.email, live.principal.role
            )
        )
        forced = eligible and (
            (not cfg.local and cloud_auth.force_sponsored_mode_enabled())
            or (cfg.local and cloud_auth._local_sponsored_test_mode(cfg))
        )
        saved = live.database.execute(
            "SELECT model_access,model_access_explicit FROM user_state WHERE subject=?",
            (authority.owner,),
        ).fetchone()
        legacy: Kind | None = None
        if saved and saved["model_access_explicit"]:
            if saved["model_access"] == "personal":
                legacy = "chatgpt"
            elif saved["model_access"] == "sponsored":
                legacy = "chatgpt_sponsored"
            else:
                raise ValueError("Invalid legacy provider selection.")
    options: list[DiscoveredConnection] = []
    personal = await cloud_personal.auth_context(workspace.subject_hash)
    if (
        on_incomplete is not None
        and personal["status"] not in ("connected", "disconnected", "unconfigured")
        and personal["identity"] not in ("local_access_revoked", "cloud_invalid")
    ):
        on_incomplete()
    if personal["mode"] == "chatgpt":
        option = ConnectionOption(
            authority.owner,
            opaque_connection_id(authority.owner, "chatgpt", personal["identity"]),
            "chatgpt",
            "available" if personal["status"] == "connected" else "unavailable",
            not forced,
            personal.get("account_label"),
        )
        options.append(
            DiscoveredConnection(option, openai_scope(authority.owner, option, personal))
        )
    if cfg.local and direct_key_enabled:
        try:
            options.append(await _api_key_row(authority, forced=forced))
        except ValueError:
            if on_incomplete is not None:
                on_incomplete()
    if eligible:
        sponsor = await sponsored_auth_context(workspace.subject_hash)
        if (
            on_incomplete is not None
            and sponsor["status"] not in ("connected", "disconnected", "unconfigured")
            and sponsor["identity"] not in ("cloud_sponsor_disabled", "cloud_invalid")
        ):
            on_incomplete()
        option = ConnectionOption(
            authority.owner,
            opaque_connection_id(authority.owner, "chatgpt_sponsored", sponsor["identity"]),
            "chatgpt_sponsored",
            "available" if sponsor["status"] == "connected" else "unavailable",
            True,
            sponsor.get("account_label"),
        )
        options.append(DiscoveredConnection(option, openai_scope(authority.owner, option, sponsor)))
    try:
        async with gemini_connection.service_for_verified_principal(
            principal, browser_binding=authority.proof
        ) as service:
            options.extend(gemini_snapshot(authority, service, forced=forced))
    except gemini_connection.GeminiConnectionError as exc:
        if exc.code not in ("not_configured", "storage_unavailable", "temporary", "busy"):
            raise
        # Missing rows during transient discovery are not proof of a disconnect.
        if on_incomplete is not None and exc.code != "not_configured":
            on_incomplete()
    if cloud_auth.verified_provider_session_generation(authority.proof) != authority.generation:
        raise ValueError("Provider session changed.")
    return tuple(options), eligible, forced, legacy


def _vertex_evidence(scope: CatalogScope, advertised: bool, health: Health) -> CatalogRows:
    return (
        (
            _VERTEX_CAPABILITY,
            ModelEvidence(scope, _VERTEX_MODEL, advertised, False, health),
        ),
    )


def _require_vertex_access(scope: CatalogScope, access: gemini_connection.GeminiAccess) -> None:
    if (
        scope.family != "vertex"
        or scope.capability_revision != _VERTEX_REVISION
        or scope.location != "global"
        or (
            access.connection_id,
            access.account_subject,
            access.project_id,
            access.location,
            access.credential_generation,
        )
        != (
            scope.connection_id,
            scope.inference_principal,
            scope.billing_project,
            scope.location,
            scope.authorization_generation,
        )
    ):
        raise ValueError("Vertex catalog generation changed.")


async def _vertex_catalog_rows(
    scope: CatalogScope,
    service: gemini_connection.GeminiService,
    access: gemini_connection.GeminiAccess,
) -> CatalogRows:
    """Bounded publisher metadata, never a paid inference/access probe.

    The publisher endpoint is not a project model entitlement endpoint.
    Even a successful listing remains advertised-only, scoped to this
    verified account/connection/project/location/generation cache key.
    """
    _require_vertex_access(scope, access)
    advertised: set[str] = set()
    pages: set[str] = set()
    params = {"pageSize": "100"}
    try:
        for _ in range(8):
            page = await service._json(
                "GET",
                _VERTEX_LIST,
                token=access.access_token,
                params=params,
                catalog_project=access.project_id,
            )
            if page is None:
                raise ValueError("Invalid Vertex catalog response.")
            models = page.get("publisherModels", [])
            if not isinstance(models, list) or len(models) > 100:
                raise ValueError("Invalid Vertex catalog response.")
            for model in models:
                if not isinstance(model, dict) or not isinstance(model.get("name"), str):
                    raise TypeError("Invalid Vertex catalog response.")
                name = model["name"].removeprefix("publishers/google/models/")
                if model["name"] == "publishers/google/models/" + name and name in VERTEX_MODELS:
                    advertised.add(name)
            cursor = page.get("nextPageToken", "")
            if not isinstance(cursor, str) or len(cursor) > 4096 or cursor in pages:
                raise ValueError("Invalid Vertex catalog pagination.")
            if not cursor:
                rows = _vertex_evidence(
                    scope,
                    _VERTEX_MODEL in advertised,
                    "available" if _VERTEX_MODEL in advertised else "unavailable",
                )
                return rows + tuple(
                    (
                        ReviewedCapability(
                            model.model,
                            model.label,
                            tuple((effort, effort.capitalize()) for effort in model.efforts),
                            True,
                            True,
                        ),
                        ModelEvidence(scope, model.model, True, False, "available"),
                    )
                    for name, model in VERTEX_MODELS.items()
                    if name in advertised and name != _VERTEX_MODEL
                )
            pages.add(cursor)
            params["pageToken"] = cursor
        raise ValueError("Vertex catalog pagination limit exceeded.")
    except TypeError:
        raise ValueError("Invalid Vertex catalog response.") from None
    except gemini_connection.GeminiConnectionError as exc:
        if exc.code == "temporary":
            return _vertex_evidence(scope, False, "temporarily_throttled")
        if exc.code == "access_denied":
            return _vertex_evidence(scope, False, "unavailable")
        raise


async def _discover_vertex_catalog(
    authority: BrowserAuthority,
    selected: DiscoveredConnection,
    cache: CatalogCache,
    _workspace: cloud_workspaces.Workspace,
) -> CatalogRows:
    scope = selected.scope
    if scope is None or scope.location != "global" or selected.option.kind != "gemini":
        return ()
    principal = cloud_auth.resolve_session(authority.proof)
    if principal is None or principal.subject != authority.owner:
        raise ValueError("Provider session changed.")

    def require_current(service: gemini_connection.GeminiService) -> None:
        current = next(
            (
                row
                for row in gemini_snapshot(authority, service, forced=False)
                if row.option.connection_id == scope.connection_id
            ),
            None,
        )
        if current is None or current.scope != scope or current.option.health != "available":
            cache.invalidate(scope)
            raise ValueError("Vertex catalog generation changed.")

    if selected.option.health != "available" or not selected.option.authorized:
        return _vertex_evidence(scope, False, "unavailable")

    # Cache hits must revalidate the confirmed connection; the loader uses
    # its own service lifetime so a cancelled waiter cannot close its client.
    async def validate() -> None:
        async with gemini_connection.service_for_verified_principal(
            principal, browser_binding=authority.proof
        ) as service:
            require_current(service)

    async def load() -> CatalogRows:
        async with gemini_connection.service_for_verified_principal(
            principal, browser_binding=authority.proof
        ) as service:
            require_current(service)
            access = await service.access(scope.connection_id)
            result = await _vertex_catalog_rows(scope, service, access)
            require_current(service)
            return result

    await validate()
    result = await cache.get(scope, load)
    await validate()
    if cloud_auth.verified_provider_session_generation(authority.proof) != authority.generation:
        cache.invalidate(scope)
        raise ValueError("Provider session changed.")
    return result


async def discover_catalog(
    authority: BrowserAuthority,
    selected: DiscoveredConnection,
    cache: CatalogCache,
) -> CatalogRows:
    """Read-only account model discovery; exact current scope, no inference."""
    scope = selected.scope
    if scope is None or scope.owner != authority.owner or selected.option.owner != authority.owner:
        raise ValueError("Provider catalog scope unavailable.")
    if cloud_auth.verified_provider_session_generation(authority.proof) != authority.generation:
        raise ValueError("Provider session changed.")
    workspace = cloud_workspaces.current()
    if workspace is None or workspace.guest or workspace.verified_subject != authority.owner:
        raise ValueError("Provider workspace unavailable.")
    driver = _CATALOG_DRIVERS.get(scope.family)
    if driver is None:
        raise ValueError("Provider catalog scope unavailable.")
    return await driver(authority, selected, cache, workspace)


async def _discover_openai_catalog(
    authority: BrowserAuthority,
    selected: DiscoveredConnection,
    cache: CatalogCache,
    workspace: cloud_workspaces.Workspace,
) -> CatalogRows:
    scope = selected.scope
    if scope is None:
        raise ValueError("Provider catalog scope unavailable.")
    direct_key = selected.option.connection_method == "api_key"

    async def context_for_selected() -> AuthContext:
        if direct_key:
            async with api_key_fence(authority) as credential:
                if credential is None or api_key_scope(authority.owner, credential) != scope:
                    raise ValueError("Provider catalog generation changed.")
                return credential.context
        if selected.option.kind == "chatgpt":
            return await cloud_personal.auth_context(workspace.subject_hash)
        if selected.option.kind == "chatgpt_sponsored":
            return await sponsored_auth_context(workspace.subject_hash)
        raise ValueError("Invalid OpenAI catalog selection.")

    def require_scope(context: AuthContext) -> None:
        if direct_key:
            # context_for_selected already checked the exact generation under lock.
            return
        if openai_scope(authority.owner, selected.option, context) != scope:
            raise ValueError("Provider catalog generation changed.")

    # Even cache hits must be checked against the current credential identity.
    require_scope(await context_for_selected())

    async def load() -> CatalogRows:
        context = await context_for_selected()
        require_scope(context)
        if direct_key:
            # CatalogCache already coalesces and bounds this read using the
            # exact owner/connection/credential nonce. The legacy OpenAI
            # cache keys by bearer token, not owner or credential generation;
            # even refresh=True can reuse its cooldown after same-key rotation.
            response = await openai_connection._check(context["token"], "api_key")
            status = response.result["status"]
            rows = [
                (
                    identifier,
                    status == "connected" and identifier in response.known,
                    status,
                )
                for identifier in model_catalog.CATALOG
            ]
        else:
            response_models = await models(context=context)
            rows = [
                (row["id"], row["availability"] == "available", "connected")
                for row in response_models["models"]
            ]
        result: list[tuple[ReviewedCapability, ModelEvidence]] = []
        for model, available, status in rows:
            reviewed = model_catalog.CATALOG.get(model)
            if reviewed is None:
                continue
            health: Health = (
                "temporarily_throttled"
                if status == "limited"
                else "available"
                if available
                else "unavailable"
            )
            capability = ReviewedCapability(
                model,
                str(reviewed["label"]),
                tuple((effort, effort.title()) for effort in model_catalog.reviewed_efforts(model)),
                True,
                True,
                str(reviewed["relative_cost"]),
            )
            result.append(
                (
                    capability,
                    ModelEvidence(
                        scope,
                        model,
                        available,
                        available and not direct_key,
                        health,
                        admission_eligible=direct_key and available,
                    ),
                )
            )
        require_scope(await context_for_selected())
        return tuple(result)

    result = await cache.get(scope, load)
    require_scope(await context_for_selected())
    if cloud_auth.verified_provider_session_generation(authority.proof) != authority.generation:
        cache.invalidate(scope)
        raise ValueError("Provider session changed.")
    return result


# Exact family dispatch after common owner/session/workspace validation.
# Adding a catalog implementation cannot silently fall through to OpenAI.
_CATALOG_DRIVERS: dict[
    str,
    Callable[
        [BrowserAuthority, DiscoveredConnection, CatalogCache, cloud_workspaces.Workspace],
        Awaitable[CatalogRows],
    ],
] = {
    "vertex": _discover_vertex_catalog,
    "openai": _discover_openai_catalog,
}


def _live_policy(live: FencedRole) -> tuple[bool, bool]:
    cfg = cloud_auth.config()
    principal = live.principal
    eligible = bool(
        cloud_auth._sponsorship_eligibility_in_db(
            live.database, cfg, principal.subject, principal.email, principal.role
        )
    )
    forced = eligible and (
        (not cfg.local and cloud_auth.force_sponsored_mode_enabled())
        or (cfg.local and cloud_auth._local_sponsored_test_mode(cfg))
    )
    return eligible, forced


def supported_dispatch_kinds() -> frozenset[Kind]:
    """Current reviewed runtime routes; not merely advertised connections."""
    if cloud_sponsor.inference_provider() == "api_key":
        return frozenset({"chatgpt_sponsored"})
    return frozenset()


VertexScopeVerifier = Callable[[CatalogScope, str | None], bool]


def auto_dispatch_authorized(
    browser: BrowserAuthority,
    service: gemini_connection.GeminiService,
    live: FencedRole,
    binding: InferenceBinding,
    last_selected: tuple[tuple[str, str], ...],
    verifier: VertexScopeVerifier,
) -> bool:
    """Recompute priority from the locked competing vault and auth role.

    The chosen credential has its own exact claim fence. Personal is still
    unavailable; sponsored is lower priority than any verified Vertex row.
    Do not refresh credentials, acquire another lock, or query a catalog here.
    """
    eligible, forced = _live_policy(live)
    options = [
        row.option
        for row in _gemini_rows_locked(browser, service, forced=forced)
        if row.scope is not None and verifier(row.scope, None)
    ]
    if binding.kind == "chatgpt_sponsored":
        options.append(
            ConnectionOption(
                browser.owner, binding.connection_id, "chatgpt_sponsored", "available", True
            )
        )
    preferences: dict[Kind, str] = {}
    for kind, identifier in last_selected:
        if kind == "chatgpt":
            preferences["chatgpt"] = identifier
        elif kind == "gemini":
            preferences["gemini"] = identifier
        elif kind == "chatgpt_sponsored":
            preferences["chatgpt_sponsored"] = identifier
        else:
            return False
    selection = resolve_selection(
        owner=browser.owner,
        options=tuple(options),
        requested=None,
        last_selected=preferences,
        sponsor_eligible=eligible,
        force_sponsored=forced,
    )
    return selection.effective == binding.connection_id


def make_snapshot_fence(
    browser: BrowserAuthority,
    cache: CatalogCache,
    *,
    vertex_scope_verifier: VertexScopeVerifier | None = None,
    bounded_vertex_admission: bool = False,
    personal_source: VerifiedPersonalBoundSource | None = None,
    legacy_native_selection: bool = False,
) -> SnapshotFence:
    """Request/task-scoped resolver, not a mounted production route.

    Discover before locks, then revalidate exact selected scope and role
    through the settings write. Only a supported lifecycle fence can supply
    a selectable mutation. Other provider transports remain unavailable
    to this inactive adapter, never silently substitute a new credential.
    """

    def local_native_supported(scope: CatalogScope | None, kind: Kind) -> bool:
        from sigma import personal_browser

        if (
            not legacy_native_selection
            or not cloud_auth.config().local
            or personal_browser.enabled()
            or scope is None
            or scope.family != "openai"
        ):
            return False
        if kind == "chatgpt":
            return scope.inference_principal.startswith("cloud_personal_chatgpt:")
        return (
            kind == "chatgpt_sponsored"
            and cloud_sponsor.inference_provider() == "chatgpt"
            and scope.inference_principal.startswith("cloud_sponsor:")
        )

    def personal_supported(scope: CatalogScope | None) -> bool:
        from sigma import personal_browser

        return (
            personal_source is not None
            and cloud_auth.config().local
            and not personal_browser.enabled()
            and scope is not None
            and personal_source.verifies_scope(scope)
        )

    @asynccontextmanager
    async def fence(session: VerifiedSession, connection_id: str | None):
        if (session.owner, session.generation) != (browser.owner, browser.generation):
            raise ValueError("Provider session changed.")
        complete = True

        def mark_incomplete() -> None:
            nonlocal complete
            complete = False

        discovered, eligible, forced, legacy = await discover_inventory(
            browser, on_incomplete=mark_incomplete, direct_key_enabled=bounded_vertex_admission
        )
        selected = next(
            (row for row in discovered if row.option.connection_id == connection_id), None
        )
        catalog = ()
        if selected is not None and selected.scope is not None:
            catalog = await discover_catalog(browser, selected, cache)

        def snapshot(
            live: FencedRole,
            current: DiscoveredConnection | None,
            transport_mode: SelectedTransportMode | None = None,
        ) -> ProviderSnapshot:
            if _live_policy(live) != (eligible, forced):
                raise ValueError("Provider eligibility changed.")
            if selected is not None and (current is None or current.scope != selected.scope):
                raise ValueError("Provider connection scope changed.")
            options = []
            for discovered_row in discovered:
                row = (
                    current
                    if current is not None
                    and current.option.connection_id == discovered_row.option.connection_id
                    else discovered_row
                )
                # The existing legacy routes remain unchanged. The inactive
                # generic API must not offer an unsupported dispatch route.
                supported = row.option.kind in supported_dispatch_kinds() or (
                    row.option.kind == "gemini"
                    and row.scope is not None
                    and (
                        bounded_vertex_admission
                        or (
                            vertex_scope_verifier is not None
                            and vertex_scope_verifier(row.scope, None)
                        )
                    )
                )
                supported = (
                    supported
                    or (row.option.kind == "chatgpt" and personal_supported(row.scope))
                    or local_native_supported(row.scope, row.option.kind)
                    or (bounded_vertex_admission and row.option.connection_method == "api_key")
                )
                if (
                    row.option.connection_method == "api_key"
                    and row is current
                    and not any(
                        evidence.admission_eligible and evidence.health == "available"
                        for _, evidence in catalog
                    )
                ):
                    supported = False
                options.append(
                    row.option if supported else replace(row.option, health="unavailable")
                )
            # Legacy signed proof is specifically 3.5 Flash/high. Dynamic
            # reviewed metadata cannot widen that authority.
            verified_catalog = catalog
            if (
                current is not None
                and current.option.kind == "gemini"
                and not bounded_vertex_admission
            ):
                verified_catalog = tuple(
                    (capability, evidence)
                    for capability, evidence in catalog
                    if capability.model_id == _VERTEX_MODEL
                )
            if (
                current is not None
                and current.option.kind == "gemini"
                and current.scope is not None
                and vertex_scope_verifier is not None
                and vertex_scope_verifier(current.scope, None)
            ):
                verified_catalog = tuple(
                    (capability, replace(evidence, access_verified=True))
                    if capability.model_id == _VERTEX_MODEL and evidence.scope == current.scope
                    else (capability, evidence)
                    for capability, evidence in verified_catalog
                )
            if (
                bounded_vertex_admission
                and current is not None
                and current.option.kind == "gemini"
                and current.scope is not None
                and current.option.authorized
                and current.option.health == "available"
            ):
                verified_catalog = tuple(
                    (
                        replace(
                            capability,
                            efforts=tuple(
                                (effort, effort.capitalize())
                                for effort in VERTEX_MODELS[capability.model_id].efforts
                            ),
                        ),
                        replace(evidence, admission_eligible=True),
                    )
                    if capability.model_id in VERTEX_MODELS
                    and evidence.scope == current.scope
                    and evidence.advertised
                    and evidence.health == "available"
                    else (capability, evidence)
                    for capability, evidence in catalog
                )
            if (
                current is not None
                and current.option.kind == "chatgpt"
                and current.option.connection_method != "api_key"
                and not local_native_supported(current.scope, current.option.kind)
            ):
                scope = current.scope
                verified_catalog = tuple(
                    (
                        replace(
                            capability,
                            efforts=tuple(
                                (effort, label)
                                for effort, label in capability.efforts
                                if personal_source is not None
                                and scope is not None
                                and personal_source.verifies_scope(
                                    scope, None, capability.model_id, effort
                                )
                            ),
                        ),
                        evidence,
                    )
                    for capability, evidence in catalog
                )
            catalog_scope = current.scope if current is not None else None

            def catalog_current() -> bool:
                return catalog_scope is not None and cache.is_current(catalog_scope, catalog)

            return ProviderSnapshot(
                session.owner,
                session.generation,
                tuple(options),
                eligible,
                forced,
                legacy,
                current.scope if current is not None else None,
                verified_catalog,
                transport_mode if current is not None and current.scope is not None else None,
                catalog_current=catalog_current if catalog_scope is not None else None,
                inventory_complete=complete
                and not any(row.verification_pending for row in discovered),
                connection_scopes=tuple(row.scope for row in discovered if row.scope is not None),
                api_key_configuration_available=bounded_vertex_admission
                and cloud_auth.config().local
                and not forced,
            )

        if selected is None:
            with role_fence(browser) as live:
                yield snapshot(live, None)
            return
        if selected.option.connection_method == "api_key":
            async with api_key_fence(browser) as credential:
                scope = api_key_scope(browser.owner, credential) if credential is not None else None
                with role_fence(browser) as live:
                    current = replace(selected, scope=scope)
                    yield snapshot(live, current, "api_key" if scope is not None else None)
            return
        if selected.option.kind == "gemini":
            principal = cloud_auth.resolve_session(browser.proof)
            if principal is None:
                raise ValueError("Provider session changed.")
            async with gemini_connection.service_for_verified_principal(
                principal, browser_binding=browser.proof
            ) as service:
                with service._locked():
                    service._check_live()
                    current = next(
                        (
                            row
                            for row in _gemini_rows_locked(browser, service, forced=forced)
                            if row.option.connection_id == connection_id
                        ),
                        None,
                    )
                    with role_fence(browser) as live:
                        yield snapshot(live, current, "gemini")
            return
        if (
            selected.option.kind == "chatgpt_sponsored"
            and cloud_sponsor.inference_provider() == "api_key"
        ):
            # Import lazily to avoid a circular module dependency. Operator
            # configuration must be immutable across process admission.
            from sigma.provider_openai_authority import context_scope, credential_fence

            async with credential_fence(browser, "chatgpt_sponsored") as fresh:
                scope = context_scope(browser, "chatgpt_sponsored", fresh)
                with role_fence(browser) as live:
                    yield snapshot(live, DiscoveredConnection(selected.option, scope), "api_key")
            return
        if selected.option.kind == "chatgpt_sponsored" and local_native_supported(
            selected.scope, selected.option.kind
        ):
            from sigma.provider_openai_authority import (
                context_scope,
                sponsored_plan_credential_fence,
            )

            async with sponsored_plan_credential_fence(browser) as fresh:
                scope = context_scope(browser, "chatgpt_sponsored", fresh)
                with role_fence(browser) as live:
                    yield snapshot(live, DiscoveredConnection(selected.option, scope), "chatgpt")
            return
        if selected.option.kind == "chatgpt" and (
            personal_supported(selected.scope)
            or local_native_supported(selected.scope, selected.option.kind)
        ):
            from sigma.provider_openai_authority import context_scope, credential_fence

            async with credential_fence(browser, "chatgpt") as fresh:
                scope = context_scope(browser, "chatgpt", fresh)
                with role_fence(browser) as live:
                    yield snapshot(live, DiscoveredConnection(selected.option, scope), "chatgpt")
            return
        # Unsupported plan/worker choices cannot be applied or dispatched.
        with role_fence(browser) as live:
            yield snapshot(live, selected)

    return fence
