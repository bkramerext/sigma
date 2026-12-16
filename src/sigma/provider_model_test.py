"""Server-only Phase A authority for an explicitly consented one-shot model test.

No route is mounted and no physical claim is enabled in Phase A. An ordinary
workspace/chat operation must not acquire this diagnostic reservation.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import TYPE_CHECKING

from sigma import cloud_research
from sigma.inference_adapter import Limits
from sigma.projects import ProjectError
from sigma.provider_accounting import maximum_liability
from sigma.provider_admission import _units
from sigma.provider_registration import ExecutionBudget
from sigma.provider_router import VerifiedSession, read_selection
from sigma.provider_vertex_models import VERTEX_MODELS
from sigma.provider_workspace_operations import (
    WorkspaceJob,
    WorkspaceOperation,
    semantic_digest,
    start_workspace,
    verified_workspace,
)

if TYPE_CHECKING:
    from sigma.provider_lifecycle import BrowserAuthority
    from sigma.provider_pmt import PMTSlot
    from sigma.provider_registration import ProviderRegistration
    from sigma.provider_router import SelectedProvider
    from sigma.provider_settings import ProviderSettings

PROMPT = "Reply with exactly OK."
LIMITS = Limits(30, 4096, 65536, 512)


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
    browser_generation: str
    funding: str
    region: str
    consented: bool


def diagnostic_selection(browser: BrowserAuthority, selected: SelectedProvider) -> dict:
    return {
        "version": 1,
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
    """Reserve only the original explicitly confirmed Vertex pair. No physical send.

    The future POST must retain operation_id on duplicate clicks/timeouts;
    original result/status reads are a separate Phase B contract.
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
    # The explicit saved row already exists; read_selection cannot initialize a
    # default provider, and this path never calls managed_launch_selection.
    fence = (
        registration._managed_snapshot_fence(browser)
        if registration.managed_local_candidate
        else registration.snapshot_fence(browser)
    )
    try:
        selected = await read_selection(
            store, fence, VerifiedSession(browser.owner, browser.generation), slot=consent.slot
        )
    except ValueError as exc:
        raise ProjectError("Diagnostic model selection unavailable.") from exc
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
    if consent.budget_commitment != budget_commitment(budget):
        raise ProjectError("Diagnostic model budget changed.")
    return start_workspace(
        browser,
        _operation(browser, selected, budget, consent.operation_id),
        selected,
        budget,
        model_test_store=store,
    )
