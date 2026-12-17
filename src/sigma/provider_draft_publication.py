"""Recoverable direct-key publication after original diagnostic settlement.

Unmounted. A successful diagnostic is not itself a settings commit. The
existing owner store prepare and SQLite mutation receipt jointly determine
publication; all normal credential reads recover a prepared write first.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sigma import ai_store, personal_staged_auth, provider_api_key, provider_key_draft
from sigma.projects import ProjectError
from sigma.provider_draft_ledger import _intent, _original_draft_status_locked
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_workspace_operations import semantic_digest

if TYPE_CHECKING:
    from pathlib import Path

    from sigma.provider_settings import ProviderSettings

_PREPARED = "prepared_direct_key_selection"


def recover_direct_key_selection(path: Path, state: dict) -> None:
    """Resolve a durable prepare using only its original SQLite receipt."""
    prepared = state.get(_PREPARED)
    if prepared is None:
        return
    store = personal_staged_auth.recovery_store()
    try:
        receipt = store.staged_status(
            prepared["owner"],
            prepared["session"],
            prepared["operation_id"],
            prepared["binding"],
            expected_identity=prepared["store_identity"],
        )
        draft_id = prepared["draft_id"]
        draft = provider_key_draft._drafts(state)[draft_id]
        if (
            draft["owner"] != prepared["owner"]
            or draft["session"] != prepared["session"]
            or draft["operation_id"] != prepared["operation_id"]
            or draft["connection_id"] != prepared["connection_id"]
            or draft.get("publication_binding") != prepared["binding"]
            or draft.get("admission_state") != "execution_started"
            or provider_api_key._record(state)[1] != draft["key_revision"]
        ):
            raise ValueError("Inconsistent prepared direct-key selection")
        if receipt["status"] == "applied":
            if (
                receipt.get("connection_id") != draft["connection_id"]
                or prepared["credential"]["generation"] != draft["credential_generation"]
                or prepared["credential"]["token"] != draft["token"]
            ):
                raise ValueError("Inconsistent applied direct-key selection")
            state[provider_api_key._RECORD] = prepared["credential"]
            replacement = provider_key_draft._retire(draft, "committed")
            replacement["publication_receipt"] = receipt
        elif receipt["status"] in ("unknown", "rejected"):
            # The previous committed key is still authoritative. Never replay
            # a physical request or auto-retry an uncertain publication.
            replacement = dict(draft)
            replacement["publication_receipt"] = receipt
        else:
            raise ValueError("Inconsistent direct-key selection receipt")
        state[provider_key_draft._DRAFTS][draft_id] = replacement
        state.pop(_PREPARED)
        ai_store.write(path, state)
    except (KeyError, ValueError) as exc:
        raise ProjectError("Direct-key selection recovery unavailable.") from exc


async def publish_verified_draft(
    browser: BrowserAuthority,
    store: ProviderSettings,
    draft_id: str,
    *,
    revision: str,
    operation_id: str,
    retry: bool = False,
) -> dict:
    """Commit a single original verified diagnostic with fresh settings CAS.

    This is a server-only, unmounted operation. A caller may not supply a
    response proof, alternate model, token, or new operation identifier.
    """
    workspace = provider_api_key._workspace(browser)
    recovery = personal_staged_auth.recovery_store()
    if (
        not store.explicit_only
        or store._path != recovery._path
        or store.identity() != recovery.identity()
    ):
        raise ProjectError("Direct-key selection storage unavailable.")
    directory = ai_store.personal_directory_for_subject(browser.owner)
    path = directory / "credentials.json"
    async with ai_store.transaction_at(directory) as state:
        with provider_api_key.role_fence(browser) as live:
            provider_api_key._require_configuration_allowed(live)
            draft = provider_key_draft._drafts(state).get(draft_id)
            if (
                not isinstance(draft, dict)
                or draft.get("owner") != browser.owner
                or draft.get("session") != browser.generation
                or draft.get("workspace") != workspace.workspace_id
                or draft.get("operation_id") != operation_id
            ):
                raise ProjectError("Original direct-key draft unavailable.")
            previous = draft.get("publication_receipt")
            if previous is not None and previous["status"] in ("applied", "rejected"):
                # Durable receipt is the original result, not a new commit.
                return previous
            if (
                draft.get("revision") != revision
                or draft.get("step") != "test_unavailable"
                or draft.get("admission_state") != "execution_started"
                or not provider_api_key._valid_key(draft.get("token"))
                or provider_api_key._record(state)[1] != draft["key_revision"]
                or (previous is not None and retry is not True)
                or (previous is None and retry is True)
            ):
                raise ProjectError("Original direct-key publication unavailable.")
            intent = _intent(browser, draft)
            if (
                draft.get("diagnostic_intent") != intent
                or _original_draft_status_locked(browser, operation_id, expected_intent=intent).get(
                    "physical_receipt_verified"
                )
                is not True
            ):
                raise ProjectError("Original diagnostic has not been verified.")
            binding = semantic_digest({"intent": intent, "publication": "direct_key_v1"})
            if draft.get("publication_binding", binding) != binding:
                raise ProjectError("Original direct-key publication changed.")
            replacement = dict(state)
            drafts = dict(provider_key_draft._drafts(state))
            drafts[draft_id] = {**draft, "publication_binding": binding}
            replacement[provider_key_draft._DRAFTS] = drafts
            replacement[_PREPARED] = {
                "owner": browser.owner,
                "session": browser.generation,
                "operation_id": operation_id,
                "binding": binding,
                "store_identity": draft["baseline"]["store_identity"],
                "draft_id": draft_id,
                "connection_id": draft["connection_id"],
                "credential": {
                    "token": draft["token"],
                    "generation": draft["credential_generation"],
                },
            }
            ai_store.write(path, replacement)
            receipt = store.mutate(
                browser.owner,
                browser.generation,
                operation_id,
                action="select",
                expected_revision=draft["baseline"]["slots"][draft["slot"]]["selection"][
                    "revision"
                ],
                connection_id=draft["connection_id"],
                verified_connections={draft["connection_id"]: "chatgpt"},
                model_id=draft["model"],
                thinking_id=draft["effort"],
                staged_binding=binding,
                staged_direct_key_baseline=semantic_digest(draft["baseline"]),
                slot=draft["slot"],
            )
            recover_direct_key_selection(path, replacement)
            return receipt
