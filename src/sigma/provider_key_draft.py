"""Private, reversible direct-key draft foundation; no mounted routes.

No physical test or publication authority exists here. The committed owner
credential and settings are untouched. The future exact diagnostic claim and
receipt gate must be implemented before any test/commit action is exposed.
"""

from __future__ import annotations

import time
from dataclasses import asdict
from typing import Any
from uuid import uuid4

from sigma import ai_store, cloud_auth, login_sessions, provider_api_key
from sigma.inference_adapter import InferenceBinding
from sigma.model_catalog import validate_pair
from sigma.projects import ProjectError
from sigma.provider_inventory import opaque_connection_id
from sigma.provider_lifecycle import BrowserAuthority, FencedRole
from sigma.provider_openai_model_test import prepare_api_key_test
from sigma.provider_settings import PMTSlot, ProviderSettings

_DRAFTS = "registered_api_key_drafts"
_TTL = 900
_MAX_DRAFTS = 32
_ACTIVE = ("model_selection", "test_unavailable")
_NEVER_ADMITTED = "never_admitted_v1"


def _baseline(db, store: ProviderSettings, owner: str, connection_id: str) -> dict:
    """Read both slots and relevant preferences in the same settings transaction."""
    slots: dict[str, Any] = {}

    def preference_payload(identifier: str, slot: PMTSlot) -> dict:
        payload = asdict(store._preference(db, owner, identifier, slot))
        # Keep existing in-flight draft commitments byte-compatible on migration.
        if payload["prefer_pro"] is None:
            del payload["prefer_pro"]
        return payload

    for slot in ("primary", "secondary"):
        selection = store._selection(db, owner, slot)
        connections = {connection_id}
        if selection.requested is not None:
            connections.add(selection.requested)
        slots[slot] = {
            "selection": asdict(selection),
            "preferences": {
                identifier: preference_payload(identifier, slot)
                for identifier in sorted(connections)
            },
        }
        # Persisted JSON has lists, not tuples; compare the same representation.
        slots[slot]["selection"]["last_selected"] = [list(pair) for pair in selection.last_selected]
    return {"store_identity": store._read_identity(db), "slots": slots}


def _drafts(state: dict) -> dict:
    result = state.get(_DRAFTS, {})
    if not isinstance(result, dict) or len(result) > _MAX_DRAFTS:
        raise ProjectError("Provider draft storage unavailable.")
    return result


def sweep_expired_drafts(state: dict, *, now: float) -> bool:
    """Owner-store maintenance; no obsolete browser proof or ledger mutation."""
    drafts = dict(_drafts(state))
    changed = False
    for identifier, draft in drafts.items():
        if draft["step"] in _ACTIVE and draft["expires"] <= now:
            drafts[identifier] = _retire(draft, "expired")
            changed = True
    if changed:
        state[_DRAFTS] = drafts
    return changed


def _session_live(live: FencedRole, draft: dict) -> bool:
    """Check a stored hash-only selector under the already locked auth DB."""
    selector = draft.get("selector_hash")
    if not isinstance(selector, str):
        return False
    row = live.database.execute(
        "SELECT * FROM sessions WHERE token_hash=? AND subject=?",
        (selector, draft["owner"]),
    ).fetchone()
    cfg = cloud_auth.config()
    return (
        row is not None
        and login_sessions.expiry(live.database, row) > cloud_auth._now()
        and cloud_auth._authorization_in_db(live.database, cfg, row["subject"], row["email"])
        in ("member", "admin")
    )


def _sweep_revoked(drafts: dict, live: FencedRole) -> bool:
    changed = False
    for identifier, draft in drafts.items():
        if draft["step"] in _ACTIVE and not _session_live(live, draft):
            drafts[identifier] = _retire(draft, "stale")
            changed = True
    return changed


def _make_room(drafts: dict) -> None:
    """Only explicitly never-admitted retired records can be reclaimed.

    A future claim implementation MUST change admission_state durably under
    this same lock before reserving any physical diagnostic operation. Missing
    or unknown states are never eligible. The ledger is never deleted here.
    """
    while len(drafts) >= _MAX_DRAFTS:
        candidate = next(
            (
                identifier
                for identifier, draft in drafts.items()
                if draft["step"] in ("cancelled", "expired", "stale")
                and draft.get("admission_state") == _NEVER_ADMITTED
                and "token" not in draft
            ),
            None,
        )
        if candidate is None:
            return
        del drafts[candidate]


def _project(draft: dict) -> dict:
    step = draft["step"]
    actions = {
        "model_selection": ["choose_model", "cancel"],
        "test_unavailable": ["back", "cancel"],
        "cancelled": [],
        "expired": [],
        "stale": [],
        "committed": [],
    }[step]
    possible_send = draft.get("admission_state") != _NEVER_ADMITTED
    if possible_send:
        actions = [action for action in actions if action == "cancel"]
    return {
        "draft_id": draft["draft_id"],
        "revision": draft["revision"],
        "slot": draft["slot"],
        "connection_id": draft["connection_id"],
        "operation_id": draft["operation_id"],
        "step": step,
        "actions": actions,
        "credential_configured": step in ("model_selection", "test_unavailable"),
        "generation_verified": step == "committed",
        "committed": step == "committed",
        "execution_available": False,
        "recovery": (
            {
                "operation_id": draft["operation_id"],
                "phase": "test",
                "revision": draft.get("diagnostic_intent", {}).get("revision", draft["revision"]),
            }
            if possible_send and step != "committed"
            else None
        ),
        "commit_policy": "none",
        "publication_receipt": draft.get("publication_receipt"),
        "model": draft.get("model"),
        "effort": draft.get("effort"),
        "mode": "standard",
        "expires_at": draft["expires"],
        "maximum_reviewed_liability_usd": draft.get("maximum_cost"),
    }


def _retire(draft: dict, step: str) -> dict:
    # Retain nonsecret operation identity for original status reconciliation.
    return {
        **{key: value for key, value in draft.items() if key != "token"},
        "step": step,
        "revision": uuid4().hex,
    }


def _save(path, state: dict, drafts: dict) -> None:
    # Write under the existing vault -> role -> settings lock order; do not
    # mutate the yielded state and cause a second write after fences release.
    ai_store.write(path / "credentials.json", {**state, _DRAFTS: drafts})


async def begin_key_draft(
    browser: BrowserAuthority,
    store: ProviderSettings,
    *,
    slot: PMTSlot,
    key: str | None,
    expected_revision: str,
    expected_key_revision: str,
) -> dict:
    """Stage a proposed replacement, or reuse the unchanged committed key."""
    workspace = provider_api_key._workspace(browser)
    if slot not in ("primary", "secondary") or not store.explicit_only:
        raise ProjectError("Provider draft unavailable.")
    if key is not None and not provider_api_key._valid_key(key):
        raise ProjectError("Enter a valid API key.")
    path = ai_store.personal_directory_for_subject(browser.owner)
    principal = f"cloud_personal_api_key:{workspace.subject_hash}"
    identifier = opaque_connection_id(browser.owner, "chatgpt", principal)
    async with ai_store.transaction_at(path) as state:
        with provider_api_key.role_fence(browser) as live, store._write() as db:
            provider_api_key._require_configuration_allowed(live)
            active, generation = provider_api_key._record(state)
            baseline = _baseline(db, store, browser.owner, identifier)
            selection = baseline["slots"][slot]["selection"]
            other = baseline["slots"]["secondary" if slot == "primary" else "primary"]
            if (
                selection["revision"] == "0"
                or selection["revision"] != expected_revision
                or generation != expected_key_revision
                or (key is None and active is None)
            ):
                raise ProjectError("Provider configuration changed. Refresh and retry.")
            # Replacing a shared credential would change both slots at commit.
            # That joint-publication contract is not implemented yet.
            if key is not None and other["selection"]["requested"] == identifier:
                raise ProjectError("Shared API-key replacement requires both-slot authorization.")
            drafts = dict(_drafts(state))
            # Persist cleanup even if every history slot must be retained.
            if _sweep_revoked(drafts, live):
                _save(path, state, drafts)
            _make_room(drafts)
            if len(drafts) >= _MAX_DRAFTS:
                raise ProjectError("Provider draft history capacity reached.")
            draft_id = uuid4().hex
            draft = {
                "draft_id": draft_id,
                "revision": uuid4().hex,
                "operation_id": str(uuid4()),
                "attempt_id": uuid4().hex,
                "owner": browser.owner,
                "session": browser.generation,
                "selector_hash": login_sessions.selector_hash(browser.proof),
                "admission_state": _NEVER_ADMITTED,
                "workspace": workspace.workspace_id,
                "slot": slot,
                "connection_id": identifier,
                "principal": principal,
                "baseline": baseline,
                "key_revision": generation,
                "credential_generation": uuid4().hex if key is not None else generation,
                "token": key if key is not None else active,
                "expires": time.time() + _TTL,
                "step": "model_selection",
            }
            drafts[draft_id] = draft
            _save(path, state, drafts)
            return _project(draft)


async def update_key_draft(
    browser: BrowserAuthority,
    store: ProviderSettings,
    draft_id: str,
    *,
    action: str = "status",
    revision: str | None = None,
    model: str | None = None,
    effort: str | None = None,
) -> dict:
    """Server-owned transitions only; test and commit are deliberately absent."""
    workspace = provider_api_key._workspace(browser)
    path = ai_store.personal_directory_for_subject(browser.owner)
    if not store.explicit_only or action not in ("status", "choose_model", "back", "cancel"):
        raise ProjectError("Provider draft action unavailable.")
    async with ai_store.transaction_at(path) as state:
        with provider_api_key.role_fence(browser) as live, store._write() as db:
            provider_api_key._require_configuration_allowed(live)
            drafts = dict(_drafts(state))
            if _sweep_revoked(drafts, live):
                _save(path, state, drafts)
            old = drafts.get(draft_id)
            if (
                not isinstance(old, dict)
                or old.get("owner") != browser.owner
                or old.get("session") != browser.generation
                or old.get("workspace") != workspace.workspace_id
            ):
                raise ProjectError("Provider draft unavailable.")
            draft = dict(old)
            if draft["step"] in ("model_selection", "test_unavailable"):
                _, current_key = provider_api_key._record(state)
                if draft["expires"] <= time.time():
                    draft = _retire(draft, "expired")
                elif (
                    current_key != draft["key_revision"]
                    or _baseline(db, store, browser.owner, draft["connection_id"])
                    != draft["baseline"]
                ):
                    draft = _retire(draft, "stale")
            if draft != old:
                drafts[draft_id] = draft
                _save(path, state, drafts)
            if action == "status":
                projection = _project(draft)
                if draft.get("admission_state") != _NEVER_ADMITTED:
                    from sigma.provider_draft_ledger import _original_draft_status_locked

                    original = _original_draft_status_locked(
                        browser,
                        draft["operation_id"],
                        expected_intent=draft.get("diagnostic_intent"),
                    )
                    projection["original_status"] = original
                    receipt = draft.get("publication_receipt")
                    if (
                        draft["step"] == "test_unavailable"
                        and draft.get("admission_state") == "execution_started"
                        and original.get("physical_receipt_verified") is True
                        and provider_api_key._valid_key(draft.get("token"))
                    ):
                        projection["generation_verified"] = True
                        if receipt is None and "publication_binding" not in draft:
                            projection.update(
                                step="commit_ready",
                                actions=["commit", "cancel"],
                                commit_policy="automatic",
                                recovery=None,
                            )
                        elif receipt is not None and receipt["status"] == "unknown":
                            projection.update(
                                step="commit_ready",
                                actions=["commit", "cancel"],
                                commit_policy="retry_only",
                                recovery=None,
                            )
                return projection
            if action == "cancel" and draft["step"] == "cancelled":
                return _project(draft)
            if revision != draft["revision"] or action not in _project(draft)["actions"]:
                raise ProjectError("Provider draft changed. Refresh and retry.")
            if action == "cancel":
                draft = _retire(draft, "cancelled")
            elif action == "back":
                for field in ("model", "effort", "maximum_cost", "catalog_revision"):
                    draft.pop(field, None)
                draft["step"] = "model_selection"
                draft["revision"] = uuid4().hex
            else:
                if model is None or effort is None:
                    raise ProjectError("Choose a reviewed model and thinking level.")
                try:
                    validate_pair(model, effort)
                except ValueError:
                    raise ProjectError("Choose a reviewed model and thinking level.") from None
                binding = InferenceBinding(
                    browser.owner,
                    "workspace:" + workspace.workspace_id,
                    draft["operation_id"],
                    draft["attempt_id"],
                    draft["connection_id"],
                    "openai",
                    "api_key",
                    "api_key",
                    draft["principal"],
                    None,
                    None,
                    draft["credential_generation"],
                    model,
                    effort,
                )
                # This is only a cost capability, NOT a live catalog/receipt.
                maximum = (
                    str(prepare_api_key_test(binding).maximum_cost)
                    if model == "gpt-6-luna"
                    else None
                )
                draft.update(
                    model=model,
                    effort=effort,
                    maximum_cost=maximum,
                    step="test_unavailable",
                    revision=uuid4().hex,
                )
            drafts[draft_id] = draft
            _save(path, state, drafts)
            return _project(draft)
