"""Registered one-shot text conversion funding; no legacy route or paper identity."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import asynccontextmanager, closing
from typing import TYPE_CHECKING

from sigma import cloud_research, cloud_workspaces
from sigma.inference_adapter import InferenceBinding, InferenceObservation
from sigma.projects import ProjectError
from sigma.provider_admission import _binding_json, _digest, _receipt_digest, _units
from sigma.provider_auxiliary_jobs import finish_auxiliary, start_auxiliary
from sigma.provider_lifecycle import BrowserAuthority, role_fence
from sigma.provider_project_fence import (
    ExecutionIdentity,
    execution_locator,
    project_admission_fence,
)
from sigma.provider_resolver import AttemptRequest
from sigma.research_role_ingress import ResearchRoleRoute

if TYPE_CHECKING:
    from sigma.provider_registration import ExecutionBudget, ProviderRegistration
    from sigma.provider_router import SelectedProvider


@asynccontextmanager
async def conversion_lifecycle(
    registration: ProviderRegistration,
    browser: BrowserAuthority,
    budget: ExecutionBudget,
    selected: SelectedProvider,
    path: str,
    project_id: str,
    operation_id: str,
    attempt_id: str,
    verify_checkpoint: Callable[[], None],
):
    """Own the exact independent text conversion job through one settled native attempt."""
    if budget.call_limit != 1:
        raise ProjectError("Registered text conversion requires a single-call budget.")
    resolver = registration._resolver(browser)
    if await resolver.selection(project_id, path, task="text_conversion") != selected:
        raise ProjectError("text conversion provider selection changed.")
    funding = registration.funding_for(selected)
    execution = ExecutionIdentity("text_conversion", operation_id)
    locator = execution_locator(browser, path)

    def require_intent(binding: InferenceBinding) -> None:
        if (
            binding.owner,
            binding.project,
            binding.operation_id,
            binding.attempt_id,
            binding.connection_id,
            binding.family,
            binding.model,
            binding.effort,
            binding.funding,
        ) != (
            browser.owner,
            project_id,
            operation_id,
            attempt_id,
            selected.connection_id,
            selected.family,
            selected.model,
            selected.effort,
            funding,
        ):
            raise ProjectError("Registered text conversion binding changed.")
        verify_checkpoint()

    with project_admission_fence(browser, project_id, path, execution, locator):
        verify_checkpoint()
        job = start_auxiliary(
            browser,
            project_id,
            locator,
            operation_id,
            "text_conversion",
            browser.owner,
            budget=budget.auxiliary_budget(),
            funding=funding,
        )
    try:
        route = await resolver.route(
            AttemptRequest(
                project_id,
                path,
                job.job_id,
                operation_id,
                budget.call_limit,
                budget.token_limit,
                budget.cost_limit,
                budget.cost_scope,
                execution,
                attempt_id,
                task="text_conversion",
            ),
            require_intent=require_intent,
            auxiliary_job=job,
        )
        with project_admission_fence(browser, project_id, path, execution, locator):
            require_intent(route.binding)

        def verify_settled(observation: InferenceObservation) -> None:
            if observation.binding != route.binding or observation.receipt.state != "terminal":
                raise ProjectError("Registered text conversion receipt changed.")
            receipt = observation.receipt
            usage = receipt.usage
            if (
                usage.invalid
                or type(usage.input_tokens) is not int
                or type(usage.output_tokens) is not int
            ):
                raise ProjectError("Registered text conversion usage unavailable.")
            # An intended Pro request cannot substitute for physically
            # observed, authenticated effective Mode in the settled receipt.
            if (route.binding.reasoning_mode == "pro") != (
                receipt.observed_effective_mode == "pro"
            ):
                raise ProjectError(
                    "Registered text conversion effective Mode evidence unavailable."
                )
            digest = _receipt_digest(receipt)
            # The live project/creator reservation precedes the auth and ledger
            # fences; the proof is read-only and does not consult provider I/O.
            with project_admission_fence(browser, project_id, path, execution, locator):
                require_intent(route.binding)
                with role_fence(browser) as live:
                    workspace = cloud_workspaces.current()
                    if (
                        workspace is None
                        or workspace.workspace_id != job.workspace_id
                        or live.principal.subject != job.owner
                    ):
                        raise ProjectError("Registered text conversion workspace changed.")
                    uri = cloud_research._database().resolve().as_uri() + "?mode=ro"
                    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
                        db.execute("BEGIN")
                        rows = db.execute(
                            "SELECT a.owner,a.project_id,a.locator,a.operation_id,a.kind,"
                            "a.reservation_owner,j.status,j.process_epoch,j.idempotency_key,"
                            "b.call_limit,b.token_limit,b.cost_scope,b.cost_limit_units,b.lifetime "
                            "FROM admitted_auxiliary_jobs_v1 a JOIN jobs j ON j.session_id=a.job_id "
                            "JOIN admitted_auxiliary_budget_v1 b ON b.job_id=a.job_id "
                            "WHERE a.job_id=? AND a.workspace_id=? AND j.workspace_id=a.workspace_id",
                            (job.job_id, job.workspace_id),
                        ).fetchone()
                        if budget.cost_limit is None:
                            raise ProjectError("Registered text conversion budget unavailable.")
                        units = _units(budget.cost_limit)
                        cap = db.execute(
                            "SELECT cost_scope,cost_limit_units,call_limit,token_limit "
                            "FROM provider_job_caps_v1 WHERE workspace_id=? AND job_id=?",
                            (job.workspace_id, job.job_id),
                        ).fetchone()
                        proof = db.execute(
                            "SELECT p.attempt_id,p.operation_id,p.binding_digest,p.claim_id,"
                            "p.family,p.funding,p.model,p.effort,p.wire_sha,p.wire_bytes,"
                            "p.state,p.conflict,p.receipt_digest,e.binding_json,"
                            "r.state,r.http_status,r.input_tokens,r.output_tokens,"
                            "r.cached_input_tokens,r.reasoning_output_tokens,r.invalid,r.observed_effective_mode,"
                            "c.status,c.token_reservation,c.input_tokens,c.output_tokens "
                            "FROM provider_attempts_v1 p "
                            "JOIN provider_binding_evidence_v1 e ON e.attempt_id=p.attempt_id "
                            "JOIN provider_receipt_evidence_v1 r ON r.attempt_id=p.attempt_id "
                            "AND r.digest=p.receipt_digest "
                            "JOIN calls c ON c.call_id=p.attempt_id AND c.workspace_id=p.workspace_id "
                            "AND c.session_id=p.job_id "
                            "WHERE p.workspace_id=? AND p.job_id=?",
                            (job.workspace_id, job.job_id),
                        ).fetchall()
                        expected = (
                            attempt_id,
                            operation_id,
                            _digest(route.binding),
                            observation.claim_id,
                            selected.family,
                            funding,
                            selected.model,
                            selected.effort,
                            observation.request_sha256,
                            observation.request_bytes,
                            "settled",
                            0,
                            digest,
                            _binding_json(route.binding),
                            "terminal",
                            receipt.http_status,
                            usage.input_tokens,
                            usage.output_tokens,
                            usage.cached_input_tokens,
                            usage.reasoning_output_tokens,
                            0,
                            receipt.observed_effective_mode,
                            "usage_estimated",
                            usage.input_tokens + usage.output_tokens,
                            usage.input_tokens,
                            usage.output_tokens,
                        )
                        if (
                            rows
                            != (
                                browser.owner,
                                project_id,
                                locator,
                                operation_id,
                                "text_conversion",
                                browser.owner,
                                "running",
                                cloud_research._PROCESS_EPOCH,
                                job.key,
                                1,
                                budget.token_limit,
                                budget.cost_scope,
                                units,
                                job.lifetime,
                            )
                            or cap != (budget.cost_scope, units, 1, budget.token_limit)
                            or proof != [expected]
                        ):
                            raise ProjectError("Registered text conversion settlement unavailable.")

        yield (
            ResearchRoleRoute(
                route.binding,
                route.authority,
                budget.limits,
                vertex_capability=registration._capability(route),
            ),
            verify_settled,
        )
    finally:
        finish_auxiliary(job)
