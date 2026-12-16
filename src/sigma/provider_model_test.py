"""Consent and dormant status contract for an exact-slot Vertex model test.

Physical dispatch stays disabled pending reviewed exact input-count evidence.
An ordinary workspace/chat operation must not acquire this diagnostic reservation.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, cast
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from sigma import cloud_auth, cloud_research, gemini_connection
from sigma.inference_adapter import Limits
from sigma.projects import ProjectError
from sigma.provider_accounting import maximum_liability
from sigma.provider_admission import _units
from sigma.provider_inventory import _gemini_rows_locked
from sigma.provider_lifecycle import BrowserAuthority, role_fence
from sigma.provider_registration import ExecutionBudget
from sigma.provider_router import VerifiedSession, _verified, read_selection
from sigma.provider_vertex_models import VERTEX_MODELS
from sigma.provider_workspace_operations import (
    WorkspaceJob,
    WorkspaceOperation,
    semantic_digest,
    start_workspace,
    verified_workspace,
)

if TYPE_CHECKING:
    from sigma.provider_pmt import PMTSlot
    from sigma.provider_registration import ProviderRegistration
    from sigma.provider_router import SelectedProvider
    from sigma.provider_settings import ProviderSettings

PROMPT = "Reply with exactly OK."
LIMITS = Limits(30, 4096, 65536, 512)
MAX_TEST_COST = Decimal("0.01")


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


def diagnostic_selection(browser: BrowserAuthority, selected: SelectedProvider) -> dict:
    return {
        "version": 2,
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


def model_test_budget(selected: SelectedProvider) -> ExecutionBudget:
    """Bound the whole reviewed physical envelope, not just the visible answer.

    Native subscription transport currently has no approved bound in the
    managed local composition. Do not disguise allowance estimates as caps.
    Vertex reserves full reviewed input capacity, including reasoning output.
    """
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
            or LIMITS.output_tokens > model.output_tokens
        ):
            raise ProjectError("Model test has no reviewed Vertex bounds.")
        incoming, tariff = model.input_tokens, model.tariff
    else:
        raise ProjectError("Model test transport is unavailable.")
    liability = _units(maximum_liability(tariff, incoming, LIMITS.output_tokens))
    return ExecutionBudget(
        1,
        incoming + LIMITS.output_tokens,
        Decimal(liability) / cloud_research.USD_UNITS,
        "metered",
        LIMITS,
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
            "selection": diagnostic_selection(browser, selected),
            "budget": budget_commitment(budget),
            "prompt": PROMPT,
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


async def model_test_preview(
    registration: ProviderRegistration, browser: BrowserAuthority, slot: PMTSlot, operation_id: str
) -> dict:
    """Show the actual conservative envelope, never imply a successful call."""
    selected = await _explicit_selection(registration, browser, slot)
    budget = model_test_budget(selected)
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
        "scope_commitment": scope_commitment(browser, selected, budget, operation_id),
        "maximum_reviewed_liability_usd": str(budget.cost_limit),
        "maximum_test_liability_usd": str(MAX_TEST_COST),
        "total_token_bound": budget.token_limit,
        "output_token_bound": budget.limits.output_tokens,
        "execution_available": False,
        "status": (
            "cost_bound_unavailable"
            if budget.cost_limit is None or budget.cost_limit > MAX_TEST_COST
            else "dispatch_disabled"
        ),
        "message": "No model call was made. Physical diagnostic execution is disabled.",
    }


def model_test_status(browser: BrowserAuthority, operation_id: str) -> dict:
    """Read only a dormant original diagnostic intent; never consult selection.

    Physical receipt projection is deliberately unavailable until physical
    diagnostic dispatch is reviewed. Unexpected physical rows fail closed.
    """
    workspace = verified_workspace(browser)
    unavailable = ProjectError("Original model test unavailable or access denied.")
    try:
        if str(UUID(operation_id)) != operation_id or UUID(operation_id).version != 4:
            raise unavailable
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
                    or selection["version"] not in (1, 2)
                    or row["call_limit"] != 1
                    or row["result"] is not None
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
                if db.execute(
                    "SELECT 1 FROM calls WHERE session_id=? OR call_id=?",
                    (row["job_id"], row["attempt_id"]),
                ).fetchone():
                    raise unavailable
                if (
                    "provider_attempts_v1" in tables
                    and db.execute(
                        "SELECT 1 FROM provider_attempts_v1 WHERE job_id=? OR attempt_id=?",
                        (row["job_id"], row["attempt_id"]),
                    ).fetchone()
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
                return {
                    "status": "dispatch_disabled",
                    "slot": operation.resource_id,
                    "http_status": None,
                    "physical_receipt_verified": False,
                    "execution_available": False,
                }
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


def _operation(
    browser: BrowserAuthority,
    selected: SelectedProvider,
    budget: ExecutionBudget,
    operation_id: str,
) -> WorkspaceOperation:
    return WorkspaceOperation(
        verified_workspace(browser).workspace_id,
        "test_model",
        operation_id,
        selected.slot,
        semantic_digest(
            {
                "selection": diagnostic_selection(browser, selected),
                "budget": budget_commitment(budget),
                "prompt": PROMPT,
                "consented": True,
            }
        ),
    )


def validate_reservation(
    browser: BrowserAuthority,
    operation: WorkspaceOperation,
    selected: SelectedProvider,
    budget: ExecutionBudget,
    store: ProviderSettings | None,
) -> None:
    if (
        store is None
        or not store.explicit_only
        or selected.scope.owner != browser.owner
        or selected.catalog_current is None
        or not selected.catalog_current()
        or selected.require_secondary_absent
        or selected.task is not None
        or selected.preference_pair != (selected.model, selected.effort)
        or selected.slot != operation.resource_id
        or budget != model_test_budget(selected)
        or operation != _operation(browser, selected, budget, operation.operation_id)
    ):
        raise ProjectError("Model test authority changed.")


async def reserve_model_test(
    registration: ProviderRegistration, browser: BrowserAuthority, consent: ModelTestConsent
) -> WorkspaceJob | dict:
    """Reserve an internal dormant intent only. No physical send.

    No execution endpoint calls this function while the cost gate is blocked.
    The future consent POST must retain operation_id on duplicate clicks/timeouts.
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
    budget = model_test_budget(selected)
    if consent.budget_commitment != budget_commitment(
        budget
    ) or consent.scope_commitment != scope_commitment(
        browser, selected, budget, consent.operation_id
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
            _operation(browser, selected, budget, consent.operation_id),
            selected,
            budget,
            model_test_store=store,
            resource_fence=credential_scope_fence,
        )


def model_test_router(registration: ProviderRegistration) -> APIRouter:
    """Only metadata preview and original dormant status; no execution POST."""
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
    async def preview(request: Request, slot: str, operation_id: str):
        try:
            browser = browser_for(request)
            if slot not in ("primary", "secondary"):
                raise ProjectError("Invalid model test slot.")
            result = await model_test_preview(
                registration, browser, cast("PMTSlot", slot), operation_id
            )
        except (ProjectError, ValueError, gemini_connection.GeminiConnectionError):
            raise HTTPException(404, "Model test preview unavailable.") from None
        return JSONResponse(result, headers=headers)

    @router.get("/status/{operation_id}")
    def status(request: Request, operation_id: str):
        try:
            result = model_test_status(browser_for(request), operation_id)
        except (ProjectError, ValueError):
            raise HTTPException(404, "Original model test unavailable or access denied.") from None
        return JSONResponse(result, headers=headers)

    return router
