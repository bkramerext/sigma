"""Detached read-only owner-scoped provider inventory source.

No inferred catalog permission from a static model name or Gemini IAM.
No credentials, account subjects, native state or tokens in public rows.
This source does not yet serve a mutation fence or authorize dispatch.
"""

from __future__ import annotations

import hashlib
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace

from sigma import (
    cloud_auth,
    cloud_personal,
    cloud_sponsor,
    cloud_workspaces,
    gemini_connection,
    model_catalog,
)
from sigma.openai_connection import AuthContext, models, sponsored_auth_context
from sigma.provider_catalog_cache import CatalogCache, CatalogRows
from sigma.provider_lifecycle import BrowserAuthority, FencedRole, role_fence
from sigma.provider_router import ProviderSnapshot, SnapshotFence, VerifiedSession
from sigma.provider_routing import (
    CatalogScope,
    ConnectionOption,
    Kind,
    ModelEvidence,
    ReviewedCapability,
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
            "vertex-reviewed-unconfigured",
        )
        rows.append(DiscoveredConnection(option, scope))
    return tuple(rows)


async def discover_inventory(
    authority: BrowserAuthority,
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
    if eligible:
        sponsor = await sponsored_auth_context(workspace.subject_hash)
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
        # Never substitute another provider after a dispatch. This is inventory
        # only; missing Gemini rows cannot satisfy a saved explicit selection.
    if cloud_auth.verified_provider_session_generation(authority.proof) != authority.generation:
        raise ValueError("Provider session changed.")
    return tuple(options), eligible, forced, legacy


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
    # No reviewed Vertex model/effort/pricing table has been approved. IAM
    # alone must not promote a model to available. Return no selectable rows.
    if scope.family == "vertex":
        return ()
    workspace = cloud_workspaces.current()
    if workspace is None or workspace.verified_subject != authority.owner:
        raise ValueError("Provider workspace unavailable.")

    async def context_for_selected() -> AuthContext:
        if selected.option.kind == "chatgpt":
            return await cloud_personal.auth_context(workspace.subject_hash)
        if selected.option.kind == "chatgpt_sponsored":
            return await sponsored_auth_context(workspace.subject_hash)
        raise ValueError("Invalid OpenAI catalog selection.")

    def require_scope(context: AuthContext) -> None:
        if openai_scope(authority.owner, selected.option, context) != scope:
            raise ValueError("Provider catalog generation changed.")

    # Even cache hits must be checked against the current credential identity.
    require_scope(await context_for_selected())

    async def load() -> CatalogRows:
        context = await context_for_selected()
        require_scope(context)
        response = await models(context=context)
        result: list[tuple[ReviewedCapability, ModelEvidence]] = []
        for row in response["models"]:
            model = row["id"]
            reviewed = model_catalog.CATALOG.get(model)
            if reviewed is None:
                continue
            available = row["availability"] == "available"
            throttled = response["connection"]["status"] == "limited"
            capability = ReviewedCapability(
                model,
                str(reviewed["label"]),
                tuple((effort, effort.title()) for effort in model_catalog.EFFORTS),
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
                        available,
                        "temporarily_throttled"
                        if throttled
                        else "available"
                        if available
                        else "unavailable",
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


def make_snapshot_fence(browser: BrowserAuthority, cache: CatalogCache) -> SnapshotFence:
    """Request/task-scoped resolver, not a mounted production route.

    Discover before locks, then revalidate exact selected scope and role
    through the settings write. Only a supported lifecycle fence can supply
    a selectable mutation. Other provider transports remain unavailable
    to this inactive adapter, never silently substitute a new credential.
    """

    @asynccontextmanager
    async def fence(session: VerifiedSession, connection_id: str | None):
        if (session.owner, session.generation) != (browser.owner, browser.generation):
            raise ValueError("Provider session changed.")
        discovered, eligible, forced, legacy = await discover_inventory(browser)
        selected = next(
            (row for row in discovered if row.option.connection_id == connection_id), None
        )
        catalog = ()
        if selected is not None and selected.scope is not None:
            catalog = await discover_catalog(browser, selected, cache)

        def snapshot(live: FencedRole, current: DiscoveredConnection | None) -> ProviderSnapshot:
            if _live_policy(live) != (eligible, forced):
                raise ValueError("Provider eligibility changed.")
            if selected is not None and (current is None or current.scope != selected.scope):
                raise ValueError("Provider connection scope changed.")
            options = []
            for row in discovered:
                # The existing legacy routes remain unchanged. The inactive
                # generic API must not offer an unsupported dispatch route.
                supported = row.option.kind in supported_dispatch_kinds()
                options.append(
                    row.option if supported else replace(row.option, health="unavailable")
                )
            return ProviderSnapshot(
                session.owner,
                session.generation,
                tuple(options),
                eligible,
                forced,
                legacy,
                current.scope if current is not None else None,
                catalog,
            )

        if selected is None:
            with role_fence(browser) as live:
                yield snapshot(live, None)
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
                        yield snapshot(live, current)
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
                    yield snapshot(live, DiscoveredConnection(selected.option, scope))
            return
        # Unsupported plan/worker choices cannot be applied or dispatched.
        with role_fence(browser) as live:
            yield snapshot(live, selected)

    return fence
