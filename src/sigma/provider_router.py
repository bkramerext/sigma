"""Inactive generic provider HTTP API, built on a trusted snapshot fence.

The router factory is deliberately not mounted. The production backend must
supply a server-owned snapshot resolver and lock-held revalidation contract.
Browser input cannot provide credential identity, owner, generation or price.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, contextmanager
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from sigma import cloud_auth
from sigma.provider_catalog_cache import CatalogRows
from sigma.provider_pmt import PMT, PMTSlot
from sigma.provider_routing import (
    CatalogScope,
    ConnectionOption,
    Kind,
    catalog_dto,
    inventory_dto,
)
from sigma.provider_settings import ProviderSettings, SavedPreference, SecondaryUnconfiguredError
from sigma.reasoning_modes import ReasoningMode

_PREFIX = "/api/ai/providers"


class SelectBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    operation_id: str = Field(min_length=36, max_length=36)
    expected_revision: str = Field(min_length=1, max_length=128)
    connection_id: str | None = Field(min_length=1, max_length=128)
    model_selection_enabled: bool = True
    slot: PMTSlot = "primary"


class PreferenceBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    operation_id: str = Field(min_length=36, max_length=36)
    expected_revision: str = Field(min_length=1, max_length=128)
    model_id: str = Field(min_length=1, max_length=512)
    thinking_id: str = Field(min_length=1, max_length=128)
    mode_id: ReasoningMode | None = None
    prefer_pro: bool | None = None
    slot: PMTSlot = "primary"
    expected_selection_revision: str | None = Field(default=None, min_length=1, max_length=128)


class SwapBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    operation_id: str = Field(min_length=36, max_length=36)
    expected_revision: str = Field(min_length=1, max_length=128)
    primary_connection_id: str = Field(min_length=1, max_length=128)
    secondary_connection_id: str = Field(min_length=1, max_length=128)
    primary_preference_revision: str = Field(min_length=1, max_length=128)
    secondary_preference_revision: str = Field(min_length=1, max_length=128)


@dataclass(frozen=True)
class VerifiedSession:
    owner: str
    generation: str


SelectedTransportMode = Literal["chatgpt", "api_key", "gemini", "gateway"]


@dataclass(frozen=True)
class ProviderSnapshot:
    """Only the server-side resolver may construct this snapshot.

    Scope is derived from the CURRENT credential and reviewed catalog, not
    a previous operation. On mutations its lifecycle fence must be held
    through settings commit; no awaiting provider I/O inside that commit.
    """

    owner: str
    session_generation: str
    options: tuple[ConnectionOption, ...]
    sponsor_eligible: bool
    force_sponsored: bool
    legacy_explicit_kind: Kind | None
    scope: CatalogScope | None = None
    models: CatalogRows = ()
    transport_mode: SelectedTransportMode | None = None
    catalog_current: Callable[[], bool] | None = field(default=None, compare=False, repr=False)
    inventory_complete: bool = True
    connection_scopes: tuple[CatalogScope, ...] = ()
    api_key_configuration_available: bool = False


SnapshotFence = Callable[
    [VerifiedSession, str | None], AbstractAsyncContextManager[ProviderSnapshot]
]


def _verified(request: Request) -> VerifiedSession:
    cfg = cloud_auth.config()
    if request.method != "GET" and request.headers.get("origin") != cfg.origin:
        raise HTTPException(403, "Request origin is not authorized.")
    raw = cloud_auth._raw_session(request, cfg)
    generation = cloud_auth.verified_provider_session_generation(raw)
    principal = cloud_auth.resolve_session(raw)
    current = cloud_auth.current_principal()
    if (
        not generation
        or principal is None
        or current is None
        or principal.subject != current.subject
    ):
        raise HTTPException(401, "Verified SIGMA session required.")
    return VerifiedSession(principal.subject, generation)


def _operation_id(value: str) -> str:
    try:
        parsed = UUID(value)
        if parsed.version != 4 or str(parsed) != value:
            raise ValueError
    except ValueError:
        raise HTTPException(422, "Invalid operation identity.") from None
    return value


def _check(
    session: VerifiedSession, snapshot: ProviderSnapshot, connection_id: str | None = None
) -> None:
    # Session proof was verified at ingress. The production snapshot fence
    # holds the auth transaction through mutation; resolving auth again here
    # can write the same DB through a separate connection and self-deadlock.
    if (
        snapshot.owner != session.owner
        or snapshot.session_generation != session.generation
        or any(option.owner != session.owner for option in snapshot.options)
    ):
        raise HTTPException(403, "Provider authorization changed.")
    if connection_id is not None and (
        snapshot.scope is None
        or snapshot.scope.owner != session.owner
        or snapshot.scope.connection_id != connection_id
        or not any(option.connection_id == connection_id for option in snapshot.options)
    ):
        raise HTTPException(404, "Provider connection is unavailable.")


def _authorized(snapshot: ProviderSnapshot) -> dict[str, Kind]:
    # The same eligibility rules apply to reads and explicit selection.
    # Validate the same owner-scoped inventory as the public projection.
    inventory_dto(
        owner=snapshot.owner,
        options=snapshot.options,
        requested=None,
        last_selected={},
        revision="validation",
        sponsor_eligible=snapshot.sponsor_eligible,
        force_sponsored=snapshot.force_sponsored,
    )
    return {
        option.connection_id: option.kind
        for option in snapshot.options
        if option.authorized
        and option.health == "available"
        and (option.kind != "chatgpt_sponsored" or snapshot.sponsor_eligible)
        and (not snapshot.force_sponsored or option.kind == "chatgpt_sponsored")
    }


def _mode_transport(snapshot: ProviderSnapshot) -> SelectedTransportMode | None:
    """Only a selected, currently authorized connection can advertise Mode."""
    if snapshot.scope is None:
        return None
    kind = _authorized(snapshot).get(snapshot.scope.connection_id)
    if kind == "chatgpt_sponsored" and snapshot.transport_mode in ("chatgpt", "api_key"):
        return snapshot.transport_mode
    if kind == "chatgpt" and snapshot.transport_mode == "chatgpt":
        return "chatgpt"
    if kind == "gateway" and snapshot.transport_mode == "gateway":
        return "gateway"
    # Direct key currently exposes Standard only, until separately reviewed Pro bounds.
    return None


def _inventory(
    store: ProviderSettings,
    session: VerifiedSession,
    snapshot: ProviderSnapshot,
    *,
    slot: PMTSlot = "primary",
):
    primary = store.initialize(session.owner, legacy_explicit_kind=snapshot.legacy_explicit_kind)
    saved = primary if slot == "primary" else store.selection(session.owner, slot=slot)
    requested = saved.requested
    if saved.unresolved_legacy is not None:
        # A legacy explicit choice without a proven current connection is
        # blocked, not reinterpreted as Auto. This ID is never dispatchable.
        requested = "unresolved-legacy:" + saved.unresolved_legacy
        if any(option.connection_id == requested for option in snapshot.options):
            raise HTTPException(503, "Legacy provider selection requires reconciliation.")
    last_selected: dict[Kind, str] = {}
    for kind, identifier in saved.last_selected:
        if kind == "chatgpt":
            last_selected["chatgpt"] = identifier
        elif kind == "gemini":
            last_selected["gemini"] = identifier
        elif kind == "chatgpt_sponsored":
            last_selected["chatgpt_sponsored"] = identifier
        elif kind == "gateway":
            last_selected["gateway"] = identifier
        else:
            raise HTTPException(503, "Saved provider selection is invalid.")
    result = inventory_dto(
        owner=session.owner,
        options=snapshot.options,
        requested=requested,
        last_selected=last_selected,
        revision=saved.revision,
        sponsor_eligible=snapshot.sponsor_eligible,
        force_sponsored=snapshot.force_sponsored,
    )
    result["model_selection_enabled"] = saved.model_selection_enabled
    if store.explicit_only:
        result["explicit_selection"] = True
    if not saved.model_selection_enabled:
        result.update(mode="browse", effective_connection_id=None, unavailable_reason="browse_only")
    elif slot == "secondary" and requested is None:
        # Absence is distinct from a configured connection that is unavailable.
        # Only the role resolver may resolve the absent slot to Primary.
        result.update(
            mode="explicit",
            effective_connection_id=None,
            unavailable_reason="secondary_unconfigured",
        )
    elif store.explicit_only and requested is None:
        result.update(
            mode="explicit", effective_connection_id=None, unavailable_reason="selection_required"
        )
    return result


async def initialize_verified_sponsored_default(
    store: ProviderSettings, fence: SnapshotFence, session: VerifiedSession
) -> None:
    """Materialize only a pristine, independently verified Sponsored default.

    This is a one-time server selection CAS, not fallback on failure. Never
    replace an explicit choice, browse-only/None, or unresolved legacy intent.
    A default connection still requires its own reviewed model preference.
    """
    if not store.explicit_only:
        raise ValueError("Managed default requires explicit selection storage.")

    def pristine(snapshot: ProviderSnapshot) -> bool:
        saved = store.initialize(session.owner, legacy_explicit_kind=snapshot.legacy_explicit_kind)
        return (
            saved.revision == "1"
            and saved.requested is None
            and saved.unresolved_legacy is None
            and not saved.last_selected
            and saved.model_selection_enabled
            and snapshot.legacy_explicit_kind is None
        )

    async with fence(session, None) as snapshot:
        _check(session, snapshot)
        if not pristine(snapshot):
            return
        sponsors = [
            identifier
            for identifier, kind in _authorized(snapshot).items()
            if kind == "chatgpt_sponsored"
        ]
    if len(sponsors) != 1:
        return
    connection_id = sponsors[0]
    async with fence(session, connection_id) as snapshot:
        _check(session, snapshot, connection_id)
        authorized = _authorized(snapshot)
        if (
            not pristine(snapshot)
            or authorized.get(connection_id) != "chatgpt_sponsored"
            or snapshot.scope is None
            or snapshot.scope.family != "openai"
            or snapshot.transport_mode not in ("chatgpt", "api_key")
        ):
            return
        # Store CAS is authoritative even if a concurrent explicit choice
        # arrived between the two verified snapshots. Never retry a stale CAS.
        store.mutate(
            session.owner,
            session.generation,
            str(uuid4()),
            action="select",
            expected_revision="1",
            connection_id=connection_id,
            verified_connections=authorized,
        )


@dataclass(frozen=True)
class SelectedProvider:
    connection_id: str
    kind: Kind
    family: str
    model: str
    effort: str
    scope: CatalogScope
    selection_revision: str = "0"
    preference_revision: str = "0"
    transport_mode: SelectedTransportMode | None = None
    slot: PMTSlot = "primary"
    require_secondary_absent: bool = False
    configured_model: str | None = None
    configured_effort: str | None = None
    task: str | None = None
    catalog_current: Callable[[], bool] | None = field(default=None, compare=False, repr=False)
    reasoning_mode: ReasoningMode = "standard"
    # Legacy callers fence the exact physical mode; preference-policy callers
    # fence the saved mode separately, while the physical mode remains immutable.
    stored_mode: ReasoningMode | None = None

    @property
    def pmt(self) -> PMT:
        return PMT(
            self.family,
            self.model,
            self.effort,
            self.kind == "chatgpt_sponsored",
            self.reasoning_mode,
        )

    @property
    def requested_slot(self) -> PMTSlot:
        return "secondary" if self.require_secondary_absent else self.slot

    @property
    def preference_pair(self) -> tuple[str, str]:
        return self.configured_model or self.model, self.configured_effort or self.effort

    @contextmanager
    def dispatch_fence(self, store: ProviderSettings, owner: str, **kwargs):
        """Fence the saved pair, not the derived physical attempt pair."""
        if self.slot != "primary" or self.require_secondary_absent:
            kwargs.update(slot=self.slot, require_secondary_absent=self.require_secondary_absent)
        # Preserve legacy callers' signature, while fencing the saved policy.
        if "mode_id" in kwargs and kwargs["mode_id"] != self.reasoning_mode:
            raise ValueError("Conflicting reasoning Mode fence.")
        if self.stored_mode is not None:
            kwargs["mode_id"] = self.stored_mode
        elif self.reasoning_mode != "standard":
            kwargs["mode_id"] = self.reasoning_mode
        with store.dispatch_fence(
            owner,
            self.connection_id,
            self.selection_revision,
            self.preference_revision,
            *self.preference_pair,
            **kwargs,
        ):
            if (self.task is not None or self.reasoning_mode == "pro") and (
                self.catalog_current is None or not self.catalog_current()
            ):
                raise ValueError("Reviewed selected model evidence changed.")
            yield


def _role_inventory(
    store: ProviderSettings,
    session: VerifiedSession,
    snapshot: ProviderSnapshot,
    slot: PMTSlot,
) -> tuple[dict, PMTSlot, bool]:
    primary = _inventory(store, session, snapshot)
    if slot == "primary":
        return primary, "primary", False
    secondary = store.selection(session.owner, slot="secondary")
    if secondary.revision != primary["revision"]:
        raise ValueError("Provider selection changed.")
    if secondary.requested is None and secondary.unresolved_legacy is None:
        return primary, "primary", True
    current = _inventory(store, session, snapshot, slot="secondary")
    if current["revision"] != secondary.revision:
        raise ValueError("Provider selection changed.")
    return current, "secondary", False


async def read_selection(
    store: ProviderSettings,
    fence: SnapshotFence,
    session: VerifiedSession,
    *,
    slot: PMTSlot = "primary",
    task: str | None = None,
    personal_pair_authorized: Callable[[CatalogScope, str, str], bool] | None = None,
) -> SelectedProvider:
    """Read current role selection; never reserve, dispatch, or consult history."""
    if slot not in ("primary", "secondary") or (task is not None and slot != "primary"):
        raise ValueError("Invalid provider role selection.")
    async with fence(session, None) as snapshot:
        if snapshot.owner != session.owner or snapshot.session_generation != session.generation:
            raise ValueError("Provider session changed.")
        inventory, effective_slot, fallback = _role_inventory(store, session, snapshot, slot)
        connection_id = inventory["effective_connection_id"]
        if connection_id is None:
            raise ValueError("Select an authorized provider connection.")
        if not isinstance(connection_id, str):
            raise TypeError("Invalid effective provider connection.")
    async with fence(session, connection_id) as snapshot:
        if (
            snapshot.owner != session.owner
            or snapshot.session_generation != session.generation
            or snapshot.scope is None
            or snapshot.scope.owner != session.owner
            or snapshot.scope.connection_id != connection_id
        ):
            raise ValueError("Provider selection changed.")
        current, current_slot, current_fallback = _role_inventory(store, session, snapshot, slot)
        if (
            current["effective_connection_id"] != connection_id
            or current["revision"] != inventory["revision"]
            or (current_slot, current_fallback) != (effective_slot, fallback)
        ):
            raise ValueError("Provider selection changed.")
        kind = _authorized(snapshot).get(connection_id)
        if kind is None:
            raise ValueError("Provider connection is unavailable.")
        preference = (
            store.preference(session.owner, connection_id)
            if effective_slot == "primary"
            else store.preference(session.owner, connection_id, slot=effective_slot)
        )
        if preference.model_id is None or preference.thinking_id is None:
            raise ValueError("Select a reviewed model and Thinking level.")
        catalog = catalog_dto(
            scope=snapshot.scope,
            revision=preference.revision,
            models=snapshot.models,
            selected_model_id=preference.model_id,
            selected_thinking_id=preference.thinking_id,
            require_streaming=False,
            selected_mode_id=preference.mode_id,
            transport_mode=_mode_transport(snapshot),
            prefer_pro=preference.prefer_pro,
        )
        effective_mode: ReasoningMode = (
            catalog.get("selected_mode_id", preference.mode_id)
            if preference.prefer_pro is not None
            else preference.mode_id
        )
        for row in catalog["models"]:
            if (
                row["id"] == preference.model_id
                and row["availability"] == "available"
                and any(item["id"] == preference.thinking_id for item in row["efforts"])
                and (
                    effective_mode == "standard"
                    or any(item["id"] == effective_mode for item in row.get("modes", ()))
                )
            ):
                selected = SelectedProvider(
                    connection_id,
                    kind,
                    snapshot.scope.family,
                    preference.model_id,
                    preference.thinking_id,
                    snapshot.scope,
                    current["revision"],
                    preference.revision,
                    snapshot.transport_mode,
                    slot=effective_slot,
                    require_secondary_absent=fallback,
                    task=task,
                    reasoning_mode=effective_mode,
                    catalog_current=snapshot.catalog_current,
                    stored_mode=preference.mode_id if preference.prefer_pro is not None else None,
                )
                if task is not None and effective_mode == "standard":
                    from sigma.auxiliary_pmt import derive_auxiliary_pmt

                    # Registered callers supply project-specific hard-bound proof.
                    # Native managed selection uses its separate credential/claim path.
                    if (
                        kind == "chatgpt"
                        and snapshot.transport_mode == "chatgpt"
                        and personal_pair_authorized is not None
                        and not personal_pair_authorized(
                            snapshot.scope, selected.model, selected.effort
                        )
                    ):
                        raise ValueError("No verified Personal scope output-bound evidence.")

                    effective = derive_auxiliary_pmt(
                        selected.pmt,
                        task,
                        scope=snapshot.scope,
                        models=snapshot.models,
                        require_streaming=True,
                        pair_authorized=(
                            None
                            if kind != "chatgpt"
                            or snapshot.transport_mode != "chatgpt"
                            or personal_pair_authorized is None
                            else partial(personal_pair_authorized, snapshot.scope)
                        ),
                    )
                    if effective != selected.pmt:
                        selected = replace(
                            selected,
                            model=effective.model,
                            effort=effective.thinking,
                            configured_model=preference.model_id,
                            configured_effort=preference.thinking_id,
                        )
                return selected
        raise ValueError("Saved model preference is unavailable.")


def make_provider_router(
    store: ProviderSettings,
    fence: SnapshotFence | None = None,
    *,
    request_fence: Callable[[Request, VerifiedSession], SnapshotFence] | None = None,
    managed_sponsored_default: bool = False,
) -> APIRouter:
    if (fence is None) == (request_fence is None):
        raise ValueError("Exactly one trusted snapshot fence source is required.")
    router = APIRouter(tags=["providers"])

    def for_request(request: Request, session: VerifiedSession) -> SnapshotFence:
        if request_fence is not None:
            return request_fence(request, session)
        assert fence is not None
        return fence

    async def promote_verified_secondary(
        request_snapshot: SnapshotFence, session: VerifiedSession
    ) -> None:
        """Promote only on a definitive Primary loss and an exact verified Secondary.

        Inventory is intent reconciliation, not authority to dispatch a provider
        attempt. Never infer loss from an incomplete inventory or catalog.
        """

        def connection_state(snapshot: ProviderSnapshot, connection_id: str | None):
            return (
                next(
                    (row for row in snapshot.options if row.connection_id == connection_id),
                    None,
                ),
                next(
                    (
                        row
                        for row in snapshot.connection_scopes
                        if row.connection_id == connection_id
                    ),
                    None,
                ),
            )

        def pair_state(
            snapshot: ProviderSnapshot, connection_id: str, pref: SavedPreference
        ) -> Literal["usable", "unusable", "unknown"]:
            option, _ = connection_state(snapshot, connection_id)
            scope = snapshot.scope
            kind = _authorized(snapshot).get(connection_id)
            if (
                not snapshot.inventory_complete
                or option is None
                or kind is None
                or scope is None
                or scope.owner != session.owner
                or scope.connection_id != connection_id
                or snapshot.catalog_current is None
                or not snapshot.catalog_current()
            ):
                return "unknown"
            if kind == "gemini":
                if (
                    scope.family != "vertex"
                    or snapshot.transport_mode != "gemini"
                    or scope.billing_project != option.project_id
                ):
                    return "unknown"
            elif kind == "gateway":
                if scope.family != "gateway" or snapshot.transport_mode != "gateway":
                    return "unknown"
            elif scope.family != "openai" or snapshot.transport_mode not in (
                ("chatgpt",) if kind == "chatgpt" else ("chatgpt", "api_key")
            ):
                return "unknown"
            if pref.model_id is None or pref.thinking_id is None:
                return "unusable"
            catalog = catalog_dto(
                scope=scope,
                revision=pref.revision,
                models=snapshot.models,
                selected_model_id=pref.model_id,
                selected_thinking_id=pref.thinking_id,
                require_streaming=True,
                selected_mode_id=pref.mode_id,
                transport_mode=_mode_transport(snapshot),
                prefer_pro=pref.prefer_pro,
            )
            rows = catalog["models"]
            if not rows or any(row["availability"] == "temporarily_throttled" for row in rows):
                return "unknown"
            for row in rows:
                if row["id"] == pref.model_id:
                    if row["availability"] == "advertised":
                        return "unknown"
                    if row["availability"] == "available":
                        if pref.mode_id != "standard" and not any(
                            item["id"] == pref.mode_id for item in row.get("modes", ())
                        ):
                            return "unknown"
                        return (
                            "usable"
                            if any(effort["id"] == pref.thinking_id for effort in row["efforts"])
                            else "unusable"
                        )
                    # Absence of verified access alone is not proof of loss.
                    evidence = next(
                        evidence
                        for capability, evidence in snapshot.models
                        if capability.model_id == pref.model_id
                    )
                    return "unusable" if evidence.health == "unavailable" else "unknown"
            # An empty or wholly unverified discovery is not a negative result.
            return (
                "unusable" if any(row["availability"] == "available" for row in rows) else "unknown"
            )

        async with request_snapshot(session, None) as snapshot:
            _check(session, snapshot)
            primary = _inventory(store, session, snapshot)
            secondary = _inventory(store, session, snapshot, slot="secondary")
            if (
                not snapshot.inventory_complete
                or not primary["model_selection_enabled"]
                or primary["revision"] != secondary["revision"]
            ):
                return
            saved = store.selection(session.owner)
            old_primary = saved.requested
            if saved.revision != primary["revision"] or saved.unresolved_legacy is not None:
                return
            primary_id = primary["effective_connection_id"]
            secondary_id = secondary["effective_connection_id"]
            if (
                not secondary_id
                or secondary["requested_connection_id"] != secondary_id
                or (primary_id is not None and primary_id != old_primary)
            ):
                return
            revision = primary["revision"]
            primary_pref = store.preference(session.owner, old_primary) if old_primary else None
            primary_state = connection_state(snapshot, old_primary)
            # Direct user-paid keys require explicit payer selection. Never
            # promote into or out of this connection on loss/removal.
            if any(
                option.connection_method == "api_key"
                and option.connection_id in (old_primary, secondary_id)
                for option in snapshot.options
            ):
                return
            if primary_state[0] is not None and primary_state[0].health == "temporarily_throttled":
                return

        primary_catalog_current = None
        if primary_id:
            async with request_snapshot(session, primary_id) as snapshot:
                _check(session, snapshot, primary_id)
                if (
                    connection_state(snapshot, old_primary) != primary_state
                    or primary_pref is None
                    or pair_state(snapshot, primary_id, primary_pref) != "unusable"
                ):
                    return
                primary_catalog_current = snapshot.catalog_current

        async with request_snapshot(session, secondary_id) as snapshot:
            _check(session, snapshot, secondary_id)
            if (
                not snapshot.inventory_complete
                or connection_state(snapshot, old_primary) != primary_state
                or (primary_catalog_current is not None and not primary_catalog_current())
            ):
                return
            current_primary = _inventory(store, session, snapshot)
            current_secondary = _inventory(store, session, snapshot, slot="secondary")
            if (
                not current_primary["model_selection_enabled"]
                or current_primary["revision"] != revision
                or current_secondary["revision"] != revision
                or current_primary["effective_connection_id"] != primary_id
                or current_secondary["effective_connection_id"] != secondary_id
            ):
                return
            # Read once, validate that exact revision and pair, and CAS it.
            # Never read a newer, unverified preference after validation.
            pref = store.preference(session.owner, secondary_id, slot="secondary")
            kind = _authorized(snapshot).get(secondary_id)
            if kind is None or pair_state(snapshot, secondary_id, pref) != "usable":
                return
            store.promote_secondary(
                session.owner,
                expected_revision=revision,
                expected_primary_id=old_primary,
                primary_preference_revision=primary_pref.revision if primary_pref else "0",
                secondary_connection_id=secondary_id,
                secondary_preference_revision=pref.revision,
                verified_kind=kind,
                verified_mode=pref.mode_id,
            )

    @router.get(_PREFIX)
    async def inventory(request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        session = _verified(request)
        request_snapshot = for_request(request, session)
        if managed_sponsored_default:
            await initialize_verified_sponsored_default(store, request_snapshot, session)
        try:
            await promote_verified_secondary(request_snapshot, session)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
        except (ValueError, RuntimeError, TimeoutError):
            # Discovery can change or become busy between fences. Optional
            # reconciliation must never turn uncertain evidence into a write.
            pass
        async with request_snapshot(session, None) as snapshot:
            _check(session, snapshot)
            result = _inventory(store, session, snapshot)
            secondary = _inventory(store, session, snapshot, slot="secondary")
            # Two independently captured reads must describe the same saved
            # selection revision; never publish a mixed pre/post-swap pair.
            if secondary["revision"] != result["revision"]:
                raise HTTPException(409, "Provider settings changed.")
            result["secondary"] = {
                key: secondary[key]
                for key in ("requested_connection_id", "effective_connection_id")
            }
            result["secondary"]["configured"] = secondary["requested_connection_id"] is not None
            result["secondary"]["unavailable_reason"] = secondary.get("unavailable_reason")
            for connection in result["connections"]:
                # Compatibility discriminator remains internal transport data.
                # Sponsorship is read-only, server-derived metadata.
                connection["sponsored"] = connection["provider"] == "chatgpt_sponsored"
            if getattr(request.app.state, "provider_registration_enabled", False) is True:
                result["provider_ui_version"] = 1
            if snapshot.api_key_configuration_available and store.explicit_only:
                result["api_key_configuration_available"] = True
                result["api_key_revision"] = next(
                    (
                        scope.authorization_generation
                        for scope in snapshot.connection_scopes
                        if scope.inference_principal.startswith("cloud_personal_api_key:")
                    ),
                    None,
                )
            if store.explicit_only:
                result["personal_staging_available"] = (
                    getattr(request.app.state, "personal_staging_available", False) is True
                )
            return result

    def key_browser(request: Request):
        from sigma.provider_lifecycle import BrowserAuthority

        session = _verified(request)
        if (
            not store.explicit_only
            or not cloud_auth.config().local
            or getattr(request.app.state, "provider_registration_enabled", False) is not True
        ):
            raise HTTPException(404, "Direct API-key configuration is unavailable.")
        browser = BrowserAuthority.verify(cloud_auth._raw_session(request, cloud_auth.config()))
        if (browser.owner, browser.generation) != (session.owner, session.generation):
            raise HTTPException(401, "Verified SIGMA session changed.")
        return browser

    @router.get(_PREFIX + "/api-key")
    async def direct_key_status(request: Request, response: Response):
        from sigma.provider_api_key import key_status

        response.headers["Cache-Control"] = "no-store"
        try:
            return await key_status(key_browser(request))
        except (ValueError, RuntimeError, TimeoutError):
            raise HTTPException(403, "Direct API-key configuration is unavailable.") from None

    @router.put(_PREFIX + "/api-key")
    async def direct_key_configure(request: Request, response: Response):
        from sigma.provider_api_key import configure_key

        response.headers["Cache-Control"] = "no-store"
        # Parse manually: ordinary Pydantic validation errors echo invalid
        # input values, which must never happen for a write-only secret.
        browser = key_browser(request)
        try:
            raw = await request.body()
            if len(raw) > 8192:
                raise ValueError()
            body = json.loads(raw)
            if (
                not isinstance(body, dict)
                or set(body) != {"key", "expected_revision", "expected_key_revision"}
                or (body["key"] is not None and not isinstance(body["key"], str))
                or any(
                    not isinstance(body[field], str) or not 1 <= len(body[field]) <= 128
                    for field in ("expected_revision", "expected_key_revision")
                )
            ):
                raise ValueError()
        except (ValueError, UnicodeError, TypeError):
            raise HTTPException(422, "Invalid API-key configuration request.") from None
        try:
            return await configure_key(
                browser,
                store,
                key=body["key"],
                expected_revision=body["expected_revision"],
                expected_key_revision=body["expected_key_revision"],
            )
        except (ValueError, RuntimeError, TimeoutError):
            # A failed persistence acknowledgement may be ambiguous. The
            # client must refresh status; never echo the secret or retry.
            raise HTTPException(
                409, "API-key configuration not confirmed. Refresh status."
            ) from None

    @router.get(_PREFIX + "/operations/{operation_id}")
    async def operation(request: Request, response: Response, operation_id: str):
        response.headers["Cache-Control"] = "no-store"
        session = _verified(request)
        return store.operation_status(
            session.owner, session.generation, _operation_id(operation_id)
        )

    @router.post(_PREFIX + "/select")
    async def select(request: Request, response: Response, body: SelectBody):
        response.headers["Cache-Control"] = "no-store"
        session = _verified(request)
        operation_id = _operation_id(body.operation_id)
        async with for_request(request, session)(session, body.connection_id) as snapshot:
            _check(session, snapshot)
            _inventory(store, session, snapshot)
            try:
                receipt = store.mutate(
                    session.owner,
                    session.generation,
                    operation_id,
                    action="select",
                    expected_revision=body.expected_revision,
                    connection_id=body.connection_id,
                    verified_connections=_authorized(snapshot),
                    model_selection_enabled=body.model_selection_enabled,
                    slot=body.slot,
                )
            except ValueError:
                raise HTTPException(400, "Conflicting operation identity.") from None
            except RuntimeError:
                raise HTTPException(503, "Provider operation capacity unavailable.") from None
            if receipt.get("error_code") == "stale_revision":
                response.status_code = 409
            return receipt

    @router.post(_PREFIX + "/swap")
    async def swap(request: Request, response: Response, body: SwapBody):
        response.headers["Cache-Control"] = "no-store"
        session = _verified(request)
        operation_id = _operation_id(body.operation_id)
        request_snapshot = for_request(request, session)

        def verified_pair(snapshot: ProviderSnapshot, identifier: str, slot: PMTSlot):
            if identifier not in _authorized(snapshot) or snapshot.scope is None:
                return False
            _check(session, snapshot, identifier)
            preference = store.preference(session.owner, identifier, slot=slot)
            catalog = catalog_dto(
                scope=snapshot.scope,
                revision=preference.revision,
                models=snapshot.models,
                selected_model_id=preference.model_id,
                selected_thinking_id=preference.thinking_id,
                require_streaming=False,
                selected_mode_id=preference.mode_id,
                transport_mode=_mode_transport(snapshot),
                prefer_pro=preference.prefer_pro,
            )
            return any(
                row["id"] == preference.model_id
                and row["availability"] == "available"
                and any(item["id"] == preference.thinking_id for item in row["efforts"])
                and (
                    preference.mode_id == "standard"
                    or any(item["id"] == preference.mode_id for item in row.get("modes", ()))
                )
                for row in catalog["models"]
            )

        # Do not nest two credential/role fences (the auth DB writer is not
        # reentrant). Validate each saved pair, then CAS both slot revisions
        # under the final verified role/catalog snapshot. This is intent only;
        # subsequent dispatch revalidates the actual credential and payer.
        async with request_snapshot(session, body.primary_connection_id) as snapshot:
            _check(session, snapshot)
            first = verified_pair(snapshot, body.primary_connection_id, "primary")
        async with request_snapshot(session, body.secondary_connection_id) as snapshot:
            _check(session, snapshot)
            second = verified_pair(snapshot, body.secondary_connection_id, "secondary")
            authorized = _authorized(snapshot)
            if body.primary_connection_id == body.secondary_connection_id:
                first = verified_pair(snapshot, body.primary_connection_id, "primary")
            if not first or not second:
                authorized = {}
            try:
                receipt = store.swap(
                    session.owner,
                    session.generation,
                    operation_id,
                    expected_revision=body.expected_revision,
                    primary_connection_id=body.primary_connection_id,
                    secondary_connection_id=body.secondary_connection_id,
                    primary_preference_revision=body.primary_preference_revision,
                    secondary_preference_revision=body.secondary_preference_revision,
                    verified_connections=authorized,
                )
            except SecondaryUnconfiguredError:
                raise HTTPException(409, "Secondary is unconfigured.") from None
            except ValueError:
                raise HTTPException(400, "Conflicting operation identity.") from None
            except RuntimeError:
                raise HTTPException(503, "Provider operation capacity unavailable.") from None
            if receipt.get("error_code") == "stale_revision":
                response.status_code = 409
            return receipt

    @router.get(_PREFIX + "/{connection_id}/models")
    async def models(
        request: Request, response: Response, connection_id: str, slot: PMTSlot = "primary"
    ):
        response.headers["Cache-Control"] = "no-store"
        session = _verified(request)
        async with for_request(request, session)(session, connection_id) as snapshot:
            _check(session, snapshot, connection_id)
            preference = store.preference(session.owner, connection_id, slot=slot)
            assert snapshot.scope is not None
            return catalog_dto(
                scope=snapshot.scope,
                revision=preference.revision,
                models=snapshot.models,
                selected_model_id=preference.model_id,
                selected_thinking_id=preference.thinking_id,
                require_streaming=False,
                selected_mode_id=preference.mode_id,
                transport_mode=_mode_transport(snapshot),
                prefer_pro=preference.prefer_pro,
            )

    @router.put(_PREFIX + "/{connection_id}/preferences")
    async def preferences(
        request: Request, response: Response, connection_id: str, body: PreferenceBody
    ):
        response.headers["Cache-Control"] = "no-store"
        session = _verified(request)
        operation_id = _operation_id(body.operation_id)
        async with for_request(request, session)(session, connection_id) as snapshot:
            _check(session, snapshot, connection_id)
            assert snapshot.scope is not None
            # Validate the entire scoped catalog before selecting a row.
            catalog_dto(
                scope=snapshot.scope,
                revision=body.expected_revision,
                models=snapshot.models,
                selected_model_id=None,
                selected_thinking_id=None,
                require_streaming=False,
            )
            pair = next(
                (
                    (capability, evidence)
                    for capability, evidence in snapshot.models
                    if capability.model_id == body.model_id
                ),
                (None, None),
            )
            try:
                receipt = store.mutate(
                    session.owner,
                    session.generation,
                    operation_id,
                    action="preference",
                    expected_revision=body.expected_revision,
                    connection_id=connection_id,
                    model_id=body.model_id,
                    thinking_id=body.thinking_id,
                    mode_id=body.mode_id,
                    prefer_pro=body.prefer_pro,
                    transport_mode=_mode_transport(snapshot),
                    verified_connections=_authorized(snapshot),
                    current_scope=snapshot.scope,
                    capability=pair[0],
                    evidence=pair[1],
                    slot=body.slot,
                    expected_selection_revision=body.expected_selection_revision,
                )
            except ValueError:
                raise HTTPException(400, "Conflicting operation identity.") from None
            except RuntimeError:
                raise HTTPException(503, "Provider operation capacity unavailable.") from None
            if receipt.get("error_code") == "stale_revision":
                response.status_code = 409
            return receipt

    return router
