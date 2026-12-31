"""Consent, execution and original status for an exact-slot Vertex model test.

Explicit routine diagnostics use the ordinary reviewed inference envelope.
Legacy previews and the historical one-shot grant retain their original limits.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import closing, contextmanager, nullcontext
from dataclasses import asdict, dataclass, replace
from decimal import Decimal
from html import escape
from typing import TYPE_CHECKING, Literal, cast
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from sigma import cloud_auth, cloud_research, gemini_connection, local_model_test_cli, model_catalog
from sigma.inference_adapter import (
    IncompleteInference,
    InferenceBinding,
    InferenceObservation,
    Limits,
    WireAdmission,
)
from sigma.plan_stream import KNOWN_ERRORS, ChatGPTProviderRejection
from sigma.projects import ProjectError
from sigma.provider_accounting import Tariff, maximum_liability, ordinary_vertex_settlement_tariff
from sigma.provider_admission import (
    AdmissionPolicy,
    _binding_json,
    _digest,
    _read_tariff,
    _receipt_digest,
    _receipt_from_row,
    _units,
)
from sigma.provider_inventory import _gemini_rows_locked
from sigma.provider_lifecycle import BrowserAuthority, GeminiAttemptAuthority, role_fence
from sigma.provider_pricing import reviewed_vertex_bounds
from sigma.provider_registration import ExecutionBudget
from sigma.provider_router import VerifiedSession, _verified, read_selection
from sigma.provider_vertex_models import VERTEX_MODELS
from sigma.provider_workspace_operations import (
    WorkspaceJob,
    WorkspaceOperation,
    _settlement,
    complete_workspace,
    finish_workspace,
    semantic_digest,
    start_workspace,
    verified_workspace,
    workspace_fence,
)

if TYPE_CHECKING:
    import httpx2

    from sigma.provider_pmt import PMTSlot
    from sigma.provider_registration import ProviderRegistration
    from sigma.provider_router import SelectedProvider
    from sigma.provider_settings import ProviderSettings

PROMPT = "Reply with exactly OK."
ROUTINE_PROMPT = 'Return a JSON object with answer equal to "OK".'


class DiagnosticResponse(BaseModel):
    answer: str


def _test_prompt(routine: bool) -> str:
    return ROUTINE_PROMPT if routine else PROMPT


LIMITS = Limits(30, 4096, 65536, 512)
ROUTINE_LIMITS = Limits(30, 4096, 65536, 4096)
MAX_TEST_COST = Decimal("0.01")
ONE_SHOT_MAX_COST = Decimal("1.58")
_ONE_SHOT_GRANT = "1589-local-gemini-once"
_ONE_SHOT_TABLE = "model_test_one_shot_v1"
_LOG = logging.getLogger("sigma.lifecycle.model_test")


def _test_event(
    stage: str,
    reason: str,
    operation_id: str | None = None,
    slot: str | None = None,
    *,
    selected: SelectedProvider | None = None,
    original: dict | None = None,
    physical_send: str = "none",
    send_scope: str = "current_request",
    error: Exception | None = None,
    provider_http_status: int | None = None,
    route_http_status: int | None = None,
) -> None:
    """Log enums, reviewed model IDs and canonical operation UUIDs, never raw inputs.

    A denial of this request does not establish that a reused ID never sent.
    """
    correlation = None
    if isinstance(operation_id, str) and len(operation_id) == 36:
        try:
            parsed = UUID(operation_id)
            if parsed.version == 4 and str(parsed) == operation_id:
                correlation = operation_id
        except ValueError:
            pass
    if selected is not None:
        slot = selected.slot
        funding = {
            "gemini": "google_project",
            "chatgpt_sponsored": "sponsored",
            "chatgpt": "api_key" if selected.transport_mode == "api_key" else "personal",
        }.get(selected.kind)
        source = {
            "transport": selected.transport_mode,
            "funding": funding,
            "model": selected.model,
            "effort": selected.effort,
            "mode": selected.reasoning_mode,
        }
    else:
        source = original or {}
        if original is not None:
            slot = original.get("slot")
    model = source.get("model")
    if not isinstance(model, str) or (
        model not in model_catalog.CATALOG and model not in VERTEX_MODELS
    ):
        model = None
    effort = source.get("effort")
    reviewed_efforts = (
        VERTEX_MODELS[model].efforts
        if model is not None and model in VERTEX_MODELS
        else model_catalog.EFFORTS
    )
    fields = {
        "stage": stage,
        "reason": reason,
        "operation_id": correlation,
        "slot": slot if slot in ("primary", "secondary") else None,
        "transport": source.get("transport")
        if source.get("transport") in ("chatgpt", "api_key", "gemini")
        else None,
        "funding": source.get("funding")
        if source.get("funding") in ("personal", "api_key", "sponsored", "google_project")
        else None,
        "model": model,
        "effort": effort if isinstance(effort, str) and effort in reviewed_efforts else None,
        "mode": source.get("mode") if source.get("mode") in ("standard", "pro") else None,
        "physical_send": physical_send,
        "send_scope": send_scope,
        "exception_class": type(error).__name__ if error is not None else None,
        "provider_http_status": provider_http_status,
        "route_http_status": route_http_status,
    }
    if isinstance(error, ChatGPTProviderRejection):
        # The HTTP response can be 200 while an in-band provider error rejects
        # generation. Emit only fixed local classifications, never raw error text,
        # request identifiers, headers, or arbitrary provider-supplied codes.
        known_codes = set(KNOWN_ERRORS) | {
            "invalid_request_error",
            "invalid_parameter",
            "missing_required_parameter",
            "unsupported_parameter",
            "unsupported_value",
            "model_not_found",
            "model_access_denied",
        }
        known_states = {"unavailable", "limited", "forbidden", "unauthorized", "plan_not_permitted"}
        known_shapes = {
            "responses-error",
            "admission-detail",
            "error-string",
            "top-level-error",
            "other-object",
            "unknown",
        }
        fields["provider_error_code"] = error.code if error.code in known_codes else "unclassified"
        fields["provider_error_state"] = (
            error.state if error.state in known_states else "unclassified"
        )
        fields["provider_stream_event"] = error.stream_event
        fields["provider_response_shape"] = (
            error.response_shape if error.response_shape in known_shapes else "unknown"
        )
    _LOG.info("model_test %s", json.dumps(fields, sort_keys=True))


def _one_shot_principal(principal: cloud_auth.Principal | None) -> bool:
    cfg = cloud_auth.config()
    return bool(
        cfg.enabled
        and cfg.local
        and not cfg.error
        and principal is not None
        and principal.role == "admin"
        and principal.email == cfg.admin_contact_email
        and not principal.subject.startswith(("local-admin:", "mock:"))
    )


def _one_shot_used() -> bool:
    """Read the deployment-wide grant without creating or renewing it."""
    try:
        uri = cloud_research._database().resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                (_ONE_SHOT_TABLE,),
            ).fetchone():
                return False
            return (
                db.execute(
                    "SELECT 1 FROM model_test_one_shot_v1 WHERE grant_id=?", (_ONE_SHOT_GRANT,)
                ).fetchone()
                is not None
            )
    except (OSError, sqlite3.Error, cloud_research.CloudResearchUnavailable):
        raise ProjectError("One-shot authorization ledger unavailable.") from None


def _one_shot_lost(browser: BrowserAuthority, operation_id: str) -> bool:
    """Prove a distinct operation consumed the grant; never infer no send."""
    workspace = verified_workspace(browser)
    try:
        uri = cloud_research._database().resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            grant = db.execute(
                "SELECT * FROM model_test_one_shot_v1 WHERE grant_id=?", (_ONE_SHOT_GRANT,)
            ).fetchone()
            if grant is None:
                return False
            original = db.execute(
                "SELECT * FROM admitted_workspace_operations_v1 "
                "WHERE workspace_id=? AND operation_id=?",
                (grant["workspace_id"], grant["operation_id"]),
            ).fetchone()
            if original is None:
                return False
            _require_original_grant(
                db,
                original["workspace_id"],
                original["operation_id"],
                original["owner"],
                original["job_id"],
                original["attempt_id"],
                original["marker"],
                original["cost_limit_units"],
            )
            return (
                grant["workspace_id"],
                grant["owner"],
                grant["operation_id"],
            ) != (workspace.workspace_id, browser.owner, operation_id)
    except (OSError, sqlite3.Error, cloud_research.CloudResearchUnavailable, ProjectError):
        return False


def consume_one_shot(db, job: WorkspaceJob, principal: cloud_auth.Principal) -> None:
    """Consume once in the SAME durable transaction as original reservation."""
    cost = job.budget[3]
    if (
        not _one_shot_principal(principal)
        or principal.subject != job.owner
        or job.operation.kind != "test_model"
        or cost is None
        or not MAX_TEST_COST < cost <= ONE_SHOT_MAX_COST
    ):
        raise ProjectError("One-shot model test authorization unavailable.")
    db.execute("""
        CREATE TABLE IF NOT EXISTS model_test_one_shot_v1 (
            grant_id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            operation_id TEXT NOT NULL,
            owner TEXT NOT NULL,
            job_id TEXT NOT NULL,
            attempt_id TEXT NOT NULL,
            marker_sha TEXT NOT NULL,
            cost_units INTEGER NOT NULL
        )
    """)
    try:
        db.execute(
            "INSERT INTO model_test_one_shot_v1 VALUES(?,?,?,?,?,?,?,?)",
            (
                _ONE_SHOT_GRANT,
                job.operation.workspace_id,
                job.operation.operation_id,
                job.owner,
                job.job_id,
                job.attempt_id,
                semantic_digest(job.marker),
                _units(cost),
            ),
        )
    except sqlite3.IntegrityError:
        raise ProjectError("One-shot model test already used.") from None


def _require_original_grant(
    db, workspace_id, operation_id, owner, job_id, attempt_id, marker, cost_units
) -> None:
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (_ONE_SHOT_TABLE,)
    ).fetchone():
        raise ProjectError("Original one-shot grant unavailable.")
    grant = db.execute(
        "SELECT workspace_id,operation_id,owner,job_id,attempt_id,marker_sha,cost_units "
        "FROM model_test_one_shot_v1 WHERE grant_id=?",
        (_ONE_SHOT_GRANT,),
    ).fetchone()
    if grant is None or tuple(grant) != (
        workspace_id,
        operation_id,
        owner,
        job_id,
        attempt_id,
        semantic_digest(marker),
        cost_units,
    ):
        raise ProjectError("Original one-shot grant changed.")


@dataclass(frozen=True)
class ModelTestConsent:
    operation_id: str
    slot: PMTSlot
    connection_id: str
    model: str
    effort: str
    mode: str
    transport: str
    selection_revision: str
    preference_revision: str
    budget_commitment: str
    scope_commitment: str
    browser_generation: str
    funding: str
    region: str
    consented: bool
    one_shot: bool = False
    routine: bool = False


def diagnostic_selection(
    browser: BrowserAuthority, selected: SelectedProvider, *, routine: bool = False
) -> dict:
    return {
        "version": 3 if routine else 2,
        "slot": selected.slot,
        "connection_id": selected.connection_id,
        "model": selected.model,
        "effort": selected.effort,
        "mode": selected.reasoning_mode,
        "transport": selected.transport_mode,
        "funding": "google_project",
        "region": selected.scope.location,
        "selection_revision": selected.selection_revision,
        "preference_revision": selected.preference_revision,
        "session_generation": browser.generation,
        "capability_revision": selected.scope.capability_revision,
        "owner": browser.owner,
        "authorization_generation": selected.scope.authorization_generation,
        "inference_principal": selected.scope.inference_principal,
        "billing_project": selected.scope.billing_project,
    }


class SponsoredModelTestUnavailable(ProjectError):
    """The sponsored diagnostic has no admitted execution path."""


def model_test_budget(selected: SelectedProvider, *, routine: bool = False) -> ExecutionBudget:
    """Bound the whole reviewed physical envelope, not just the visible answer.

    Native subscription transport currently has no approved bound in the
    managed local composition. Do not disguise allowance estimates as caps.
    Vertex reserves full reviewed input capacity, including reasoning output.
    """
    limits = ROUTINE_LIMITS if routine else LIMITS
    if selected.kind == "chatgpt_sponsored":
        raise SponsoredModelTestUnavailable("Sponsored model verification is not supported.")
    if selected.transport_mode == "chatgpt":
        raise ProjectError("Model test requires verified subscription output-bound evidence.")
    if (
        selected.kind == "gemini"
        and selected.family == "vertex"
        and selected.transport_mode == "gemini"
        and selected.scope.location == "global"
        and selected.reasoning_mode == "standard"
    ):
        model = VERTEX_MODELS.get(selected.model)
        if (
            model is None
            or selected.effort not in model.efforts
            or limits.output_tokens > model.output_tokens
        ):
            raise ProjectError("Model test has no reviewed Vertex bounds.")
        incoming, tariff = model.input_tokens, model.tariff
    else:
        raise ProjectError("Model test transport is unavailable.")
    liability = _units(maximum_liability(tariff, incoming, limits.output_tokens))
    return ExecutionBudget(
        1,
        incoming + limits.output_tokens,
        Decimal(liability) / cloud_research.USD_UNITS,
        "metered",
        limits,
    )


def budget_commitment(budget: ExecutionBudget) -> str:
    return semantic_digest(
        {
            "call_limit": budget.call_limit,
            "token_limit": budget.token_limit,
            "cost_limit": str(budget.cost_limit),
            "cost_scope": budget.cost_scope,
            "limits": asdict(budget.limits),
            "cumulative_input_limit": budget.cumulative_input_limit,
        }
    )


def scope_commitment(
    browser: BrowserAuthority,
    selected: SelectedProvider,
    budget: ExecutionBudget,
    operation_id: str,
    *,
    one_shot: bool = False,
    routine: bool = False,
) -> str:
    """Opaque commitment only; never return the private scope fields."""
    try:
        parsed = UUID(operation_id)
        if str(parsed) != operation_id or parsed.version != 4:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise ProjectError("Invalid model test operation.") from None
    return semantic_digest(
        {
            "workspace": verified_workspace(browser).workspace_id,
            "operation_id": operation_id,
            "selection": diagnostic_selection(browser, selected, routine=routine),
            "budget": budget_commitment(budget),
            "prompt": _test_prompt(routine),
            **({"one_shot": _ONE_SHOT_GRANT} if one_shot else {}),
        }
    )


async def _explicit_selection(
    registration: ProviderRegistration, browser: BrowserAuthority, slot: PMTSlot
) -> SelectedProvider:
    verified_workspace(browser)
    store = registration.store
    if slot not in ("primary", "secondary") or not store.explicit_only:
        raise ProjectError("Explicit model test selection required.")
    saved = store.selection(browser.owner, slot=slot)
    if (
        not saved.requested
        or saved.unresolved_legacy is not None
        or not saved.model_selection_enabled
    ):
        raise ProjectError("Diagnostic model selection unavailable.")
    fence = (
        registration._managed_snapshot_fence(browser)
        if registration.managed_local_candidate
        else registration.snapshot_fence(browser)
    )
    try:
        selected = await read_selection(
            store, fence, VerifiedSession(browser.owner, browser.generation), slot=slot
        )
    except ValueError as exc:
        raise ProjectError("Diagnostic model selection unavailable.") from exc
    if (
        selected.slot != slot
        or selected.require_secondary_absent
        or selected.connection_id != saved.requested
        or selected.selection_revision != saved.revision
        or selected.catalog_current is None
        or not selected.catalog_current()
    ):
        raise ProjectError("Diagnostic model selection changed.")
    return selected


async def _logged_explicit_selection(
    registration: ProviderRegistration,
    browser: BrowserAuthority,
    slot: PMTSlot,
    operation_id: str,
    stage: str,
) -> SelectedProvider:
    try:
        return await _explicit_selection(registration, browser, slot)
    except (ProjectError, ValueError, gemini_connection.GeminiConnectionError) as exc:
        _test_event(stage, "saved_selection_unavailable", operation_id, slot, error=exc)
        raise


async def _diagnostic_selection_and_budget(
    registration: ProviderRegistration,
    browser: BrowserAuthority,
    slot: PMTSlot,
    operation_id: str,
    stage: str,
    *,
    selected: SelectedProvider | None = None,
    routine: bool = False,
) -> tuple[SelectedProvider, ExecutionBudget]:
    if selected is None:
        selected = await _logged_explicit_selection(
            registration, browser, slot, operation_id, stage
        )
    try:
        budget = model_test_budget(selected, routine=routine)
    except ProjectError as exc:
        if selected.transport_mode == "chatgpt":
            reason = "native_subscription_output_bound_unavailable"
        elif selected.transport_mode != "gemini":
            reason = "model_test_transport_unavailable"
        else:
            reason = "reviewed_vertex_bound_unavailable"
        _test_event(stage, reason, operation_id, selected=selected, error=exc)
        raise
    _test_event(stage, "reviewed_budget_available", operation_id, selected=selected)
    return selected, budget


async def _native_allowance_preview(
    registration: ProviderRegistration,
    browser: BrowserAuthority,
    slot: PMTSlot,
    operation_id: str,
    selected: SelectedProvider,
) -> dict:
    from sigma.provider_native_model_test import native_personal_preview

    try:
        result = await native_personal_preview(
            registration, browser, slot, operation_id, selected=selected
        )
    except (ProjectError, ValueError) as exc:
        _test_event(
            "preview",
            "native_allowance_unavailable",
            operation_id,
            selected=selected,
            error=exc,
        )
        raise
    _test_event(
        "preview",
        "native_allowance_ready",
        operation_id,
        selected=selected,
        route_http_status=200,
    )
    return result


# Funding and physical transport must both match. Original status and execute
# continue to use receipt/consent types, never the currently selected provider.
_ALLOWANCE_PREVIEW_DRIVERS: dict[
    tuple[str, str | None],
    Callable[
        [ProviderRegistration, BrowserAuthority, PMTSlot, str, SelectedProvider], Awaitable[dict]
    ],
] = {
    ("chatgpt", "chatgpt"): _native_allowance_preview,
    ("chatgpt_sponsored", "chatgpt"): _native_allowance_preview,
}


async def model_test_preview(
    registration: ProviderRegistration,
    browser: BrowserAuthority,
    slot: PMTSlot,
    operation_id: str,
    *,
    routine: bool = False,
) -> dict:
    """Show the actual conservative envelope, never imply a successful call."""
    selected = await _logged_explicit_selection(
        registration, browser, slot, operation_id, "preview"
    )
    # Managed subscription diagnostics use their existing allowance adapter;
    # all other selections still require the ordinary reviewed monetary bound.
    driver = _ALLOWANCE_PREVIEW_DRIVERS.get((selected.kind, selected.transport_mode))
    if registration.managed_local_candidate and driver is not None:
        return await driver(registration, browser, slot, operation_id, selected)
    selected, budget = await _diagnostic_selection_and_budget(
        registration, browser, slot, operation_id, "preview", selected=selected, routine=routine
    )
    eligible = (
        not routine
        and registration._bounded_vertex_admission
        and _one_shot_principal(cloud_auth.resolve_session(browser.proof))
        and budget.cost_limit is not None
        and MAX_TEST_COST < budget.cost_limit <= ONE_SHOT_MAX_COST
    )
    used = eligible and _one_shot_used()
    one_shot = eligible and not used
    routine_ready = (
        routine
        and registration._bounded_vertex_admission
        and budget.cost_limit is not None
        and budget.cost_limit > 0
    )
    status = (
        "ready"
        if one_shot or routine_ready
        else "one_shot_used"
        if used
        else "cost_bound_unavailable"
        if budget.cost_limit is None or budget.cost_limit > MAX_TEST_COST
        else "dispatch_disabled"
    )
    _test_event("preview", status, operation_id, selected=selected, route_http_status=200)
    return {
        "operation_id": operation_id,
        "slot": slot,
        "model": selected.model,
        "effort": selected.effort,
        "mode": selected.reasoning_mode,
        "transport": selected.transport_mode,
        "funding": "google_project",
        "region": selected.scope.location,
        "selection_revision": selected.selection_revision,
        "preference_revision": selected.preference_revision,
        "budget_commitment": budget_commitment(budget),
        "scope_commitment": scope_commitment(
            browser, selected, budget, operation_id, one_shot=one_shot, routine=routine
        ),
        "maximum_reviewed_liability_usd": str(budget.cost_limit),
        "maximum_test_liability_usd": str(
            budget.cost_limit if routine else ONE_SHOT_MAX_COST if eligible else MAX_TEST_COST
        ),
        **({"routine": True} if routine else {}),
        "one_shot": one_shot,
        "total_token_bound": budget.token_limit,
        "output_token_bound": budget.limits.output_tokens,
        "execution_available": one_shot or routine_ready,
        "status": status,
        "message": "No model call was made.",
    }


def model_test_status(browser: BrowserAuthority, operation_id: str) -> dict:
    """Read only original diagnostic intent and receipt; never consult selection."""
    workspace = verified_workspace(browser)
    unavailable = ProjectError("Original model test unavailable or access denied.")
    try:
        if str(UUID(operation_id)) != operation_id or UUID(operation_id).version != 4:
            raise unavailable
        from sigma.provider_native_model_test import original_native_personal_status

        # Both readers enforce original workspace ownership and reject any
        # conflicting same-UUID claim. Neither resolves today's selection.
        try:
            return original_native_personal_status(browser, operation_id)
        except ProjectError:
            pass
        with role_fence(browser):
            uri = cloud_research._database().resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN")
                tables = {
                    row[0]
                    for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
                }
                if not {"admitted_workspace_operations_v1", "jobs", "calls"} <= tables:
                    raise unavailable
                row = db.execute(
                    "SELECT * FROM admitted_workspace_operations_v1 "
                    "WHERE workspace_id=? AND operation_id=?",
                    (workspace.workspace_id, operation_id),
                ).fetchone()
                if row is None or row["owner"] != browser.owner:
                    raise unavailable
                marker = json.loads(row["marker"])
                operation = WorkspaceOperation(**marker["operation"])
                selection = marker["model_test"]
                job = db.execute(
                    "SELECT workspace_id,project_id,project_relpath,idempotency_key,job_kind,"
                    "session_slot,status FROM jobs WHERE session_id=?",
                    (row["job_id"],),
                ).fetchone()
                if (
                    marker["owner"] != browser.owner
                    or operation.kind != "test_model"
                    or operation.workspace_id != workspace.workspace_id
                    or operation.operation_id != operation_id
                    or selection["slot"] != operation.resource_id
                    or selection["funding"] != "google_project"
                    or selection["version"] not in (1, 2, 3)
                    or row["call_limit"] != 1
                    or job is None
                    or tuple(job)[:6]
                    != (
                        workspace.workspace_id,
                        operation.scope_key,
                        operation.scope_key,
                        "workspace:" + semantic_digest((operation.scope_key, operation_id)),
                        "workspace",
                        0,
                    )
                ):
                    raise unavailable
                if (
                    "native_workspace_claims_v1" in tables
                    and db.execute(
                        "SELECT 1 FROM native_workspace_claims_v1 WHERE workspace_id=? AND operation_id=?",
                        (workspace.workspace_id, operation_id),
                    ).fetchone()
                ):
                    raise unavailable
                result = _original_status(
                    db, tables, row, operation, marker, job_terminal=job["status"] == "terminal"
                )
                http = result["http_status"]
                physical_send = (
                    "confirmed"
                    if http is not None or result["physical_receipt_verified"]
                    else "none"
                    if result["status"] in ("dispatch_disabled", "not_dispatched")
                    else "unknown"
                )
                _test_event(
                    "status",
                    result["status"],
                    operation_id,
                    original=selection,
                    physical_send=physical_send,
                    send_scope="original_operation",
                    provider_http_status=http,
                )
                return result
    except (
        sqlite3.Error,
        cloud_research.CloudResearchUnavailable,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
    ) as exc:
        raise unavailable from exc


def _original_status(db, tables, row, operation, marker, *, job_terminal=False):
    """Project the uniquely joined original receipt without schema writes or refresh."""
    unavailable = ProjectError("Original model test unavailable or access denied.")
    result = {
        "status": "dispatch_disabled",
        "slot": operation.resource_id,
        "http_status": None,
        "physical_receipt_verified": False,
        "execution_available": False,
    }
    calls = db.execute(
        "SELECT call_id,workspace_id,session_id,status FROM calls "
        "WHERE session_id=? OR call_id=? LIMIT 2",
        (row["job_id"], row["attempt_id"]),
    ).fetchall()
    attempts = (
        db.execute(
            "SELECT * FROM provider_attempts_v1 WHERE job_id=? OR attempt_id=? LIMIT 2",
            (row["job_id"], row["attempt_id"]),
        ).fetchall()
        if "provider_attempts_v1" in tables
        else []
    )
    routine = marker["model_test"]["version"] == 3
    # The routine budget was derived from the reviewed physical envelope at
    # admission, not from a browser-supplied ceiling. Preserve historical grants.
    ceiling = (
        Decimal(row["cost_limit_units"]) / cloud_research.USD_UNITS if routine else MAX_TEST_COST
    )
    if not routine and row["cost_limit_units"] > _units(MAX_TEST_COST):
        # A historical dormant reservation was allowed above the ordinary
        # execution cap, but cannot claim or report physical evidence.
        if not calls and not attempts and row["result"] is None:
            return result
        _require_original_grant(
            db,
            operation.workspace_id,
            operation.operation_id,
            row["owner"],
            row["job_id"],
            row["attempt_id"],
            row["marker"],
            row["cost_limit_units"],
        )
        ceiling = ONE_SHOT_MAX_COST
    if not calls and not attempts and row["result"] is None:
        if routine and job_terminal:
            return {**result, "status": "not_dispatched"}
        return result
    if (
        len(calls) != 1
        or len(attempts) != 1
        or not {
            "provider_binding_evidence_v1",
            "provider_receipt_evidence_v1",
            "provider_job_caps_v1",
        }
        <= tables
    ):
        raise unavailable
    attempt = attempts[0]
    if (
        tuple(calls[0])[:3] != (row["attempt_id"], operation.workspace_id, row["job_id"])
        or (
            attempt["attempt_id"],
            attempt["workspace_id"],
            attempt["job_id"],
            attempt["operation_id"],
            attempt["family"],
            attempt["kind"],
            attempt["funding"],
        )
        != (
            row["attempt_id"],
            operation.workspace_id,
            row["job_id"],
            operation.operation_id,
            "vertex",
            "gemini",
            "google_project",
        )
        or not attempt["claim_id"]
    ):
        raise unavailable
    evidence = db.execute(
        "SELECT binding_json,session_generation FROM provider_binding_evidence_v1 WHERE attempt_id=?",
        (row["attempt_id"],),
    ).fetchone()
    cap = db.execute(
        "SELECT call_limit,token_limit,cost_scope,cost_limit_units FROM provider_job_caps_v1 "
        "WHERE job_id=? AND workspace_id=?",
        (row["job_id"], operation.workspace_id),
    ).fetchone()
    selection = marker["model_test"]
    if (
        evidence is None
        or selection["version"] not in (2, 3)
        or evidence["session_generation"] != selection["session_generation"]
        or cap is None
        or tuple(cap)
        != (row["call_limit"], row["token_limit"], row["cost_scope"], row["cost_limit_units"])
    ):
        raise unavailable
    binding = InferenceBinding(**json.loads(evidence["binding_json"]))
    if (
        _binding_json(binding) != evidence["binding_json"]
        or _digest(binding) != attempt["binding_digest"]
        or (
            binding.owner,
            binding.project,
            binding.operation_id,
            binding.attempt_id,
            binding.connection_id,
            binding.family,
            binding.kind,
            binding.funding,
            binding.model,
            binding.effort,
            binding.reasoning_mode,
            binding.location,
            binding.inference_principal,
            binding.billing_project,
            binding.authorization_generation,
        )
        != (
            row["owner"],
            operation.scope_key,
            operation.operation_id,
            row["attempt_id"],
            selection["connection_id"],
            "vertex",
            "gemini",
            selection["funding"],
            selection["model"],
            selection["effort"],
            selection["mode"],
            selection["region"],
            selection["inference_principal"],
            selection["billing_project"],
            selection["authorization_generation"],
        )
        or (attempt["model"], attempt["effort"]) != (binding.model, binding.effort)
        or selection["owner"] != row["owner"]
        or selection["transport"] != "gemini"
    ):
        raise unavailable
    tariff = _read_tariff(attempt["tariff"])
    if (
        not isinstance(attempt["wire_sha"], str)
        or len(attempt["wire_sha"]) != 64
        or any(c not in "0123456789abcdef" for c in attempt["wire_sha"])
        or not 0 < attempt["wire_bytes"] <= attempt["input_bound"]
        or attempt["input_bound"] + attempt["output_bound"] > row["token_limit"]
        or tariff is None
        or attempt["held_units"]
        != _units(maximum_liability(tariff, attempt["input_bound"], attempt["output_bound"]))
        or row["cost_scope"] != "metered"
        or row["call_limit"] != 1
        or attempt["output_bound"] != (ROUTINE_LIMITS if routine else LIMITS).output_tokens
        or attempt["wire_bytes"] > (ROUTINE_LIMITS if routine else LIMITS).max_request_bytes
        or attempt["input_bound"] + attempt["output_bound"] != row["token_limit"]
        or not 0 < attempt["held_units"] <= row["cost_limit_units"] <= _units(ceiling)
    ):
        raise unavailable
    if attempt["conflict"]:
        return {**result, "status": "receipt_conflict"}
    receipts = db.execute(
        "SELECT * FROM provider_receipt_evidence_v1 WHERE attempt_id=? LIMIT 17",
        (row["attempt_id"],),
    ).fetchall()
    if len(receipts) > 16:
        raise unavailable
    statuses = set()
    canonical = None
    for evidence_row in receipts:
        receipt = _receipt_from_row(evidence_row)
        if _receipt_digest(receipt) != evidence_row["digest"]:
            raise unavailable
        if receipt.http_status is not None:
            statuses.add(receipt.http_status)
        if evidence_row["digest"] == attempt["receipt_digest"]:
            canonical = receipt
    if len(statuses) > 1:
        raise unavailable
    http = next(iter(statuses)) if statuses else None
    if http not in (200, 403, 404, 429):
        http = None
    if attempt["state"] == "settled":
        _settlement(db, row, operation, row["owner"])
        if row["result"] is None:
            # A billing receipt alone does not attest to accepted output.
            return {
                **result,
                "status": "settled_response_not_verified" if routine else "response_not_verified",
                "http_status": http,
            }
        saved = json.loads(row["result"])
        if (
            not isinstance(saved, dict)
            or set(saved) != {"proof"}
            or semantic_digest(saved) != row["result_sha"]
            or not isinstance(saved["proof"], dict)
            or canonical is None
            or canonical.state != "terminal"
            or canonical.http_status != 200
            or canonical.usage.invalid
        ):
            raise unavailable
        proof = saved["proof"]
        reason, exact_ok = proof.get("terminal_reason"), proof.get("exact_ok")
        if (
            type(exact_ok) is not bool
            or reason not in ("STOP", "MAX_TOKENS")
            or (reason == "MAX_TOKENS" and exact_ok)
            or proof
            != {
                "version": 1,
                "claim_id": attempt["claim_id"],
                "wire_sha": attempt["wire_sha"],
                "wire_bytes": attempt["wire_bytes"],
                "binding_digest": attempt["binding_digest"],
                "receipt_digest": attempt["receipt_digest"],
                "terminal_reason": reason,
                "exact_ok": exact_ok,
            }
        ):
            raise unavailable
        return {
            **result,
            "status": (
                "incomplete"
                if reason == "MAX_TOKENS"
                else "model_responded"
                if exact_ok
                else "response_not_accepted"
            ),
            "http_status": 200,
            "physical_receipt_verified": True,
        }
    if (
        attempt["state"] not in ("intent", "unknown")
        or row["result"] is not None
        or attempt["charged_units"] is not None
        or attempt["receipt_digest"] is not None
        or attempt["observed_input"] is not None
        or attempt["observed_output"] is not None
        or attempt["token_hold"] != attempt["input_bound"] + attempt["output_bound"]
        or calls[0]["status"] != ("reserved" if attempt["state"] == "intent" else "unknown")
    ):
        raise unavailable
    # A known provider rejection is distinct from an ambiguous transport
    # loss. Preserve the original unknown ledger hold, but a fresh explicit
    # diagnostic may be requested after the rejected operation.
    status = "provider_rejected" if routine and http == 404 else "unknown_held"
    return {**result, "status": status, "http_status": http}


def _operation(
    browser: BrowserAuthority,
    selected: SelectedProvider,
    budget: ExecutionBudget,
    operation_id: str,
    *,
    one_shot: bool = False,
    routine: bool = False,
) -> WorkspaceOperation:
    return WorkspaceOperation(
        verified_workspace(browser).workspace_id,
        "test_model",
        operation_id,
        selected.slot,
        semantic_digest(
            {
                "selection": diagnostic_selection(browser, selected, routine=routine),
                "budget": budget_commitment(budget),
                "prompt": _test_prompt(routine),
                "consented": True,
                **({"one_shot": _ONE_SHOT_GRANT} if one_shot else {}),
            }
        ),
    )


def validate_reservation(
    browser: BrowserAuthority,
    operation: WorkspaceOperation,
    selected: SelectedProvider,
    budget: ExecutionBudget,
    store: ProviderSettings | None,
    *,
    one_shot: bool = False,
    routine: bool = False,
) -> None:
    if (
        (routine and one_shot)
        or store is None
        or not store.explicit_only
        or selected.scope.owner != browser.owner
        or selected.catalog_current is None
        or not selected.catalog_current()
        or selected.require_secondary_absent
        or selected.task is not None
        or selected.preference_pair != (selected.model, selected.effort)
        or selected.slot != operation.resource_id
        or budget != model_test_budget(selected, routine=routine)
        or operation
        != _operation(
            browser, selected, budget, operation.operation_id, one_shot=one_shot, routine=routine
        )
    ):
        raise ProjectError("Model test authority changed.")


async def reserve_model_test(
    registration: ProviderRegistration, browser: BrowserAuthority, consent: ModelTestConsent
) -> WorkspaceJob | dict:
    """Reserve an internal dormant intent only. No physical send.

    No execution endpoint calls this function while the cost gate is blocked.
    The consent POST retains operation_id on duplicate clicks/timeouts.
    """
    verified_workspace(browser)
    store = registration.store
    if (
        consent.consented is not True
        or consent.browser_generation != browser.generation
        or consent.funding != "google_project"
        or consent.region != "global"
        or consent.slot not in ("primary", "secondary")
        or not store.explicit_only
    ):
        raise ProjectError("Explicit model test consent and selection required.")
    saved = store.selection(browser.owner, slot=consent.slot)
    if (
        saved.requested != consent.connection_id
        or saved.revision != consent.selection_revision
        or saved.unresolved_legacy is not None
        or not saved.model_selection_enabled
    ):
        raise ProjectError("Diagnostic model selection changed.")
    selected = await _explicit_selection(registration, browser, consent.slot)
    if (
        selected.slot != consent.slot
        or selected.scope.location != consent.region
        or selected.require_secondary_absent
        or (
            selected.connection_id,
            selected.model,
            selected.effort,
            selected.reasoning_mode,
            selected.transport_mode,
            selected.selection_revision,
            selected.preference_revision,
        )
        != (
            consent.connection_id,
            consent.model,
            consent.effort,
            consent.mode,
            consent.transport,
            consent.selection_revision,
            consent.preference_revision,
        )
    ):
        raise ProjectError("Diagnostic model selection changed.")
    budget = model_test_budget(selected, routine=consent.routine)
    if consent.budget_commitment != budget_commitment(
        budget
    ) or consent.scope_commitment != scope_commitment(
        browser,
        selected,
        budget,
        consent.operation_id,
        one_shot=consent.one_shot,
        routine=consent.routine,
    ):
        raise ProjectError("Diagnostic model scope or budget changed.")
    # Preserve the original vault scope under the actual writer fence during
    # dormant reservation. Do not nest a second auth writer inside snapshot().
    principal = cloud_auth.resolve_session(browser.proof)
    async with gemini_connection.service_for_verified_principal(
        principal, browser_binding=browser.proof
    ) as service:

        @contextmanager
        def credential_scope_fence():
            with service._locked():
                service._check_live()
                matches = [
                    row
                    for row in _gemini_rows_locked(browser, service, forced=False)
                    if row.option.connection_id == selected.connection_id
                    and row.scope == selected.scope
                    and row.option.health == "available"
                ]
                if (
                    len(matches) != 1
                    or selected.catalog_current is None
                    or not selected.catalog_current()
                ):
                    raise ProjectError("Diagnostic credential scope or catalog changed.")
                yield

        return start_workspace(
            browser,
            _operation(
                browser,
                selected,
                budget,
                consent.operation_id,
                one_shot=consent.one_shot,
                routine=consent.routine,
            ),
            selected,
            budget,
            model_test_store=store,
            model_test_one_shot=consent.one_shot,
            model_test_routine=consent.routine,
            resource_fence=credential_scope_fence,
        )


@dataclass(frozen=True)
class DiagnosticClaim:
    """Private server authority for a confirmed original diagnostic only."""

    browser: BrowserAuthority
    selected: SelectedProvider
    budget: ExecutionBudget
    consent: ModelTestConsent


def _test_ceiling(budget: ExecutionBudget, *, one_shot: bool, routine: bool) -> Decimal:
    if routine:
        if one_shot or budget.cost_limit is None or not budget.cost_limit.is_finite():
            raise ProjectError("Invalid routine diagnostic budget.")
        return budget.cost_limit
    return ONE_SHOT_MAX_COST if one_shot else MAX_TEST_COST


def _require_test_cost(
    budget: ExecutionBudget, *, one_shot: bool = False, routine: bool = False
) -> None:
    ceiling = _test_ceiling(budget, one_shot=one_shot, routine=routine)
    if budget.cost_limit is None or not 0 < budget.cost_limit <= ceiling:
        raise ProjectError("Reviewed model test cost exceeds the execution ceiling.")


def _routine_schema(config: dict) -> bool:
    schemas = [config[key] for key in ("responseSchema", "responseJsonSchema") if key in config]
    if config.get("responseMimeType") != "application/json" or len(schemas) != 1:
        return False
    schema = schemas[0]
    if not isinstance(schema, dict) or str(schema.get("type")).lower() != "object":
        return False
    properties = schema.get("properties")
    return (
        isinstance(properties, dict)
        and set(properties) == {"answer"}
        and isinstance(properties["answer"], dict)
        and str(properties["answer"].get("type")).lower() == "string"
        and schema.get("required") == ["answer"]
    )


def validate_diagnostic_claim(
    db: sqlite3.Connection,
    policy: AdmissionPolicy,
    binding: InferenceBinding,
    wire: WireAdmission | None,
    job: WorkspaceJob,
) -> None:
    """Lock-held final diagnostic guard; generic workspace authority is insufficient."""
    claim = policy.diagnostic_claim
    if not isinstance(claim, DiagnosticClaim) or wire is None or wire.binding != binding:
        raise ProjectError("Diagnostic model dispatch is not enabled.")
    browser, selected, budget, consent = (
        claim.browser,
        claim.selected,
        claim.budget,
        claim.consent,
    )
    _require_test_cost(budget, one_shot=consent.one_shot, routine=consent.routine)
    ceiling = _test_ceiling(budget, one_shot=consent.one_shot, routine=consent.routine)
    if consent.one_shot:
        assert budget.cost_limit is not None
        _require_original_grant(
            db,
            job.operation.workspace_id,
            job.operation.operation_id,
            job.owner,
            job.job_id,
            job.attempt_id,
            job.marker,
            _units(budget.cost_limit),
        )
    selection = diagnostic_selection(browser, selected, routine=consent.routine)
    marker = json.loads(job.marker)
    op = job.operation
    expected_scope = semantic_digest(
        {
            "workspace": op.workspace_id,
            "operation_id": op.operation_id,
            "selection": selection,
            "budget": budget_commitment(budget),
            "prompt": _test_prompt(consent.routine),
            **({"one_shot": _ONE_SHOT_GRANT} if consent.one_shot else {}),
        }
    )
    expected_intent = semantic_digest(
        {
            "selection": selection,
            "budget": budget_commitment(budget),
            "prompt": _test_prompt(consent.routine),
            "consented": True,
            **({"one_shot": _ONE_SHOT_GRANT} if consent.one_shot else {}),
        }
    )
    if (
        op.kind != "test_model"
        or op.resource_id != selected.slot
        or op.operation_id != consent.operation_id
        or op.input_sha256 != expected_intent
        or marker.get("model_test") != selection
        or consent.consented is not True
        or consent.scope_commitment != expected_scope
        or consent.budget_commitment != budget_commitment(budget)
        or consent.browser_generation != browser.generation
        or policy.session_generation != browser.generation
        or browser.owner != job.owner
        or selected.scope.owner != browser.owner
        or selected.catalog_current is None
        or not selected.catalog_current()
        or selected.require_secondary_absent
        or selected.task is not None
        or selected.preference_pair != (selected.model, selected.effort)
        or budget != model_test_budget(selected, routine=consent.routine)
        or job.budget != budget.auxiliary_budget()
        or policy.cost_limit != budget.cost_limit
        or policy.cost_scope != "metered"
        or policy.call_limit != 1
        or policy.token_limit != budget.token_limit
        or policy.cumulative_input_limit is not None
        or (
            consent.slot,
            consent.connection_id,
            consent.model,
            consent.effort,
            consent.mode,
            consent.transport,
            consent.funding,
            consent.region,
            consent.selection_revision,
            consent.preference_revision,
        )
        != (
            selected.slot,
            selected.connection_id,
            selected.model,
            selected.effort,
            selected.reasoning_mode,
            selected.transport_mode,
            "google_project",
            selected.scope.location,
            selected.selection_revision,
            selected.preference_revision,
        )
        or (
            binding.owner,
            binding.project,
            binding.operation_id,
            binding.attempt_id,
            binding.connection_id,
            binding.family,
            binding.kind,
            binding.funding,
            binding.model,
            binding.effort,
            binding.reasoning_mode,
            binding.location,
            binding.inference_principal,
            binding.billing_project,
            binding.authorization_generation,
        )
        != (
            browser.owner,
            op.scope_key,
            op.operation_id,
            job.attempt_id,
            selected.connection_id,
            "vertex",
            "gemini",
            "google_project",
            selected.model,
            selected.effort,
            "standard",
            selected.scope.location,
            selected.scope.inference_principal,
            selected.scope.billing_project,
            selected.scope.authorization_generation,
        )
    ):
        raise ProjectError("Original diagnostic authority changed.")
    # The reviewed parser rejects duplicate JSON keys and unsupported billable
    # categories. The diagnostic narrows that contract to one exact text part.
    bounds = reviewed_vertex_bounds(wire)
    body = json.loads(wire.body)
    config = body["generationConfig"]
    if (
        set(body) != {"contents", "generationConfig"}
        or body["contents"]
        != [{"role": "user", "parts": [{"text": _test_prompt(consent.routine)}]}]
        or set(config)
        - {
            "maxOutputTokens",
            "thinkingConfig",
            "candidateCount",
            "responseModalities",
            "responseMimeType",
        }
        - ({"responseSchema", "responseJsonSchema"} if consent.routine else set())
        or (not consent.routine and config.get("responseMimeType") not in (None, "text/plain"))
        or (consent.routine and not _routine_schema(config))
        or wire.body_bytes > budget.limits.max_request_bytes
        or wire.output_limit != budget.limits.output_tokens
        or not isinstance(bounds.tariff, Tariff)
        or policy.input_bound != bounds.input_tokens
        or policy.output_bound != bounds.output_tokens
        or policy.tariff != ordinary_vertex_settlement_tariff(binding, bounds.tariff)
        or maximum_liability(policy.tariff, policy.input_bound, policy.output_bound) > ceiling
    ):
        raise ProjectError("Diagnostic wire or reviewed liability changed.")


async def execute_model_test(
    registration: ProviderRegistration,
    browser: BrowserAuthority,
    consent: ModelTestConsent,
    *,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> dict:
    """Exact-slot execution with durable admission and original receipt proof.

    The optional transport is a server-only injection for network-free tests.
    The ordinary registered workspace route remains unavailable to diagnostics.
    """
    from pydantic_ai.messages import ModelRequest, UserPromptPart

    from sigma.inference_vertex import dispatch_vertex
    from sigma.provider_inventory import reviewed_vertex_capability
    from sigma.provider_resolver import AttemptRequest, binding_for, reviewed_policy

    selected, budget = await _diagnostic_selection_and_budget(
        registration,
        browser,
        consent.slot,
        consent.operation_id,
        "admission",
        routine=consent.routine,
    )
    try:
        _require_test_cost(budget, one_shot=consent.one_shot, routine=consent.routine)
    except ProjectError as exc:
        _test_event(
            "admission",
            "cost_bound_unavailable",
            consent.operation_id,
            selected=selected,
            error=exc,
        )
        raise
    if consent.one_shot and not _one_shot_principal(cloud_auth.resolve_session(browser.proof)):
        _test_event(
            "admission", "one_shot_authority_unavailable", consent.operation_id, selected=selected
        )
        raise ProjectError("One-shot model test authorization unavailable.")
    if not registration._bounded_vertex_admission:
        _test_event("admission", "live_grant_unavailable", consent.operation_id, selected=selected)
        raise ProjectError("Reviewed model test live-grant authority unavailable.")
    try:
        job = await reserve_model_test(registration, browser, consent)
    except (ProjectError, ValueError, gemini_connection.GeminiConnectionError) as exc:
        _test_event(
            "admission",
            "reservation_unavailable",
            consent.operation_id,
            selected=selected,
            error=exc,
        )
        raise
    if isinstance(job, dict):
        # The workspace replay result contains private proof, not a public DTO.
        _test_event(
            "admission", "original_operation_replay", consent.operation_id, selected=selected
        )
        return model_test_status(browser, consent.operation_id)
    _test_event("admission", "reservation_created", consent.operation_id, selected=selected)
    observations: list[InferenceObservation] = []
    dispatch_entered = False
    try:
        # The reservation has already checked the vault. The actual Gemini
        # authority holds its own fresh dispatch fence; do not re-enter it
        # through the saved workspace resource fence during the claim.
        claim_job = replace(job, resource_fence=nullcontext)
        request = AttemptRequest(
            job.operation.scope_key,
            job.operation.scope_key,
            job.job_id,
            job.operation.operation_id,
            budget.call_limit,
            budget.token_limit,
            budget.cost_limit,
            budget.cost_scope,
            attempt_id=job.attempt_id,
            workspace_job=claim_job,
            slot=consent.slot,
        )
        binding = binding_for(browser, selected, request)
        diagnostic = DiagnosticClaim(browser, selected, budget, consent)

        def policy(wire, principal, prepared):
            if consent.one_shot and not _one_shot_principal(principal):
                raise ProjectError("One-shot model test authorization changed.")
            result = reviewed_policy(browser, request, wire, principal, vertex_evidence=prepared)
            return replace(
                result,
                project_relpath=job.operation.scope_key,
                job_kind="workspace",
                workspace_job=claim_job,
                diagnostic_claim=diagnostic,
            )

        @contextmanager
        def selection_fence(_service, _live):
            try:
                with selected.dispatch_fence(registration.store, browser.owner):
                    if selected.catalog_current is None or not selected.catalog_current():
                        raise ProjectError("Diagnostic model catalog changed.")
                    yield
            except ValueError as exc:
                raise ProjectError("Diagnostic model selection changed.") from exc

        authority = GeminiAttemptAuthority(
            browser,
            policy,
            entitlement_source=None,
            bounded_vertex_admission=True,
            project_fence=lambda: workspace_fence(browser, claim_job),
            selection_fence=selection_fence,
        )

        def observe(observation: InferenceObservation) -> None:
            observations.append(observation)
            http = observation.receipt.http_status
            _test_event(
                "dispatch",
                "response_observed" if http is not None else "response_unverified",
                consent.operation_id,
                selected=selected,
                physical_send="confirmed" if http is not None else "unknown",
                provider_http_status=http,
            )

        try:
            dispatch_entered = True
            _test_event(
                "dispatch",
                "dispatch_entered",
                consent.operation_id,
                selected=selected,
                physical_send="unknown",
            )
            answer = await dispatch_vertex(
                binding,
                capability=reviewed_vertex_capability(binding),
                messages=[ModelRequest(parts=[UserPromptPart(_test_prompt(consent.routine))])],
                schema=DiagnosticResponse if consent.routine else None,
                limits=budget.limits,
                authority=authority,
                transport=transport,
                on_observation=observe,
            )
            accepted = (
                isinstance(answer, DiagnosticResponse) and answer.answer == "OK"
                if consent.routine
                else answer == "OK"
            )
            status = "model_responded" if accepted else "response_not_accepted"
        except IncompleteInference:
            status = "incomplete"
        if len(observations) != 1 or observations[0].receipt.http_status != 200:
            raise ProjectError("Original model test response unavailable.")
        observation = observations[0]
        if (
            observation.binding != binding
            or observation.receipt.state != "terminal"
            or observation.terminal_reason != ("MAX_TOKENS" if status == "incomplete" else "STOP")
        ):
            raise ProjectError("Original model test response unavailable.")
        complete_workspace(
            browser,
            claim_job,
            lambda: {
                "proof": {
                    "version": 1,
                    "claim_id": observation.claim_id,
                    "wire_sha": observation.request_sha256,
                    "wire_bytes": observation.request_bytes,
                    "binding_digest": _digest(observation.binding),
                    "receipt_digest": _receipt_digest(observation.receipt),
                    "terminal_reason": observation.terminal_reason,
                    "exact_ok": status == "model_responded",
                }
            },
            observation,
        )
        return model_test_status(browser, consent.operation_id)
    except Exception as exc:  # noqa: BLE001 - Never return raw provider exceptions.
        http = observations[0].receipt.http_status if len(observations) == 1 else None
        _test_event(
            "dispatch" if dispatch_entered else "admission",
            "execution_failed",
            consent.operation_id,
            selected=selected,
            physical_send="confirmed"
            if http is not None
            else "unknown"
            if dispatch_entered
            else "none",
            provider_http_status=http,
            error=exc,
        )
        # Read-only original status distinguishes a committed unknown hold
        # from a pre-claim rejection. The winning operation is never replayed.
        return model_test_status(browser, consent.operation_id)
    finally:
        finish_workspace(job)


class ModelTestExecuteBody(BaseModel):
    """Public preview fields only; never accept credentials, payer IDs or a tariff."""

    model_config = ConfigDict(extra="forbid", strict=True)

    operation_id: str = Field(min_length=36, max_length=36)
    slot: Literal["primary", "secondary"]
    model: str = Field(min_length=1, max_length=256)
    effort: str = Field(min_length=1, max_length=64)
    mode: str = Field(min_length=1, max_length=64)
    transport: str = Field(min_length=1, max_length=64)
    funding: str = Field(min_length=1, max_length=64)
    region: str = Field(min_length=1, max_length=64)
    selection_revision: str = Field(min_length=1, max_length=256)
    preference_revision: str = Field(min_length=1, max_length=256)
    budget_commitment: str = Field(pattern=r"^[0-9a-f]{64}$")
    scope_commitment: str = Field(pattern=r"^[0-9a-f]{64}$")
    consented: bool
    one_shot: bool = False
    routine: bool = False


class NativeModelTestExecuteBody(BaseModel):
    """Explicit approved subscription action; no client-supplied bound or payer."""

    model_config = ConfigDict(extra="forbid", strict=True)

    operation_id: str = Field(min_length=36, max_length=36)
    slot: Literal["primary", "secondary"]
    model: str = Field(min_length=1, max_length=256)
    effort: str = Field(min_length=1, max_length=64)
    mode: Literal["standard"]
    transport: Literal["chatgpt"]
    funding: Literal["personal", "sponsored"]
    budget_kind: Literal["native_subscription_allowance"]
    region: None
    selection_revision: str = Field(min_length=1, max_length=256)
    preference_revision: str = Field(min_length=1, max_length=256)
    budget_commitment: str = Field(pattern=r"^[0-9a-f]{64}$")
    scope_commitment: str = Field(pattern=r"^[0-9a-f]{64}$")
    consented: bool
    one_shot: bool


async def _execute_consent(
    registration: ProviderRegistration, browser: BrowserAuthority, body: ModelTestExecuteBody
) -> tuple[ModelTestConsent, ExecutionBudget]:
    if body.consented is not True or (body.routine and body.one_shot):
        raise ProjectError("Explicit model test consent required.")
    selected, budget = await _diagnostic_selection_and_budget(
        registration, browser, body.slot, body.operation_id, "consent", routine=body.routine
    )
    expected = {
        "operation_id": body.operation_id,
        "slot": selected.slot,
        "model": selected.model,
        "effort": selected.effort,
        "mode": selected.reasoning_mode,
        "transport": selected.transport_mode,
        "funding": "google_project",
        "region": selected.scope.location,
        "selection_revision": selected.selection_revision,
        "preference_revision": selected.preference_revision,
        "budget_commitment": budget_commitment(budget),
        "scope_commitment": scope_commitment(
            browser,
            selected,
            budget,
            body.operation_id,
            one_shot=body.one_shot,
            routine=body.routine,
        ),
        "consented": True,
        "one_shot": body.one_shot,
        "routine": body.routine,
    }
    if body.model_dump() != expected:
        _test_event("consent", "consent_changed", body.operation_id, selected=selected)
        raise ProjectError("Original diagnostic consent changed.")
    _test_event("consent", "consent_verified", body.operation_id, selected=selected)
    return (
        ModelTestConsent(
            **body.model_dump(),
            connection_id=selected.connection_id,
            browser_generation=browser.generation,
        ),
        budget,
    )


async def _diagnose_gemini_access(
    registration: ProviderRegistration, browser: BrowserAuthority, selected: SelectedProvider
) -> dict[str, str]:
    """Refresh the saved Google grant and verify live project permission without inference."""
    if (
        selected.kind != "gemini"
        or selected.family != "vertex"
        or selected.transport_mode != "gemini"
        or selected.scope.location != "global"
    ):
        raise ProjectError("Gemini connection unavailable.")
    principal = cloud_auth.resolve_session(browser.proof)
    if principal is None:
        raise ProjectError("Verified diagnostic identity unavailable.")
    async with gemini_connection.service_for_verified_principal(
        principal, browser_binding=browser.proof
    ) as service:
        access = await service.access(selected.connection_id)
        if (
            access.connection_id,
            access.account_subject,
            access.project_id,
            access.location,
            access.credential_generation,
        ) != (
            selected.connection_id,
            selected.scope.inference_principal,
            selected.scope.billing_project,
            selected.scope.location,
            selected.scope.authorization_generation,
        ):
            raise ProjectError("Diagnostic model scope changed.")
        try:
            validation = await service._validate_project(access.access_token, access.project_id)
        except gemini_connection.GeminiConnectionError as exc:
            validation = {
                "iam": "denied" if exc.code == "project_denied" else "unverified",
                "vertex_api": "disabled" if exc.code == "vertex_disabled" else "unknown",
                "billing": "disabled" if exc.code == "billing_disabled" else "unknown",
            }
        with (
            service.dispatch_fence(access),
            role_fence(browser),
            selected.dispatch_fence(registration.store, browser.owner),
        ):
            if selected.catalog_current is None or not selected.catalog_current():
                raise ProjectError("Diagnostic model catalog changed.")
    return {key: validation[key] for key in ("iam", "vertex_api", "billing")}


async def diagnose_model_test(
    registration: ProviderRegistration, browser: BrowserAuthority, slot: PMTSlot, operation_id: str
) -> dict:
    """Verify exact saved scope and live IAM metadata, never generate or reserve."""
    selected, budget = await _diagnostic_selection_and_budget(
        registration, browser, slot, operation_id, "metadata"
    )
    validation = await _diagnose_gemini_access(registration, browser, selected)
    return {
        "status": (
            "cost_bound_unavailable"
            if budget.cost_limit is None or budget.cost_limit > MAX_TEST_COST
            else "dispatch_disabled"
        ),
        "operation_id": operation_id,
        "slot": slot,
        "provider": "gemini",
        "model": selected.model,
        "effort": selected.effort,
        "region": selected.scope.location,
        "funding": "google_project",
        "project_access": validation,
        "generation_verified": False,
        "physical_receipt_verified": False,
        "execution_available": False,
        "maximum_reviewed_liability_usd": str(budget.cost_limit),
        "maximum_test_liability_usd": str(MAX_TEST_COST),
        "original_status": "not_dispatched",
    }


def model_test_router(registration: ProviderRegistration) -> APIRouter:
    """Authenticated preview, explicit execution and original status."""
    router = APIRouter(prefix="/api/ai/providers/model-test")
    headers = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}

    def browser_for(request: Request) -> BrowserAuthority:
        session = _verified(request)
        browser = BrowserAuthority.verify(cloud_auth._raw_session(request, cloud_auth.config()))
        if (browser.owner, browser.generation) != (session.owner, session.generation):
            raise HTTPException(401, "Verified session required.")
        verified_workspace(browser)
        return browser

    @router.post("/preview")
    async def preview(request: Request, slot: str, operation_id: str, routine: bool = False):
        try:
            browser = browser_for(request)
            if slot not in ("primary", "secondary"):
                raise ProjectError("Invalid model test slot.")
            result = await model_test_preview(
                registration, browser, cast("PMTSlot", slot), operation_id, routine=routine
            )
        except HTTPException as exc:
            _test_event(
                "preview",
                "request_denied",
                operation_id,
                slot,
                error=exc,
                route_http_status=exc.status_code,
            )
            raise
        except SponsoredModelTestUnavailable as exc:
            _test_event(
                "preview",
                "sponsored_test_unavailable",
                operation_id,
                slot,
                error=exc,
                route_http_status=409,
            )
            return JSONResponse(
                {"status": "sponsored_test_unavailable"}, status_code=409, headers=headers
            )
        except (ProjectError, ValueError, gemini_connection.GeminiConnectionError) as exc:
            _test_event(
                "preview",
                "preview_unavailable",
                operation_id,
                slot,
                error=exc,
                route_http_status=404,
            )
            raise HTTPException(404, "Model test preview unavailable.") from None
        return JSONResponse(result, headers=headers)

    @router.post("/check")
    async def check(request: Request, slot: str, operation_id: str):
        """Repeatable live metadata check, independent of the generation journal or grant."""
        try:
            browser = browser_for(request)
            if (
                slot not in ("primary", "secondary")
                or str(UUID(operation_id)) != operation_id
                or UUID(operation_id).version != 4
            ):
                raise ProjectError("Invalid connection check.")
            selected = await _logged_explicit_selection(
                registration, browser, cast("PMTSlot", slot), operation_id, "metadata"
            )
            access = await _diagnose_gemini_access(registration, browser, selected)
        except (ProjectError, ValueError, gemini_connection.GeminiConnectionError) as exc:
            _test_event("metadata", "check_unavailable", operation_id, slot, error=exc)
            raise HTTPException(404, "Saved Gemini connection unavailable.") from None
        _test_event("metadata", "check_complete", operation_id, selected=selected)
        return JSONResponse(
            {
                "operation_id": operation_id,
                "slot": slot,
                "transport": "gemini",
                "funding": "google_project",
                "model": selected.model,
                "effort": selected.effort,
                "mode": selected.reasoning_mode,
                "selection_revision": selected.selection_revision,
                "preference_revision": selected.preference_revision,
                "project_access": access,
                "generation_verified": False,
            },
            headers=headers,
        )

    @router.post("/execute")
    async def execute(request: Request):
        try:
            browser = browser_for(request)
        except HTTPException as exc:
            _test_event("consent", "request_denied", error=exc, route_http_status=exc.status_code)
            raise
        except (ProjectError, ValueError) as exc:
            _test_event("consent", "session_unavailable", error=exc, route_http_status=401)
            raise HTTPException(401, "Verified session required.") from None
        try:
            # Manual validation prevents a framework validation response from
            # reflecting arbitrary supplied data, including accidental secrets.
            raw = await request.json()
            body = (
                NativeModelTestExecuteBody.model_validate(raw)
                if isinstance(raw, dict)
                and raw.get("budget_kind") == "native_subscription_allowance"
                else ModelTestExecuteBody.model_validate(raw)
            )
        except ValueError as exc:
            _test_event("consent", "invalid_consent", error=exc, route_http_status=422)
            return JSONResponse({"status": "invalid_consent"}, status_code=422, headers=headers)
        if isinstance(body, NativeModelTestExecuteBody):
            from sigma.provider_native_model_test import execute_native_personal

            try:
                result = await execute_native_personal(registration, browser, body)
            except (ProjectError, ValueError, gemini_connection.GeminiConnectionError) as exc:
                _test_event(
                    "execute",
                    "native_execution_unavailable",
                    body.operation_id,
                    body.slot,
                    physical_send="unknown",
                    error=exc,
                    route_http_status=409,
                )
                return JSONResponse(
                    {"status": "execution_unavailable"}, status_code=409, headers=headers
                )
            return JSONResponse(result, headers=headers)
        try:
            consent, budget = await _execute_consent(registration, browser, body)
        except (ProjectError, ValueError, gemini_connection.GeminiConnectionError) as exc:
            _test_event(
                "consent",
                "consent_unavailable",
                body.operation_id,
                body.slot,
                error=exc,
                route_http_status=409,
            )
            return JSONResponse({"status": "consent_unavailable"}, status_code=409, headers=headers)
        ceiling = _test_ceiling(budget, one_shot=consent.one_shot, routine=consent.routine)
        if consent.one_shot and not _one_shot_principal(cloud_auth.resolve_session(browser.proof)):
            _test_event(
                "admission",
                "one_shot_authority_unavailable",
                consent.operation_id,
                consent.slot,
                route_http_status=409,
            )
            return JSONResponse({"status": "consent_unavailable"}, status_code=409, headers=headers)
        if budget.cost_limit is None or not 0 < budget.cost_limit <= ceiling:
            _test_event(
                "admission",
                "cost_bound_unavailable",
                consent.operation_id,
                consent.slot,
                route_http_status=409,
            )
            return JSONResponse(
                {
                    "status": "cost_bound_unavailable",
                    "slot": consent.slot,
                    "http_status": None,
                    "physical_receipt_verified": False,
                    "execution_available": False,
                    "maximum_reviewed_liability_usd": str(budget.cost_limit),
                    "maximum_test_liability_usd": str(ceiling),
                    "one_shot": consent.one_shot,
                },
                status_code=409,
                headers=headers,
            )
        try:
            result = await execute_model_test(registration, browser, consent)
        except (ProjectError, ValueError, gemini_connection.GeminiConnectionError) as exc:
            _test_event(
                "execute",
                "execution_unavailable",
                consent.operation_id,
                consent.slot,
                physical_send="unknown",
                error=exc,
            )
            # A duplicate pending operation may already own the original
            # claim. Never mint a replacement ID or repeat the physical call.
            try:
                result = model_test_status(browser, consent.operation_id)
            except (ProjectError, ValueError) as exc:
                status = "execution_unavailable"
                if consent.one_shot and _one_shot_lost(browser, consent.operation_id):
                    status = "one_shot_used"
                _test_event(
                    "execute",
                    status,
                    consent.operation_id,
                    consent.slot,
                    physical_send="unknown",
                    send_scope="original_operation",
                    error=exc,
                    route_http_status=409,
                )
                return JSONResponse({"status": status}, status_code=409, headers=headers)
        return JSONResponse(result, headers=headers)

    def cli_handoff(request: Request, state: str):
        cfg = cloud_auth.config()
        if (
            not cfg.enabled
            or not cfg.local
            or request.client is None
            or request.client.host not in {"127.0.0.1", "::1", "localhost"}
        ):
            raise HTTPException(404, "Local diagnostic unavailable.")
        browser = browser_for(request)
        data = local_model_test_cli.pending(state)
        if data["window"] != cloud_auth._window_id(request):
            raise ProjectError("Diagnostic window changed.")
        confirmation = semantic_digest((state, browser.owner, browser.generation))
        return browser, data, confirmation

    cli_headers = {
        **headers,
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": (
            "default-src 'none'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
        ),
    }

    @router.get("/cli-diagnose")
    def cli_confirm(request: Request, state: str):
        try:
            _browser, data, confirmation = cli_handoff(request, state)
            principal = cloud_auth.current_principal()
            if principal is None:
                raise ProjectError("Verified diagnostic identity unavailable.")
            params = {"state": state, "confirmation": confirmation}
            if data["window"] is not None:
                params["sigma_window"] = data["window"]
            action = escape("?" + urlencode(params), quote=True)
            account = escape(principal.email)
            slot = escape(data["slot"])
            purpose = (
                f"Read previous status for the {slot} model."
                if data["status_only"]
                else f"Diagnose the saved {slot} model (metadata only)."
            )
        except (ProjectError, OSError, ValueError, KeyError, TypeError):
            raise HTTPException(404, "Local diagnostic unavailable.") from None
        return HTMLResponse(
            "<!doctype html><meta charset='utf-8'><title>SIGMA model diagnosis</title>"
            f"<h1>Confirm SIGMA account</h1><p>Signed in as {account}.</p>"
            f"<p>{purpose} No model generation.</p>"
            f"<form method='post' action='{action}'><button>Diagnose</button></form>",
            headers=cli_headers,
        )

    @router.post("/cli-diagnose")
    async def cli_diagnose(request: Request, state: str, confirmation: str):
        try:
            browser, data, expected = cli_handoff(request, state)
            if confirmation != expected:
                raise ProjectError("Diagnostic confirmation changed.")
            local_model_test_cli.claim(state)
            if data["status_only"]:
                result = model_test_status(browser, data["operation_id"])
                if result["slot"] != data["slot"]:
                    raise ProjectError("Original diagnostic slot changed.")
                result = {**result, "operation_id": data["operation_id"]}
            else:
                result = await diagnose_model_test(
                    registration, browser, data["slot"], data["operation_id"]
                )
            local_model_test_cli.publish(state, result)
        except (
            ProjectError,
            OSError,
            ValueError,
            KeyError,
            TypeError,
            gemini_connection.GeminiConnectionError,
        ):
            raise HTTPException(404, "Local diagnostic unavailable.") from None
        return HTMLResponse(
            "<!doctype html><meta charset='utf-8'><title>SIGMA model diagnosis</title>"
            "<p>Diagnostic complete. Return to your terminal.</p>",
            headers=cli_headers,
        )

    @router.get("/status/{operation_id}")
    def status(request: Request, operation_id: str):
        try:
            result = model_test_status(browser_for(request), operation_id)
        except HTTPException as exc:
            _test_event(
                "status",
                "request_denied",
                operation_id,
                physical_send="unknown",
                send_scope="original_operation",
                error=exc,
                route_http_status=exc.status_code,
            )
            raise
        except (ProjectError, ValueError) as exc:
            _test_event(
                "status",
                "original_status_unavailable",
                operation_id,
                physical_send="unknown",
                send_scope="original_operation",
                error=exc,
                route_http_status=404,
            )
            raise HTTPException(404, "Original model test unavailable or access denied.") from None
        return JSONResponse(result, headers=headers)

    return router
