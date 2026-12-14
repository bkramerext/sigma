"""Server-owned ordinary job ceilings; no per-project provisioning or send.

The existing domain lifecycles still verify immutable job identity and the
admission ledger still authorizes each physical claim. This policy neither
reserves usage nor interprets a prior catalog row as execution permission.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from decimal import Decimal, localcontext
from typing import Literal

from sigma import (
    chat,
    cloud_research,
    global_research_settings,
    paper_editorial_revision,
    papers,
    projects,
    research_sessions,
)
from sigma.inference_adapter import Limits
from sigma.provider_admission import FencedQuota, ProviderLimitError, _read_frozen_input_policy
from sigma.provider_job_lifecycle import FundedResearchJobs, require_cumulative_input_limit
from sigma.provider_lifecycle import BrowserAuthority, locked_job_quota, role_fence
from sigma.provider_pricing import research_headroom_upper_bound
from sigma.provider_project_fence import execution_locator
from sigma.provider_registration import ExecutionBudget, ProviderRegistration
from sigma.provider_router import SelectedProvider
from sigma.provider_workspace_operations import WorkspaceOperation, verified_workspace

_ONE_CALL = frozenset({"proposal", "score", "eli5", "preview", "research_qa", "text_conversion"})
# User Settings allows up to 1200 turns. The domain still enforces the actual
# chosen per-strategy turns, strategy subset, supervisor and time limit.
_MAX_TURNS = 1200


def _limits(operation: str) -> Limits:
    # These are hard transport ceilings, not new user-facing defaults. Keep
    # them stable across resume; domains apply their own narrower output,
    # request and deadline limits. Paper calls use the existing 12k ceiling.
    if operation == "workspace":
        return Limits(
            chat.TIMEOUT_SECONDS, 4_000_000, chat.MAX_RESPONSE_BYTES, chat.MAX_OUTPUT_TOKENS
        )
    if operation == "research":
        return Limits(600, 4_000_000, research_sessions.MAX_RESEARCH_RESPONSE_BYTES, 20_000)
    return Limits(600, 4_000_000, papers.MAX_CHATGPT_STREAM_BYTES, 20_000)


def _fresh_budget(
    operation: str, calls: int, quota: FencedQuota, settings: dict, limits: Limits
) -> ExecutionBudget:
    if type(calls) is not int or calls < 1:
        raise projects.ProjectError("Invalid ordinary execution call ceiling.")
    # The envelope includes every reviewed payer, so later explicit provider
    # selection need not mutate the original cumulative job cap. Unknown
    # subscription dollars are excluded only when no user dollar cap is set.
    per_call_tokens, per_call_cost = research_headroom_upper_bound(limits, vertex_enabled=True)
    tokens = calls * per_call_tokens
    if not quota.unlimited_admin:
        tokens = min(tokens, quota.user_token_budget)
    user_input = (
        settings.get("maximum_input_tokens_per_session") if operation == "research" else None
    )
    if user_input is not None:
        if type(user_input) is not int or not 0 < user_input <= 2**63 - 1:
            raise projects.ProjectError("Invalid ordinary cumulative input cap.")
        # Preserve the existing combined envelope until the separate cap
        # is verified end to end on all registered research routes.
        tokens = min(tokens, user_input)
    user_cost = settings.get("maximum_estimated_cost_usd")
    scope: Literal["metered", "all_provider"] = "metered" if user_cost is None else "all_provider"
    with localcontext() as context:
        context.prec = 80
        cost = per_call_cost * calls
        if user_cost is not None:
            cost = min(cost, Decimal(str(user_cost)))
        # Store the same representable nano-dollar ceiling for both research
        # and auxiliary jobs; never round a user ceiling upward.
        cost = Decimal(cloud_research._ceiling_units(cost)) / cloud_research.USD_UNITS
    if tokens < 1 or cost <= 0:
        raise projects.ProjectError("Ordinary execution funding is unavailable.")
    return ExecutionBudget(calls, tokens, cost, scope, limits, cumulative_input_limit=user_input)


def _restore_cap(
    row, limits: Limits, *, cumulative_input_limit: int | None = None
) -> ExecutionBudget:
    if row is None:
        raise projects.ProjectError("Original registered budget is unavailable.")
    calls, tokens, scope, units = tuple(row)
    if (
        type(calls) is not int
        or calls < 1
        or type(tokens) is not int
        or tokens < 1
        or scope not in ("metered", "all_provider")
        or type(units) is not int
        or units <= 0
    ):
        raise projects.ProjectError("Original registered budget requires reconciliation.")
    with localcontext() as context:
        context.prec = 80
        cost = Decimal(units) / cloud_research.USD_UNITS
    return ExecutionBudget(
        calls, tokens, cost, scope, limits, cumulative_input_limit=cumulative_input_limit
    )


def _table(db, name: str) -> bool:
    return (
        db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
        is not None
    )


def _saved_input_cap(db, workspace_id: str, job_id: str) -> int | None:
    try:
        return _read_frozen_input_policy(db, workspace_id, job_id)[1]
    except cloud_research.CloudResearchUnavailable as exc:
        raise projects.ProjectError(
            "Original cumulative input cap requires reconciliation."
        ) from exc


def _existing_research(db, browser, workspace_id, identity, limits):
    if not _table(db, "admitted_research_jobs_v1") or not _table(db, "provider_job_caps_v1"):
        raise projects.ProjectError("Original registered research budget is unavailable.")
    if FundedResearchJobs._check_job(db, identity, browser.owner, workspace_id) is None:
        raise projects.ProjectError("Original registered research job is unavailable.")
    return _restore_cap(
        db.execute(
            "SELECT call_limit,token_limit,cost_scope,cost_limit_units FROM provider_job_caps_v1 "
            "WHERE workspace_id=? AND job_id=?",
            (workspace_id, identity[0]),
        ).fetchone(),
        limits,
        cumulative_input_limit=_saved_input_cap(db, workspace_id, identity[0]),
    )


def _existing_paper(db, browser, workspace_id, project_id, locator, operation_id, limits):
    if not _table(db, "admitted_auxiliary_jobs_v1"):
        return None
    marker = db.execute(
        "SELECT a.job_id,a.owner,a.locator,j.workspace_id,j.project_id,j.project_relpath,"
        "j.job_kind,j.session_slot,j.idempotency_key "
        "FROM admitted_auxiliary_jobs_v1 a LEFT JOIN jobs j ON a.job_id=j.session_id "
        "WHERE a.workspace_id=? AND a.project_id=? AND a.kind='paper' AND a.operation_id=?",
        (workspace_id, project_id, operation_id),
    ).fetchone()
    if marker is None:
        return None
    key = hashlib.sha256(
        repr((workspace_id, project_id, "paper", operation_id)).encode()
    ).hexdigest()
    if tuple(marker)[1:] != (
        browser.owner,
        locator,
        workspace_id,
        project_id,
        locator,
        "auxiliary",
        0,
        key,
    ):
        raise projects.ProjectError("Original registered paper budget identity changed.")
    if not _table(db, "admitted_auxiliary_budget_v1"):
        raise projects.ProjectError("Original registered paper budget is unavailable.")
    return _restore_cap(
        db.execute(
            "SELECT call_limit,token_limit,cost_scope,cost_limit_units "
            "FROM admitted_auxiliary_budget_v1 WHERE job_id=?",
            (marker["job_id"],),
        ).fetchone(),
        limits,
    )


def _check_allowance(db, quota: FencedQuota, selected: SelectedProvider) -> None:
    workspace_id = quota.workspace.workspace_id
    if not quota.unlimited_admin and (
        cloud_research._user_call_tokens(db, workspace_id) >= quota.user_token_budget
    ):
        raise ProviderLimitError(
            selected.kind, "user_token_cap", "Per-user token allowance exhausted."
        )
    if selected.kind != "chatgpt_sponsored":
        return
    if quota.global_cap_units is None or quota.user_cap_units is None:
        raise projects.ProjectError("Sponsored provider allowance is unavailable.")
    if (
        not quota.global_cap_exempt
        and cloud_research._global_call_amount_units_for_window(
            db, quota.global_window_start, include_exempt=quota.include_exempt
        )
        >= quota.global_cap_units
    ) or (
        not quota.unlimited_admin
        and cloud_research._user_call_amount_units(db, workspace_id) >= quota.user_cap_units
    ):
        raise ProviderLimitError(
            selected.kind, "sponsored_allowance", "Sponsored provider allowance exhausted."
        )


class OrdinaryExecutionBudgetPolicy:
    """Compose with the existing verified registration and current user settings."""

    def __init__(self, registration: ProviderRegistration) -> None:
        self.registration = registration

    async def __call__(
        self,
        browser: BrowserAuthority,
        project_id: str,
        path: str,
        operation: str,
        operation_id: str,
    ) -> ExecutionBudget:
        view = projects.inspect_project(path)
        if operation not in _ONE_CALL | {"start", "resume", "research", "paper", "agentic"}:
            raise projects.ProjectError("Unsupported ordinary execution operation.")
        if not operation_id or view.project.id != project_id:
            raise projects.ProjectError("Registered operation identity changed.")
        locator = execution_locator(browser, path)
        kind = "research" if operation in ("start", "resume", "research") else operation
        if kind == "research":
            selected = await self.registration.research_selection(browser, project_id, path)
        elif kind == "paper" and self.registration.managed_local_candidate:
            selected = await self.registration.managed_launch_selection(browser)
        else:
            selected = await self.registration._resolver(browser).selection(project_id, path)
        funding = self.registration.funding_for(selected)
        settings = global_research_settings.load()
        limits = _limits(kind)
        identity = None
        record = {}
        if operation == "resume":
            record = research_sessions._read(path, operation_id)
            identity = FundedResearchJobs._identity_for(browser, path, record)
            if identity[0] != operation_id or identity[1] != project_id or identity[3] != locator:
                raise projects.ProjectError("Original registered research identity changed.")
        if kind == "research":
            # This pre-admission callable has no frozen session settings yet.
            # Bound the ledger envelope using the supported domain maximum;
            # the session scheduler independently enforces exact requested
            # turns, selected strategies, supervision and deadline.
            calls = max(
                settings["model_calls"],
                (3 * len(view.project.strategies) + 1) * _MAX_TURNS + 1,
            )
            output = (
                record.get("output_token_limit")
                if identity is not None
                else settings["output_tokens_per_call"]
            )
            if type(output) is not int or not 256 <= output <= 20_000:
                raise projects.ProjectError("Research output bound is unavailable.")
            limits = replace(limits, output_tokens=output)
        elif kind == "paper":
            calls = (
                papers.MAX_LONG_PAPER_CALLS
                + papers.MAX_PROOFREAD_CALLS
                + paper_editorial_revision.MAX_ATTEMPTS
            )
        elif kind == "agentic":
            # agentic freezes the exact same saved setting; API compares it.
            calls = settings["model_calls"]
        elif kind in _ONE_CALL:
            calls = 1
        else:
            raise projects.ProjectError("Unsupported ordinary execution operation.")
        with role_fence(browser) as live:
            quota = locked_job_quota(live, browser.owner, funding)
            workspace_id = quota.workspace.workspace_id
            with cloud_research._transaction() as db:
                _check_allowance(db, quota, selected)
                if identity is not None:
                    budget = _existing_research(db, browser, workspace_id, identity, limits)
                    require_cumulative_input_limit(
                        budget.cumulative_input_limit,
                        record.get("maximum_input_tokens_per_session"),
                    )
                    return budget
                if kind == "paper":
                    previous = _existing_paper(
                        db, browser, workspace_id, project_id, locator, operation_id, limits
                    )
                    if previous is not None:
                        return previous
                return _fresh_budget(kind, calls, quota, settings, limits)

    async def workspace(
        self, browser: BrowserAuthority, operation: WorkspaceOperation
    ) -> ExecutionBudget:
        workspace = verified_workspace(browser)
        if workspace.workspace_id != operation.workspace_id:
            raise projects.ProjectError("Workspace operation authority changed.")
        selected = await self.registration.workspace_selection(browser)
        funding = self.registration.funding_for(selected)
        settings = global_research_settings.load()
        with role_fence(browser) as live:
            quota = locked_job_quota(live, browser.owner, funding)
            with cloud_research._transaction() as db:
                _check_allowance(db, quota, selected)
                return _fresh_budget("workspace", 1, quota, settings, _limits("workspace"))
