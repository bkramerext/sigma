"""Unmounted metadata discovery and consent preview for a staged direct key."""

from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING
from uuid import uuid4

import httpx

from sigma import ai_store, model_catalog, openai_connection, provider_api_key, provider_key_draft
from sigma.projects import ProjectError
from sigma.provider_draft_ledger import _intent
from sigma.provider_routing import CatalogScope, ModelEvidence, ReviewedCapability, validate_choice
from sigma.provider_workspace_operations import semantic_digest

if TYPE_CHECKING:
    from sigma.provider_catalog_cache import CatalogCache, CatalogRows
    from sigma.provider_lifecycle import BrowserAuthority
    from sigma.provider_settings import ProviderSettings


def draft_scope(browser: BrowserAuthority, draft: dict) -> CatalogScope:
    return CatalogScope(
        browser.owner,
        draft["connection_id"],
        "openai",
        draft["principal"],
        None,
        None,
        draft["credential_generation"],
        "openai-reviewed-2026-10-23",
    )


def catalog_commitment(rows: CatalogRows) -> str:
    return semantic_digest([[asdict(cap), asdict(evidence)] for cap, evidence in rows])


def _current(browser, store, db, live, state, draft_id, revision):
    provider_api_key._require_configuration_allowed(live)
    draft = provider_key_draft._drafts(state).get(draft_id)
    if (
        not isinstance(draft, dict)
        or draft.get("owner") != browser.owner
        or draft.get("session") != browser.generation
        or draft.get("revision") != revision
        or draft.get("step") not in ("model_selection", "test_unavailable")
        or draft.get("admission_state") != provider_key_draft._NEVER_ADMITTED
        or not provider_api_key._valid_key(draft.get("token"))
        or provider_api_key._record(state)[1] != draft["key_revision"]
        or provider_key_draft._baseline(db, store, browser.owner, draft["connection_id"])
        != draft["baseline"]
    ):
        raise ProjectError("Original draft catalog authority changed.")
    return draft


async def discover_draft_catalog(
    browser: BrowserAuthority,
    store: ProviderSettings,
    draft_id: str,
    *,
    revision: str,
    cache: CatalogCache,
    transport: httpx.MockTransport,
) -> tuple[dict, CatalogRows]:
    """Read staged key metadata with existing parser; offline transport mandatory.

    A request may be in flight without holding auth/settings locks. Recheck
    the exact draft, credential nonce, and baseline before accepting results.
    """
    workspace = provider_api_key._workspace(browser)
    if not store.explicit_only or not isinstance(transport, httpx.MockTransport):
        raise ProjectError("Draft catalog production discovery is disabled.")
    path = ai_store.personal_directory_for_subject(browser.owner)

    async def read_draft():
        async with ai_store.transaction_at(path) as state:
            with provider_api_key.role_fence(browser) as live, store._write() as db:
                draft = _current(browser, store, db, live, state, draft_id, revision)
                if draft["workspace"] != workspace.workspace_id:
                    raise ProjectError("Draft workspace changed.")
                return draft

    draft = await read_draft()
    scope = draft_scope(browser, draft)

    async def load():
        current = await read_draft()
        if draft_scope(browser, current) != scope or current["token"] != draft["token"]:
            raise ProjectError("Draft credential changed.")
        result = await openai_connection._check(current["token"], "api_key", transport=transport)
        rows = []
        status = result.result["status"]
        for identifier, model in model_catalog.CATALOG.items():
            available = status == "connected" and identifier in result.known
            cap = ReviewedCapability(
                identifier,
                str(model["label"]),
                tuple(
                    (effort, effort.title())
                    for effort in model_catalog.reviewed_efforts(identifier)
                ),
                True,
                True,
                str(model["relative_cost"]),
            )
            health = (
                "temporarily_throttled"
                if status == "limited"
                else "available"
                if available
                else "unavailable"
            )
            rows.append(
                (
                    cap,
                    ModelEvidence(
                        scope, identifier, available, False, health, admission_eligible=available
                    ),
                )
            )

        return tuple(rows)

    rows = await cache.get(scope, load)
    current = await read_draft()
    if (
        draft_scope(browser, current) != scope
        or current["token"] != draft["token"]
        or not cache.is_current(scope, rows)
    ):
        cache.invalidate(scope)
        raise ProjectError("Draft catalog changed.")
    saved = current["baseline"]["slots"][current["slot"]]["preferences"][current["connection_id"]]
    preference = None
    if saved["model_id"] is not None and saved["thinking_id"] is not None:
        compatible = False
        matching = [row for row in rows if row[0].model_id == saved["model_id"]]
        if len(matching) == 1:
            try:
                validate_choice(
                    *matching[0],
                    saved["model_id"],
                    saved["thinking_id"],
                    scope=scope,
                    require_streaming=False,
                    mode_id=saved["mode_id"],
                    transport_mode="api_key",
                )
                compatible = True
            except ValueError:
                pass
        preference = {
            "model_id": saved["model_id"],
            "thinking_id": saved["thinking_id"],
            "mode_id": saved["mode_id"],
            "compatible": compatible,
        }
    return {
        "revision": catalog_commitment(rows),
        "saved_preference": preference,
        "models": [
            {
                "id": cap.model_id,
                "label": cap.label,
                "efforts": [{"id": key, "label": label} for key, label in cap.efforts],
                "availability": evidence.health,
            }
            for cap, evidence in rows
        ],
    }, rows


async def preview_draft_test(
    browser: BrowserAuthority,
    store: ProviderSettings,
    draft_id: str,
    *,
    revision: str,
    cache: CatalogCache,
    rows: CatalogRows,
) -> dict:
    workspace = provider_api_key._workspace(browser)
    path = ai_store.personal_directory_for_subject(browser.owner)
    async with ai_store.transaction_at(path) as state:
        with provider_api_key.role_fence(browser) as live, store._write() as db:
            draft = _current(browser, store, db, live, state, draft_id, revision)
            if draft["workspace"] != workspace.workspace_id or draft["step"] != "test_unavailable":
                raise ProjectError("Draft model selection unavailable.")
            scope = draft_scope(browser, draft)
            if not cache.is_current(scope, rows):
                raise ProjectError("Draft catalog changed.")
            matching = [row for row in rows if row[0].model_id == draft["model"]]
            if len(matching) != 1:
                raise ProjectError("Draft model unavailable.")
            try:
                validate_choice(
                    *matching[0],
                    draft["model"],
                    draft["effort"],
                    scope=scope,
                    require_streaming=False,
                    transport_mode="api_key",
                )
            except ValueError:
                raise ProjectError("Draft model unavailable.") from None
            catalog_revision = catalog_commitment(rows)
            draft = {**draft, "catalog_revision": catalog_revision, "revision": uuid4().hex}
            intent = _intent(browser, draft)
            drafts = dict(provider_key_draft._drafts(state))
            drafts[draft_id] = draft
            provider_key_draft._save(path, state, drafts)
            return {
                "revision": draft["revision"],
                "operation_id": draft["operation_id"],
                "scope_commitment": semantic_digest(intent),
                "catalog_revision": catalog_revision,
                "maximum_reviewed_liability_usd": intent["maximum_cost"],
                "execution_available": False,
            }
