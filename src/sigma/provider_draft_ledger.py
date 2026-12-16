"""Unmounted direct-key diagnostic journal adapter.

Use the existing workspace journal, not a new ledger. Reservation is deliberately
separate from physical claim: no current OpenAI authority can lease an
uncommitted credential. Until that fence exists, no send or publication action
is exposed. This module does not perform generation or grant normal dispatch.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import asdict
from typing import TYPE_CHECKING
from uuid import uuid4

from sigma import ai_store, cloud_research, provider_api_key, provider_key_draft
from sigma.inference_adapter import InferenceBinding
from sigma.projects import ProjectError
from sigma.provider_admission import _binding_json, _digest, _read_tariff, _units
from sigma.provider_lifecycle import BrowserAuthority, locked_job_quota
from sigma.provider_model_test import LIMITS, PROMPT
from sigma.provider_openai_model_test import prepare_api_key_test
from sigma.provider_routing import CatalogScope, validate_choice
from sigma.provider_workspace_operations import (
    WorkspaceJob,
    WorkspaceOperation,
    _encode,
    _operation_record,
    _reserve_workspace_job,
    _settlement,
    semantic_digest,
    verified_workspace,
)

if TYPE_CHECKING:
    from sigma.provider_catalog_cache import CatalogCache, CatalogRows
    from sigma.provider_settings import ProviderSettings


def _binding(browser: BrowserAuthority, draft: dict) -> InferenceBinding:
    return InferenceBinding(
        browser.owner,
        "workspace:" + draft["workspace"],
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
        draft["model"],
        draft["effort"],
    )


def _intent(browser: BrowserAuthority, draft: dict) -> dict:
    binding = _binding(browser, draft)
    test = prepare_api_key_test(binding)
    wire = test.prepared.admission
    if test.bounds.tariff is None:
        raise ProjectError("Draft diagnostic tariff unavailable.")
    return {
        "version": 1,
        "purpose": "staged_direct_key_model_test",
        "draft_id": draft["draft_id"],
        "revision": draft["revision"],
        "session_generation": browser.generation,
        "slot": draft["slot"],
        "binding": json.loads(_binding_json(binding)),
        "baseline_digest": semantic_digest(draft["baseline"]),
        "key_revision": draft["key_revision"],
        "catalog_revision": draft["catalog_revision"],
        "wire_sha": wire.body_sha256,
        "wire_bytes": wire.body_bytes,
        "input_bound": test.bounds.input_tokens,
        "output_bound": test.bounds.output_tokens,
        "tariff": semantic_digest(
            {key: str(value) for key, value in asdict(test.bounds.tariff).items()}
        ),
        "maximum_cost": str(test.maximum_cost),
        "prompt": PROMPT,
    }


def _operation(draft: dict, intent: dict) -> WorkspaceOperation:
    return WorkspaceOperation(
        draft["workspace"],
        "test_model",
        draft["operation_id"],
        draft["slot"],
        semantic_digest({"intent": intent, "consented": True}),
    )


def _job(browser: BrowserAuthority, draft: dict, intent: dict) -> WorkspaceJob:
    binding = _binding(browser, draft)
    test = prepare_api_key_test(binding)
    op = _operation(draft, intent)
    selection = {
        name: getattr(binding, name)
        for name in (
            "connection_id",
            "family",
            "kind",
            "model",
            "effort",
            "inference_principal",
            "billing_project",
            "location",
            "authorization_generation",
        )
    }
    return WorkspaceJob(
        op,
        browser.owner,
        "workspace:" + uuid4().hex,
        binding.attempt_id,
        _encode(
            {
                "operation": _operation_record(op),
                "owner": browser.owner,
                "selection": selection,
                "draft_model_test": intent,
            }
        ),
        "workspace:" + semantic_digest((op.scope_key, op.operation_id)),
        (
            1,
            LIMITS.max_request_bytes + 8192 + LIMITS.output_tokens,
            "metered",
            test.maximum_cost,
        ),
    )


async def reserve_draft_diagnostic(
    browser: BrowserAuthority,
    store: ProviderSettings,
    draft_id: str,
    *,
    revision: str,
    operation_id: str,
    consented: bool,
    scope_commitment: str,
    cache: CatalogCache,
    catalog_rows: CatalogRows,
) -> WorkspaceJob:
    """Internal reservation only, not a route or a send.

    The server owns the exact generation-scoped catalog cache/rows. A future
    staged catalog discovery must populate these under the draft credential,
    not the committed one. A missing or stale catalog fails closed.
    """
    workspace = provider_api_key._workspace(browser)
    if (
        verified_workspace(browser).workspace_id != workspace.workspace_id
        or not store.explicit_only
        or consented is not True
    ):
        raise ProjectError("Draft diagnostic authority unavailable.")
    path = ai_store.personal_directory_for_subject(browser.owner)
    async with ai_store.transaction_at(path) as state:
        with provider_api_key.role_fence(browser) as live, store._write() as db:
            provider_api_key._require_configuration_allowed(live)
            drafts = dict(provider_key_draft._drafts(state))
            draft = drafts.get(draft_id)
            if (
                not isinstance(draft, dict)
                or draft.get("owner") != browser.owner
                or draft.get("session") != browser.generation
                or draft.get("workspace") != workspace.workspace_id
                or draft.get("revision") != revision
                or draft.get("operation_id") != operation_id
                or draft.get("step") != "test_unavailable"
                or draft.get("admission_state") != provider_key_draft._NEVER_ADMITTED
                or not provider_api_key._valid_key(draft.get("token"))
                or provider_api_key._record(state)[1] != draft["key_revision"]
                or provider_key_draft._baseline(db, store, browser.owner, draft["connection_id"])
                != draft["baseline"]
            ):
                raise ProjectError("Draft diagnostic changed.")
            binding = _binding(browser, draft)
            scope = CatalogScope(
                browser.owner,
                binding.connection_id,
                "openai",
                binding.inference_principal,
                None,
                None,
                binding.authorization_generation,
                "openai-reviewed-2026-10-23",
            )
            from sigma.provider_draft_catalog import catalog_commitment

            if (
                not cache.is_current(scope, catalog_rows)
                or draft.get("catalog_revision") != catalog_commitment(catalog_rows)
            ):
                raise ProjectError("Draft catalog unavailable.")
            matching = [row for row in catalog_rows if row[0].model_id == binding.model]
            if len(matching) != 1:
                raise ProjectError("Draft model unavailable.")
            try:
                validate_choice(
                    *matching[0],
                    binding.model,
                    binding.effort,
                    scope=scope,
                    require_streaming=False,
                    transport_mode="api_key",
                )
            except ValueError:
                raise ProjectError("Draft model unavailable.") from None
            intent = _intent(browser, draft)
            if scope_commitment != semantic_digest(intent):
                raise ProjectError("Draft diagnostic consent changed.")
            locked_job_quota(live, browser.owner, "api_key")
            job = _job(browser, draft, intent)
            # Before any reservation, durably prohibit replay/reclamation.
            # Failure between this write and ledger insertion remains unknown,
            # never an invitation to allocate a replacement operation.
            drafts[draft_id] = {
                **draft,
                "admission_state": "possible_send",
                "diagnostic_intent": intent,
                "diagnostic_job_id": job.job_id,
            }
            provider_key_draft._save(path, state, drafts)
            reserved = _reserve_workspace_job(job)
            if not isinstance(reserved, WorkspaceJob):
                raise ProjectError("Original diagnostic requires status reconciliation.")
            return reserved


def original_draft_status(browser: BrowserAuthority, operation_id: str) -> dict:
    """Read original durable ledger evidence, independent of draft expiry.

    No missing row, billing-only receipt or uncertain attempt is success.
    This adapter is read-only and never dispatches, releases holds or commits.
    """
    with provider_api_key.role_fence(browser):
        return _original_draft_status_locked(browser, operation_id)


def _original_draft_status_locked(
    browser: BrowserAuthority, operation_id: str, *, expected_intent: dict | None = None
) -> dict:
    """Read-only original proof while the caller already holds the role fence."""
    workspace = verified_workspace(browser)
    database = cloud_research._database().resolve()
    if not database.exists():
        return {"operation_id": operation_id, "status": "unknown"}
    uri = database.as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        if (
            db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='admitted_workspace_operations_v1'"
            ).fetchone()
            is None
        ):
            return {"operation_id": operation_id, "status": "unknown"}
        row = db.execute(
            "SELECT * FROM admitted_workspace_operations_v1 "
            "WHERE workspace_id=? AND operation_id=? AND owner=?",
            (workspace.workspace_id, operation_id, browser.owner),
        ).fetchone()
        if row is None:
            return {"operation_id": operation_id, "status": "unknown"}
        marker = json.loads(row["marker"])
        intent = marker.get("draft_model_test")
        if not isinstance(intent, dict) or intent.get("purpose") != "staged_direct_key_model_test":
            raise ProjectError("Original draft diagnostic unavailable.")
        if expected_intent is not None and intent != expected_intent:
            raise ProjectError("Original draft diagnostic intent changed.")
        binding = InferenceBinding(**intent["binding"])
        op = WorkspaceOperation(**marker["operation"])
        test = prepare_api_key_test(binding)
        wire = test.prepared.admission
        if (
            marker.get("owner") != browser.owner
            or binding.owner != browser.owner
            or binding.project != op.scope_key
            or binding.operation_id != operation_id
            or binding.attempt_id != row["attempt_id"]
            or op.workspace_id != workspace.workspace_id
            or op.kind != "test_model"
            or op.resource_id != intent["slot"]
            or op.input_sha256 != semantic_digest({"intent": intent, "consented": True})
            or intent["wire_sha"] != wire.body_sha256
            or intent["wire_bytes"] != wire.body_bytes
            or row["cost_limit_units"] != _units(test.maximum_cost)
            or row["call_limit"] != 1
            or row["cost_scope"] != "metered"
        ):
            raise ProjectError("Original draft diagnostic identity changed.")
        if row["result"] is None:
            # Only a terminal journal with no physical attempt or call proves
            # no send. A running/missing journal is not sufficient.
            job = db.execute(
                "SELECT status FROM jobs WHERE session_id=? AND workspace_id=?",
                (row["job_id"], workspace.workspace_id),
            ).fetchone()
            tables = {
                entry[0] for entry in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            attempt = (
                db.execute(
                    "SELECT state,conflict,held_units FROM provider_attempts_v1 "
                    "WHERE attempt_id=? AND job_id=? AND workspace_id=?",
                    (binding.attempt_id, row["job_id"], workspace.workspace_id),
                ).fetchone()
                if "provider_attempts_v1" in tables else None
            )
            call = db.execute(
                "SELECT status FROM calls WHERE session_id=?",
                (row["job_id"],),
            ).fetchone()
            status = "unknown"
            if attempt is None and call is None and job is not None and job["status"] == "terminal":
                status = "not_dispatched"
            elif attempt is not None and call is not None:
                if attempt["state"] in ("intent", "unknown") and attempt["held_units"] is not None:
                    status = "unknown_held"
                elif attempt["state"] == "settled" and not attempt["conflict"]:
                    status = "response_not_verified"
            return {"operation_id": operation_id, "status": status}
        _settlement(db, row, op, browser.owner)
        saved = json.loads(row["result"])
        attempt = db.execute(
            "SELECT * FROM provider_attempts_v1 WHERE attempt_id=?",
            (binding.attempt_id,),
        ).fetchone()
        receipt = db.execute(
            "SELECT * FROM provider_receipt_evidence_v1 WHERE attempt_id=? AND digest=?",
            (binding.attempt_id, attempt["receipt_digest"]),
        ).fetchone()
        evidence = db.execute(
            "SELECT session_generation FROM provider_binding_evidence_v1 WHERE attempt_id=?",
            (binding.attempt_id,),
        ).fetchone()
        if (
            evidence is None
            or evidence["session_generation"] != intent["session_generation"]
            or receipt is None
            or receipt["http_status"] != 200
            or attempt["wire_sha"] != wire.body_sha256
            or attempt["wire_bytes"] != wire.body_bytes
            or attempt["binding_digest"] != _digest(binding)
            or attempt["input_bound"] != test.bounds.input_tokens
            or attempt["output_bound"] != test.bounds.output_tokens
            or _read_tariff(attempt["tariff"]) != test.bounds.tariff
            or semantic_digest(saved) != row["result_sha"]
            or saved
            != {
                "proof": {
                    "version": 2,
                    "claim_id": attempt["claim_id"],
                    "wire_sha": wire.body_sha256,
                    "wire_bytes": wire.body_bytes,
                    "binding_digest": _digest(binding),
                    "receipt_digest": attempt["receipt_digest"],
                    "terminal_reason": "completed",
                    "exact_ok": True,
                }
            }
        ):
            raise ProjectError("Original draft diagnostic proof changed.")
        return {
            "operation_id": operation_id,
            "status": "model_responded",
            "physical_receipt_verified": True,
        }
