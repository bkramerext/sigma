"""Diagnostic-only staged key authority, unmounted and offline transport only."""

from __future__ import annotations

import hmac
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

import httpx

from sigma import ai_store, provider_api_key, provider_key_draft
from sigma.inference_adapter import (
    CredentialLease,
    InferenceBinding,
    WireAdmission,
    dispatch_openai,
)
from sigma.projects import ProjectError
from sigma.provider_admission import AdmissionPolicy, reserve_intent
from sigma.provider_draft_ledger import _binding, _intent, _operation, original_draft_status
from sigma.provider_lifecycle import BrowserAuthority, locked_quota
from sigma.provider_model_test import LIMITS
from sigma.provider_openai_authority import OpenAIAttemptAuthority
from sigma.provider_openai_model_test import completed_api_key_proof, prepare_api_key_test
from sigma.provider_routing import CatalogScope, validate_choice
from sigma.provider_workspace_operations import (
    WorkspaceJob,
    complete_workspace,
    finish_workspace,
    workspace_fence,
)

if TYPE_CHECKING:
    from sigma.provider_catalog_cache import CatalogCache, CatalogRows
    from sigma.provider_settings import ProviderSettings


@dataclass(frozen=True)
class DraftDiagnosticClaim:
    browser: BrowserAuthority
    job: WorkspaceJob
    binding: InferenceBinding
    intent: dict


def validate_draft_claim(
    policy: AdmissionPolicy,
    binding: InferenceBinding,
    wire: WireAdmission | None,
    job: WorkspaceJob,
) -> None:
    """Additional immutable diagnostic guard within reserve_intent's ledger transaction."""
    claim = policy.diagnostic_claim
    if not isinstance(claim, DraftDiagnosticClaim) or wire is None:
        raise ProjectError("Staged diagnostic authority unavailable.")
    test = prepare_api_key_test(binding)
    marker = json.loads(job.marker)
    intent = claim.intent
    if (
        claim.job != job
        or claim.binding != binding
        or claim.browser.owner != binding.owner
        or claim.browser.generation != policy.session_generation
        or marker.get("draft_model_test") != intent
        or intent.get("purpose") != "staged_direct_key_model_test"
        or job.operation
        != _operation(
            {
                "workspace": job.operation.workspace_id,
                "operation_id": binding.operation_id,
                "slot": intent["slot"],
            },
            intent,
        )
        or wire != test.prepared.admission
        or policy.input_bound != test.bounds.input_tokens
        or policy.output_bound != test.bounds.output_tokens
        or policy.tariff != test.bounds.tariff
        or not policy.complete_billable_bounds
        or policy.cost_limit != test.maximum_cost
        or policy.cost_scope != "metered"
        or policy.call_limit != 1
        or policy.token_limit != LIMITS.max_request_bytes + 8192 + LIMITS.output_tokens
        or policy.cumulative_input_limit is not None
    ):
        raise ProjectError("Original staged diagnostic claim changed.")


class _StagedKeyAuthority(OpenAIAttemptAuthority):
    """Reuse original OpenAI settlement; replace only the committed-key lease/claim.

    Unlike the normal authority this class accepts exactly one prebound draft
    job. It cannot be selected by the provider registry or normal routes.
    """

    def __init__(
        self,
        browser: BrowserAuthority,
        store: ProviderSettings,
        job: WorkspaceJob,
        cache: CatalogCache,
        rows: CatalogRows,
    ) -> None:
        self.browser = browser
        self.store = store
        self.job = job
        self.cache = cache
        self.rows = rows
        self.intent = json.loads(job.marker)["draft_model_test"]
        self.binding = InferenceBinding(**self.intent["binding"])

    def _current(self, state, db, live) -> dict:
        provider_api_key._require_configuration_allowed(live)
        draft = provider_key_draft._drafts(state).get(self.intent["draft_id"])
        if (
            not isinstance(draft, dict)
            or draft.get("owner") != self.browser.owner
            or draft.get("session") != self.browser.generation
            or draft.get("workspace") != self.job.operation.workspace_id
            or draft.get("step") != "test_unavailable"
            or draft.get("admission_state") != "execution_started"
            or draft.get("diagnostic_job_id") != self.job.job_id
            or draft.get("diagnostic_intent") != self.intent
            or not provider_api_key._valid_key(draft.get("token"))
            or provider_api_key._record(state)[1] != draft["key_revision"]
            or provider_key_draft._baseline(
                db, self.store, self.browser.owner, draft["connection_id"]
            )
            != draft["baseline"]
            or _intent(self.browser, draft) != self.intent
            or _binding(self.browser, draft) != self.binding
        ):
            raise ProjectError("Staged diagnostic credential changed.")
        scope = CatalogScope(
            self.browser.owner,
            self.binding.connection_id,
            "openai",
            self.binding.inference_principal,
            None,
            None,
            self.binding.authorization_generation,
            "openai-reviewed-2026-10-23",
        )
        from sigma.provider_draft_catalog import catalog_commitment

        if not self.cache.is_current(scope, self.rows) or self.intent.get(
            "catalog_revision"
        ) != catalog_commitment(self.rows):
            raise ProjectError("Staged diagnostic catalog changed.")
        matching = [row for row in self.rows if row[0].model_id == self.binding.model]
        if len(matching) != 1:
            raise ProjectError("Staged diagnostic model unavailable.")
        try:
            validate_choice(
                *matching[0],
                self.binding.model,
                self.binding.effort,
                scope=scope,
                require_streaming=False,
                transport_mode="api_key",
            )
        except ValueError:
            raise ProjectError("Staged diagnostic model unavailable.") from None
        return draft

    async def begin_execution(self) -> None:
        """One invocation owns retirement; a concurrent/replayed call cannot retire it."""
        provider_api_key._workspace(self.browser)
        path = ai_store.personal_directory_for_subject(self.browser.owner)
        async with ai_store.transaction_at(path) as state:
            with provider_api_key.role_fence(self.browser) as live, self.store._write() as db:
                drafts = dict(provider_key_draft._drafts(state))
                old = drafts.get(self.intent["draft_id"])
                if not isinstance(old, dict) or old.get("admission_state") != "possible_send":
                    raise ProjectError("Original diagnostic already started.")
                # Validate the exact prospective state before persisting.
                proposed = {**old, "admission_state": "execution_started"}
                drafts[self.intent["draft_id"]] = proposed
                self._current({**state, provider_key_draft._DRAFTS: drafts}, db, live)
                provider_key_draft._save(path, state, drafts)

    async def resolve(self, binding: InferenceBinding) -> CredentialLease:
        if binding != self.binding:
            raise ProjectError("Staged diagnostic binding changed.")
        provider_api_key._workspace(self.browser)
        path = ai_store.personal_directory_for_subject(self.browser.owner)
        async with ai_store.transaction_at(path) as state:
            with provider_api_key.role_fence(self.browser) as live, self.store._write() as db:
                draft = self._current(state, db, live)
                return CredentialLease(
                    binding,
                    {"mode": "api_key", "status": "connected", "token": draft["token"]},
                )

    async def before_dispatch(
        self, wire: WireAdmission, lease: CredentialLease, claim_id: str
    ) -> None:
        test = prepare_api_key_test(self.binding)
        if wire != test.prepared.admission or lease.binding != self.binding:
            raise ProjectError("Staged diagnostic wire changed.")
        provider_api_key._workspace(self.browser)
        path = ai_store.personal_directory_for_subject(self.browser.owner)
        async with ai_store.transaction_at(path) as state:
            with (
                workspace_fence(self.browser, self.job),
                provider_api_key.role_fence(self.browser) as live,
                self.store._write() as db,
            ):
                draft = self._current(state, db, live)
                token = lease.credential.get("token")
                if (
                    not isinstance(token, str)
                    or not hmac.compare_digest(token, draft["token"])
                    or lease.credential.get("mode") != "api_key"
                    or lease.credential.get("status") != "connected"
                ):
                    raise ProjectError("Staged diagnostic credential changed.")
                policy = AdmissionPolicy(
                    self.job.job_id,
                    self.job.operation.workspace_id,
                    test.bounds.input_tokens,
                    test.bounds.output_tokens,
                    1,
                    self.job.budget[1],
                    test.maximum_cost,
                    test.bounds.tariff,
                    True,
                    cost_scope="metered",
                    session_generation=self.browser.generation,
                    project_relpath=self.job.operation.scope_key,
                    job_kind="workspace",
                    workspace_job=self.job,
                    diagnostic_claim=DraftDiagnosticClaim(
                        self.browser, self.job, self.binding, self.intent
                    ),
                )
                reserve_intent(wire, claim_id, policy, quota=locked_quota(live, self.binding))


async def execute_reserved_draft_offline(
    browser: BrowserAuthority,
    store: ProviderSettings,
    job: WorkspaceJob,
    cache: CatalogCache,
    rows: CatalogRows,
    *,
    transport: httpx.MockTransport,
) -> dict:
    """Exercise the actual claim/settlement path with a mandatory mock transport.

    Production dispatch remains unmounted. Neither missing receipt nor a
    successful HTTP status by itself authorizes publication.
    """
    if not isinstance(transport, httpx.MockTransport):
        raise ProjectError("Staged diagnostic production dispatch is disabled.")
    authority = _StagedKeyAuthority(browser, store, job, cache, rows)
    test = prepare_api_key_test(authority.binding)
    observations = []
    await authority.begin_execution()
    try:
        raw = await dispatch_openai(
            test.prepared,
            limits=LIMITS,
            authority=authority,
            transport=transport,
            on_observation=observations.append,
        )
        if len(observations) != 1:
            raise ProjectError("Original diagnostic observation unavailable.")
        proof = completed_api_key_proof(test, raw, observations[0])
        complete_workspace(browser, job, lambda: {"proof": proof}, observations[0])
    finally:
        finish_workspace(job)
    return original_draft_status(browser, job.operation.operation_id)
