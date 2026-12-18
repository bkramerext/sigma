"""Receipt-bound staged local Personal authorization; never activates on callback."""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from pathlib import Path
from uuid import UUID

from sigma import ai_store, chatgpt_auth, cloud_auth, cloud_workspaces
from sigma.gemini_connection import local_selection_store
from sigma.projects import ProjectError
from sigma.provider_inventory import _live_policy, opaque_connection_id
from sigma.provider_lifecycle import BrowserAuthority, role_fence
from sigma.provider_settings import PMTSlot, ProviderSettings


def state_digest(state: dict) -> str:
    return hashlib.sha256(
        json.dumps(state, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def personal_credential_baseline(state: dict) -> str:
    """Exclude only uncommitted key drafts; all committed credentials remain CAS-bound."""
    return state_digest(
        {key: value for key, value in state.items() if key != "registered_api_key_drafts"}
    )


def recovery_store() -> ProviderSettings:
    cfg = cloud_auth.config()
    if not cfg.local or cfg.database is None:
        raise ProjectError("Personal selection storage is unavailable.")
    return local_selection_store(cfg.database.parent)


def recover_selection(path: Path, state: dict, store: ProviderSettings | None = None) -> None:
    """Resolve a durable prepare under the existing credential lock."""
    prepared = state.get("prepared_personal_selection")
    if prepared is None:
        return
    store = store if store is not None else recovery_store()
    try:
        receipt = store.staged_status(
            prepared["owner"],
            prepared["generation"],
            prepared["operation_id"],
            prepared["binding"],
            expected_identity=prepared["store_identity"],
        )
        if receipt["status"] == "applied":
            if receipt.get("connection_id") != prepared["connection_id"]:
                raise ValueError("Inconsistent Personal selection receipt")
            state["accounts"][prepared["account_id"]] = prepared["account"]
            state["active"], state["mode"] = prepared["account_id"], "chatgpt"
        elif receipt["status"] not in {"unknown", "rejected"}:
            raise ValueError("Inconsistent Personal selection receipt")
    except (KeyError, ValueError) as exc:
        raise ProjectError("Personal selection recovery is unavailable.") from exc
    state.pop("prepared_personal_selection")
    ai_store.write(path, state)


def owned_attempt(
    identifier: str, authority: BrowserAuthority, *, allow_expired: bool = False
) -> chatgpt_auth.Attempt:
    attempt = chatgpt_auth._owned_attempt(identifier, staged_generation=authority.generation)
    if (
        attempt.staged_generation != authority.generation
        or attempt.owner_subject != authority.owner
    ):
        raise ProjectError("Personal authorization expired or belongs to another browser.")
    if time.monotonic() > attempt.expires:
        chatgpt_auth._cancel_attempt(attempt)
        if not allow_expired:
            raise ProjectError("Personal authorization expired.")
    return attempt


async def commit(
    authority: BrowserAuthority,
    store: ProviderSettings,
    pending_id: str,
    expected_revision: str,
    operation_id: str,
    *,
    slot: PMTSlot = "primary",
) -> dict:
    try:
        if str(UUID(operation_id)) != operation_id or UUID(operation_id).version != 4:
            raise ValueError
    except ValueError:
        raise ProjectError("Invalid provider operation identifier.") from None
    expected_store = recovery_store()
    if (
        not store.explicit_only
        or store._path != expected_store._path
        or store.identity() != expected_store.identity()
    ):
        raise ProjectError("Personal selection storage is unavailable.")
    intent = {"pending_id": pending_id, "revision": expected_revision}
    if slot != "primary":
        intent["slot"] = slot
    binding = state_digest(intent)
    directory = ai_store.directory()
    async with ai_store.transaction_at(directory) as state:
        prior = store.staged_status(authority.owner, authority.generation, operation_id, binding)
        if prior["status"] != "unknown":
            return prior
        attempt = owned_attempt(pending_id, authority)
        account = attempt.staged_record
        if (
            attempt.status != "account_selection"
            or account is None
            or not account.get("plan_authorized")
            or account["expires_at"] <= time.time() + 60
            or attempt.staged_baseline != personal_credential_baseline(state)
        ):
            raise ProjectError("Personal authorization changed or expired. Connect again.")
        workspace = cloud_workspaces.current()
        if workspace is None or workspace.guest or workspace.verified_subject != authority.owner:
            raise ProjectError("Verified provider workspace required.")
        account_id = secrets.token_urlsafe(18)
        identity = f"cloud_personal_chatgpt:{workspace.subject_hash}:{account_id}"
        connection_id = opaque_connection_id(authority.owner, "chatgpt", identity)
        with role_fence(authority) as live:
            if _live_policy(live)[1] or workspace.email != live.principal.email:
                raise ProjectError("Personal provider selection is not authorized.")
            state["prepared_personal_selection"] = {
                "owner": authority.owner,
                "generation": authority.generation,
                "operation_id": operation_id,
                "binding": binding,
                "store_identity": store.identity(),
                "connection_id": connection_id,
                "account_id": account_id,
                "account": account,
            }
            ai_store.write(directory / "credentials.json", state)
            receipt = store.mutate(
                authority.owner,
                authority.generation,
                operation_id,
                action="select",
                expected_revision=expected_revision,
                connection_id=connection_id,
                verified_connections={connection_id: "chatgpt"},
                staged_binding=binding,
                slot=slot,
            )
            recover_selection(directory / "credentials.json", state, store)
        if receipt["status"] == "applied":
            chatgpt_auth.finish(attempt, "connected", "ChatGPT connected.")
        return receipt
