"""Explicit one-call Personal or Sponsored subscription diagnostic.

Reuse ordinary native workspace claim and settlement. No upstream token or
dollar ceiling is asserted, no new monetary authority or fallback is granted.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING, Literal

import httpx

from sigma import cloud_research as ledger
from sigma import gemini_connection
from sigma.inference_adapter import (
    AttemptReceipt,
    CredentialLease,
    InferenceBinding,
    InferenceObservation,
    Limits,
    PreparedOpenAI,
    WireAdmission,
    dispatch_openai,
    openai_usage,
    prepare_openai,
)
from sigma.model_catalog import validate_pair
from sigma.plan_stream import ChatGPTProviderRejection
from sigma.projects import ProjectError
from sigma.provider_lifecycle import BrowserAuthority, FencedRole, locked_job_quota, role_fence
from sigma.provider_model_test import (
    LIMITS,
    MAX_TEST_COST,
    PROMPT,
    _logged_explicit_selection,
    _test_event,
)
from sigma.provider_native_claims import (
    _authored,
    _closed_projection_matches,
    _fingerprint,
    _original_rows,
    _require_no_registered_result,
    _require_result_settlement,
    _require_unused,
    _result_digest,
    _schema,
    reserve_native_workspace,
)
from sigma.provider_openai_authority import (
    context_scope,
    credential_fence,
    sponsored_plan_credential_fence,
)
from sigma.provider_workspace_operations import (
    WorkspaceOperation,
    semantic_digest,
    verified_workspace,
    workspace_scope_key,
)
from sigma.reasoning_modes import assert_effective_reasoning_mode

if TYPE_CHECKING:
    from sigma.provider_model_test import NativeModelTestExecuteBody
    from sigma.provider_registration import ProviderRegistration
    from sigma.provider_router import SelectedProvider
    from sigma.provider_settings import PMTSlot, ProviderSettings

_LEGACY_POLICY = "personal_native_one_call_v1"
_POLICY = "personal_native_one_call_v2"
_SPONSORED_POLICY = "sponsored_native_one_call_v1"
# Native plan output is not capped upstream. This is only the existing
# internal Sponsored allowance reservation estimate; a paid API key is never used.
_SPONSORED_LIMITS = replace(LIMITS, output_tokens=128)
_STALE_TOMBSTONE = "personal_diagnostic_stale_preclaim_v1"
_USAGE_LIMIT_CODE = "subscription_sharing_usage_limit_exceeded"


@dataclass(frozen=True)
class NativeTest:
    operation: WorkspaceOperation
    prepared: PreparedOpenAI
    intent: dict


def _payload(model: str, effort: str, *, policy: str | None = None) -> dict:
    # Keep the legacy wire reproducible for original receipt verification;
    # new tests use the same explicit instructions field as ordinary ChatGPT chat.
    policy = _POLICY if policy is None else policy
    if policy not in (_LEGACY_POLICY, _POLICY, _SPONSORED_POLICY):
        raise ProjectError("Original Personal diagnostic policy unavailable.")
    payload = {
        "model": model,
        "reasoning": {"effort": effort},
        "store": False,
        "stream": True,
        "input": [{"role": "user", "content": PROMPT}],
    }
    if policy != _LEGACY_POLICY:
        payload["instructions"] = PROMPT
    return payload


def _selection_record(selected: SelectedProvider) -> dict:
    record = asdict(selected)
    record.pop("catalog_current", None)
    return record


def _funding(selected: SelectedProvider) -> Literal["personal", "sponsored"]:
    if selected.kind == "chatgpt":
        return "personal"
    if selected.kind == "chatgpt_sponsored":
        return "sponsored"
    raise ProjectError("Native diagnostic payer unavailable.")


def _policy(funding: str) -> str:
    return _SPONSORED_POLICY if funding == "sponsored" else _POLICY


def _limits(funding: str) -> Limits:
    return _SPONSORED_LIMITS if funding == "sponsored" else LIMITS


def _intent_limits(binding: InferenceBinding, prepared: PreparedOpenAI) -> dict:
    limits = _limits(binding.funding)
    result: dict = {
        "call_limit": 1,
        "timeout_seconds": limits.timeout_seconds,
        "max_request_bytes": limits.max_request_bytes,
        "max_response_bytes": limits.max_response_bytes,
        "output_token_bound": None,
        "maximum_liability_usd": None,
    }
    if binding.funding == "sponsored":
        amount, _ = ledger.standalone_call_reservation(
            binding.model,
            ledger.provider_request_input_bytes(json.loads(prepared.admission.body)),
            limits.output_tokens,
        )
        if ledger._usd_units(amount) > ledger._usd_units(MAX_TEST_COST):
            raise ProjectError("Sponsored diagnostic exceeds the ordinary allowance estimate.")
        result["allowance_estimate_usd"] = str(amount)
        result["allowance_output_estimate"] = limits.output_tokens
    return result


def _require_selection(selected: SelectedProvider) -> None:
    funding = _funding(selected)
    principal_prefix = "cloud_sponsor:" if funding == "sponsored" else "cloud_personal_chatgpt:"
    if (
        selected.kind not in ("chatgpt", "chatgpt_sponsored")
        or selected.family != "openai"
        or selected.transport_mode != "chatgpt"
        or selected.reasoning_mode != "standard"
        or selected.scope.family != "openai"
        or selected.scope.connection_id != selected.connection_id
        or not selected.scope.inference_principal.startswith(principal_prefix)
        or selected.scope.billing_project is not None
        or selected.scope.location is not None
        or selected.require_secondary_absent
        or selected.task is not None
        or selected.configured_model is not None
        or selected.configured_effort is not None
        or selected.catalog_current is None
        or not selected.catalog_current()
    ):
        raise ProjectError("Personal native diagnostic unavailable.")
    validate_pair(selected.model, selected.effort)


def _plan(browser: BrowserAuthority, selected: SelectedProvider, operation_id: str) -> NativeTest:
    _require_selection(selected)
    workspace = verified_workspace(browser)
    if selected.scope.owner != browser.owner:
        raise ProjectError("Personal native diagnostic owner changed.")
    funding = _funding(selected)
    policy = _policy(funding)
    binding = InferenceBinding(
        browser.owner,
        workspace_scope_key(workspace.workspace_id),
        operation_id,
        operation_id.replace("-", ""),
        selected.connection_id,
        "openai",
        selected.kind,
        funding,
        selected.scope.inference_principal,
        None,
        None,
        selected.scope.authorization_generation,
        selected.model,
        selected.effort,
        openai_mode="chatgpt" if funding == "sponsored" else None,
    )
    prepared = prepare_openai(
        binding,
        _payload(binding.model, binding.effort, policy=policy),
        _limits(funding),
        native_allowance=True,
    )
    wire = prepared.admission
    intent = {
        "policy": policy,
        "session_generation": browser.generation,
        "selection": _selection_record(selected),
        "binding": asdict(binding),
        "wire_sha": wire.body_sha256,
        "wire_bytes": wire.body_bytes,
        "limits": _intent_limits(binding, prepared),
    }
    operation = WorkspaceOperation(
        workspace.workspace_id, "test_model", operation_id, selected.slot, semantic_digest(intent)
    )
    return NativeTest(operation, prepared, intent)


def _public_preview(test: NativeTest) -> dict:
    selected = test.intent["selection"]
    funding = test.prepared.admission.binding.funding
    return {
        "operation_id": test.operation.operation_id,
        "slot": selected["slot"],
        "model": selected["model"],
        "effort": selected["effort"],
        "mode": "standard",
        "transport": "chatgpt",
        "funding": funding,
        "budget_kind": "native_subscription_allowance",
        "region": None,
        "selection_revision": selected["selection_revision"],
        "preference_revision": selected["preference_revision"],
        "budget_commitment": semantic_digest(test.intent["limits"]),
        "scope_commitment": test.operation.input_sha256,
        "maximum_reviewed_liability_usd": None,
        "maximum_test_liability_usd": None,
        "total_token_bound": None,
        "output_token_bound": None,
        "call_limit": 1,
        "one_shot": False,
        "execution_available": True,
        "status": "ready",
        "message": (
            "No model request was sent. One explicitly requested call uses ordinary "
            + ("Sponsored" if funding == "sponsored" else "Personal")
            + " subscription allowance; upstream output and dollar limits are not verified."
        ),
    }


async def native_personal_preview(
    registration: ProviderRegistration,
    browser: BrowserAuthority,
    slot: PMTSlot,
    operation_id: str,
    *,
    selected: SelectedProvider | None = None,
) -> dict:
    if not registration.managed_local_candidate:
        raise ProjectError("Personal native diagnostic unavailable.")
    if selected is None:
        selected = await _logged_explicit_selection(
            registration, browser, slot, operation_id, "preview"
        )
    if selected.slot != slot:
        raise ProjectError("Personal native diagnostic slot changed.")
    return _public_preview(_plan(browser, selected, operation_id))


def validate_personal_test_claim(
    live: FencedRole,
    selected: SelectedProvider,
    operation: WorkspaceOperation,
    payload: dict,
    output_tokens: int,
    intent: dict,
) -> None:
    """Narrow existing native reservation guard, no alternative payer or task."""
    _require_selection(selected)
    funding = _funding(selected)
    policy = _policy(funding)
    limits = _limits(funding)
    binding = InferenceBinding(**intent["binding"])
    prepared = prepare_openai(
        binding,
        _payload(selected.model, selected.effort, policy=policy),
        limits,
        native_allowance=True,
    )
    wire = prepared.admission
    if (
        operation.kind != "test_model"
        or operation.resource_id != selected.slot
        or operation.semantic_v2_sha256 is not None
        or operation.input_sha256 != semantic_digest(intent)
        or intent["policy"] != policy
        or intent["selection"] != _selection_record(selected)
        or binding.owner != live.principal.subject
        or binding.project != operation.scope_key
        or binding.operation_id != operation.operation_id
        or binding.attempt_id != operation.operation_id.replace("-", "")
        or (binding.model, binding.effort) != (selected.model, selected.effort)
        or binding.connection_id != selected.connection_id
        or binding.inference_principal != selected.scope.inference_principal
        or binding.authorization_generation != selected.scope.authorization_generation
        or (binding.family, binding.kind, binding.funding, binding.reasoning_mode)
        != ("openai", selected.kind, funding, "standard")
        or binding.effective_openai_mode() != "chatgpt"
        or payload != _payload(selected.model, selected.effort, policy=policy)
        or output_tokens != limits.output_tokens
        or intent["wire_sha"] != wire.body_sha256
        or intent["wire_bytes"] != wire.body_bytes
        or intent["limits"] != _intent_limits(binding, prepared)
    ):
        raise ProjectError("Personal native diagnostic claim changed.")


class _PersonalTestAuthority:
    def __init__(
        self,
        browser: BrowserAuthority,
        store: ProviderSettings,
        selected: SelectedProvider,
        test: NativeTest,
    ) -> None:
        self.browser = browser
        self.store = store
        self.selected = selected
        self.test = test
        self.attempt: ledger.ProviderAttempt | None = None
        self.claim_id: str | None = None

    def _credential_writer(self):
        if self.selected.kind == "chatgpt_sponsored":
            return sponsored_plan_credential_fence(self.browser)
        return credential_fence(self.browser, "chatgpt")

    def _check(self, binding: InferenceBinding, context) -> None:
        if (
            binding != self.test.prepared.admission.binding
            or context["mode"] != "chatgpt"
            or context["status"] != "connected"
            or context.get("transport") is not None
            or context_scope(self.browser, self.selected.kind, context) != self.selected.scope
        ):
            raise ProjectError("Personal native diagnostic credential changed.")

    async def resolve(self, binding: InferenceBinding) -> CredentialLease:
        async with self._credential_writer() as context:
            self._check(binding, context)
            return CredentialLease(
                binding, {"mode": "chatgpt", "status": "connected", "token": context["token"]}
            )

    async def before_dispatch(
        self, wire: WireAdmission, lease: CredentialLease, claim_id: str
    ) -> None:
        if (
            self.attempt is not None
            or wire != self.test.prepared.admission
            or lease.binding != wire.binding
            or not claim_id
        ):
            raise ProjectError("Personal native diagnostic cannot be repeated.")
        async with self._credential_writer() as context:
            self._check(wire.binding, context)
            token = lease.credential.get("token")
            if not isinstance(token, str) or not hmac.compare_digest(token, context["token"]):
                raise ProjectError("Personal native diagnostic credential changed.")
            with (
                role_fence(self.browser) as live,
                self.selected.dispatch_fence(self.store, self.browser.owner),
            ):
                quota = locked_job_quota(live, self.browser.owner, _funding(self.selected))
                if quota.workspace.workspace_id != self.test.operation.workspace_id:
                    raise ProjectError("Personal native diagnostic workspace changed.")
                if self.test.intent["session_generation"] != self.browser.generation:
                    raise ProjectError("Personal native diagnostic session changed.")
                self.attempt = reserve_native_workspace(
                    live,
                    self.selected,
                    self.test.operation.operation_id,
                    json.loads(wire.body),
                    wire.output_limit,
                    operation=self.test.operation,
                    personal_test_intent=self.test.intent,
                )
                self.claim_id = claim_id
                # From this point the original request may be sent. No retry.
                self.attempt.dispatched = True
                _test_event(
                    "dispatch",
                    "native_claim_created",
                    self.test.operation.operation_id,
                    selected=self.selected,
                    physical_send="unknown",
                )

    async def finish(
        self, binding: InferenceBinding, receipt: AttemptReceipt, claim_id: str
    ) -> None:
        if self.attempt is None or claim_id != self.claim_id:
            return
        if binding != self.test.prepared.admission.binding:
            raise ProjectError("Original Personal diagnostic binding changed.")
        usage = receipt.usage
        known = receipt.state == "terminal" and receipt.http_status == 200 and not usage.invalid
        try:
            from sigma.provider_native_claims import settle_native_workspace

            settle_native_workspace(
                self.attempt,
                input_tokens=usage.input_tokens if known else None,
                output_tokens=usage.output_tokens if known else None,
                cached_input_tokens=usage.cached_input_tokens if known else None,
                estimated_cost_usd=_estimate(binding, usage) if known else None,
            )
            self.attempt.settled = True
        finally:
            ledger.finish_provider_attempt(self.attempt)


def _estimate(binding: InferenceBinding, usage) -> float | None:
    if binding.funding != "sponsored":
        return None
    from sigma.research_sessions import _estimate_cost

    return _estimate_cost(binding.model, asdict(usage))


def _settled_usage(funding: str, proof: dict) -> list:
    usage = proof["usage"]
    return [
        "usage_estimated" if funding == "sponsored" else "usage_reported",
        usage["input_tokens"],
        usage["output_tokens"],
        proof.get("estimated_cost_usd"),
        usage["cached_input_tokens"],
    ]


def _proof(test: NativeTest, raw: dict, observation: InferenceObservation) -> dict:
    wire = test.prepared.admission
    receipt = observation.receipt
    usage = receipt.usage
    if (
        observation.binding != wire.binding
        or observation.request_sha256 != wire.body_sha256
        or observation.request_bytes != wire.body_bytes
        or not observation.claim_id
        or observation.terminal_reason != "completed"
        or receipt.state != "terminal"
        or receipt.http_status != 200
        or raw.get("status") != "completed"
        or raw.get("model") != wire.binding.model
        or usage != openai_usage(raw)
        or usage.invalid
        or type(usage.input_tokens) is not int
        or type(usage.output_tokens) is not int
        or usage.input_tokens <= 0
        or usage.output_tokens <= 0
        or receipt.observed_effective_mode is not None
    ):
        raise ProjectError("Original Personal diagnostic response is not verified.")
    assert_effective_reasoning_mode("standard", raw)
    output = raw.get("output")
    if not isinstance(output, list) or any(not isinstance(item, dict) for item in output):
        raise ProjectError("Original Personal diagnostic output is not verified.")
    messages = [item for item in output if item.get("type") != "reasoning"]
    if (
        len(messages) != 1
        or messages[0].get("type") != "message"
        or messages[0].get("role") != "assistant"
        or messages[0].get("status") != "completed"
        or not isinstance(messages[0].get("content"), list)
        or len(messages[0]["content"]) != 1
        or not isinstance(messages[0]["content"][0], dict)
        or messages[0]["content"][0].get("type") != "output_text"
        or messages[0]["content"][0].get("text") != "OK"
    ):
        raise ProjectError("Original Personal diagnostic output is not verified.")
    return {
        "intent": test.intent,
        "claim_id": observation.claim_id,
        "terminal": "completed",
        "http_status": 200,
        "exact_ok": True,
        "usage": asdict(usage),
        **(
            {"estimated_cost_usd": _estimate(wire.binding, usage)}
            if wire.binding.funding == "sponsored"
            else {}
        ),
    }


def _publish(
    browser: BrowserAuthority,
    test: NativeTest,
    authority: _PersonalTestAuthority,
    proof: dict,
) -> None:
    attempt = authority.attempt
    if (
        attempt is None
        or not attempt.dispatched
        or not attempt.settled
        or proof["claim_id"] != authority.claim_id
    ):
        raise ProjectError("Original Personal diagnostic claim is unavailable.")
    encoded = json.dumps(proof, sort_keys=True, separators=(",", ":"), allow_nan=False)
    with role_fence(browser), ledger._transaction() as db:
        marker, job, call = _original_rows(db, attempt)
        _require_no_registered_result(db, test.operation)
        _require_result_settlement(marker, job, call)
        if (
            marker["authored_intent"] != _authored(test.operation)
            or marker["fingerprint"]
            != _fingerprint(
                authority.selected,
                json.loads(test.prepared.admission.body),
                test.prepared.admission.output_limit,
                _authored(test.operation),
            )
            or json.loads(marker["usage_json"]) != _settled_usage(marker["funding"], proof)
            or marker["result_text"] is not None
            or marker["result_receipt_sha"] is not None
        ):
            raise ProjectError("Original Personal diagnostic proof changed.")
        db.execute(
            "UPDATE native_workspace_claims_v1 SET result_text=?,result_receipt_sha=? "
            "WHERE workspace_id=? AND operation_id=?",
            (
                encoded,
                _result_digest(marker, encoded),
                test.operation.workspace_id,
                test.operation.operation_id,
            ),
        )


def _publish_usage_limit(
    browser: BrowserAuthority,
    test: NativeTest,
    authority: _PersonalTestAuthority,
) -> None:
    """Preserve a known provider rejection, not a successful usage receipt."""
    attempt = authority.attempt
    if attempt is None or not attempt.dispatched or not attempt.settled:
        return
    with role_fence(browser), ledger._transaction() as db:
        _schema(db)
        marker, job, call = _original_rows(db, attempt)
        _require_no_registered_result(db, test.operation)
        if (
            marker["state"] != "unknown"
            or not _closed_projection_matches(marker, job, call)
            or marker["authored_intent"] != _authored(test.operation)
            or marker["result_text"] is not None
            or marker["result_receipt_sha"] is not None
            or marker["result_source_text"] is not None
            or marker["diagnostic_error_code"] is not None
            or marker["diagnostic_error_sha"] is not None
        ):
            raise ProjectError("Original Personal diagnostic rejection changed.")
        db.execute(
            "UPDATE native_workspace_claims_v1 SET diagnostic_error_code=?,diagnostic_error_sha=? "
            "WHERE workspace_id=? AND operation_id=?",
            (
                _USAGE_LIMIT_CODE,
                _result_digest(marker, _USAGE_LIMIT_CODE),
                test.operation.workspace_id,
                test.operation.operation_id,
            ),
        )


async def _dispatch_native_personal(
    registration: ProviderRegistration,
    browser: BrowserAuthority,
    selected: SelectedProvider,
    test: NativeTest,
    *,
    transport: httpx.AsyncBaseTransport | None,
) -> dict:
    authority = _PersonalTestAuthority(browser, registration.store, selected, test)
    observations: list[InferenceObservation] = []

    def observe(observation: InferenceObservation) -> None:
        observations.append(observation)
        http = observation.receipt.http_status
        _test_event(
            "dispatch",
            "response_observed" if http is not None else "response_unverified",
            test.operation.operation_id,
            selected=selected,
            physical_send="confirmed" if http is not None else "unknown",
            provider_http_status=http,
        )

    try:
        raw = await dispatch_openai(
            test.prepared,
            limits=_limits(test.prepared.admission.binding.funding),
            authority=authority,
            transport=transport,
            on_observation=observe,
        )
        if len(observations) != 1:
            raise ProjectError("Original Personal diagnostic observation unavailable.")
        _publish(browser, test, authority, _proof(test, raw, observations[0]))
    except Exception as exc:
        http = observations[0].receipt.http_status if len(observations) == 1 else None
        _test_event(
            "dispatch" if authority.attempt is not None else "admission",
            "native_execution_failed",
            test.operation.operation_id,
            selected=selected,
            physical_send=(
                "confirmed"
                if http is not None
                else "unknown"
                if authority.attempt is not None
                else "none"
            ),
            provider_http_status=http,
            error=exc,
        )
        if (
            isinstance(exc, ChatGPTProviderRejection)
            and exc.code == _USAGE_LIMIT_CODE
            and exc.state == "limited"
            and exc.http_status == http
            and http is not None
        ):
            _publish_usage_limit(browser, test, authority)
            return original_native_personal_status(browser, test.operation.operation_id)
        raise
    return original_native_personal_status(browser, test.operation.operation_id)


def _stale_fingerprint(owner: str, operation: WorkspaceOperation) -> str:
    return semantic_digest(
        {"policy": _STALE_TOMBSTONE, "owner": owner, "operation": asdict(operation)}
    )


def _revision_advanced(old: str, current: str) -> bool:
    # Saved provider revisions are monotonic canonical decimal integers.
    # No malformed or future client revision can establish staleness.
    return (
        old.isascii()
        and old.isdecimal()
        and current.isascii()
        and current.isdecimal()
        and not old.startswith("0")
        and not current.startswith("0")
        and int(old) < int(current)
    )


def _settle_stale_preclaim(
    registration: ProviderRegistration,
    browser: BrowserAuthority,
    consent: NativeModelTestExecuteBody,
) -> None:
    """Close only a rejected, demonstrably stale, unused original UUID.

    Call only on a known preclaim path, never after entering dispatch. Both
    native and registered claim writers use the same ledger transaction and
    reciprocal exclusion, so either an existing claim wins or this immutable
    no-dispatch record wins. No provider credential, job or payer reservation
    is needed to close a rejected request.
    """
    try:
        workspace = verified_workspace(browser)
        operation = WorkspaceOperation(
            workspace.workspace_id,
            "test_model",
            consent.operation_id,
            consent.slot,
            consent.scope_commitment,
        )
        store = registration.store
        with role_fence(browser) as live, store._write() as settings:
            if live.principal.subject != browser.owner or live.principal.email != workspace.email:
                raise ProjectError("Personal diagnostic workspace changed.")
            saved = store._selection(settings, browser.owner, consent.slot)
            # Rejecting a malformed commitment with unchanged revisions does
            # not authorize settlement. Only a real saved revision change is
            # sufficient; missing or unreadable state stays ambiguous.
            stale = _revision_advanced(consent.selection_revision, saved.revision)
            if not stale and saved.requested is not None:
                preference = store._preference(
                    settings, browser.owner, saved.requested, consent.slot
                )
                stale = _revision_advanced(consent.preference_revision, preference.revision)
            if not stale:
                return
            with ledger._transaction() as db:
                _schema(db)
                _require_unused(db, operation.workspace_id, operation.operation_id)
                count = db.execute(
                    "SELECT COUNT(*) FROM native_workspace_claims_v1 WHERE workspace_id=?",
                    (operation.workspace_id,),
                ).fetchone()[0]
                if count >= 10000:
                    raise ProjectError("Native operation journal is full.")
                receipt = json.dumps(
                    ["not_dispatched", None, None, None, None], separators=(",", ":")
                )
                db.execute(
                    "INSERT INTO native_workspace_claims_v1("
                    "workspace_id,operation_id,owner,funding,fingerprint,model,epoch,"
                    "state,receipt_sha,authored_intent,usage_json)"
                    " VALUES(?,?,?,?,?,?,?,'not_dispatched',?,?,?)",
                    (
                        operation.workspace_id,
                        operation.operation_id,
                        browser.owner,
                        consent.funding,
                        _stale_fingerprint(browser.owner, operation),
                        _STALE_TOMBSTONE,
                        ledger._PROCESS_EPOCH,
                        hashlib.sha256(receipt.encode()).hexdigest(),
                        _authored(operation),
                        receipt,
                    ),
                )
        _test_event(
            "consent",
            "stale_preclaim_settled",
            consent.operation_id,
            consent.slot,
            physical_send="none",
            send_scope="original_operation",
        )
    except (ProjectError, ValueError, sqlite3.Error, ledger.CloudResearchUnavailable) as exc:
        # Collision, revoked authority, unavailable store, or failed writer:
        # leave the original untouched and retain the generic rejection.
        _test_event(
            "consent",
            "stale_preclaim_unsettled",
            consent.operation_id,
            consent.slot,
            error=exc,
        )


async def execute_native_personal(
    registration: ProviderRegistration,
    browser: BrowserAuthority,
    consent: NativeModelTestExecuteBody,
) -> dict:
    """A single exact native consent; a committed UUID is status-only."""
    if (
        not registration.managed_local_candidate
        or consent.consented is not True
        or consent.one_shot
    ):
        raise ProjectError("Explicit Personal diagnostic consent required.")
    try:
        selected = await _logged_explicit_selection(
            registration, browser, consent.slot, consent.operation_id, "consent"
        )
    except (ProjectError, ValueError, gemini_connection.GeminiConnectionError):
        _settle_stale_preclaim(registration, browser, consent)
        raise
    try:
        test = _plan(browser, selected, consent.operation_id)
    except (ProjectError, ValueError) as exc:
        _test_event(
            "consent",
            "native_allowance_unavailable",
            consent.operation_id,
            selected=selected,
            error=exc,
        )
        _settle_stale_preclaim(registration, browser, consent)
        raise
    preview = _public_preview(test)
    expected = {name: preview[name] for name in type(consent).model_fields if name != "consented"}
    expected["consented"] = True
    if consent.model_dump() != expected:
        _test_event("consent", "consent_changed", consent.operation_id, selected=selected)
        _settle_stale_preclaim(registration, browser, consent)
        raise ProjectError("Original Personal diagnostic consent changed.")
    _test_event(
        "consent", "native_allowance_consent_verified", consent.operation_id, selected=selected
    )
    try:
        return await _dispatch_native_personal(
            registration, browser, selected, test, transport=None
        )
    except Exception:  # noqa: BLE001 - Never expose provider exceptions or retry.
        return original_native_personal_status(browser, consent.operation_id)


async def execute_native_personal_offline(
    registration: ProviderRegistration,
    browser: BrowserAuthority,
    slot: PMTSlot,
    operation_id: str,
    *,
    consented: bool,
    scope_commitment: str,
    budget_commitment: str,
    transport: httpx.MockTransport,
) -> dict:
    """Mock-only conformance harness for the identical production claim path."""
    if (
        not isinstance(transport, httpx.MockTransport)
        or consented is not True
        or not registration.managed_local_candidate
    ):
        raise ProjectError("Mock transport and explicit consent required.")
    selected = await _logged_explicit_selection(
        registration, browser, slot, operation_id, "consent"
    )
    test = _plan(browser, selected, operation_id)
    if scope_commitment != test.operation.input_sha256 or budget_commitment != semantic_digest(
        test.intent["limits"]
    ):
        raise ProjectError("Original Personal diagnostic consent changed.")
    return await _dispatch_native_personal(
        registration, browser, selected, test, transport=transport
    )


def original_native_personal_status(browser: BrowserAuthority, operation_id: str) -> dict:
    """Read original owner-authorized native result only, independent of current payer."""
    workspace = verified_workspace(browser)
    database = ledger._database().resolve()
    if not database.exists():
        raise ProjectError("Original Personal diagnostic unavailable.")
    try:
        with (
            role_fence(browser),
            closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=5)) as db,
        ):
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            marker = db.execute(
                "SELECT * FROM native_workspace_claims_v1 WHERE workspace_id=? AND operation_id=?",
                (workspace.workspace_id, operation_id),
            ).fetchone()
            if marker is None or marker["owner"] != browser.owner:
                raise ProjectError("Original Personal diagnostic unavailable.")
            operation = WorkspaceOperation(**json.loads(marker["authored_intent"]))
            if (
                operation.kind != "test_model"
                or operation.workspace_id != workspace.workspace_id
                or operation.operation_id != operation_id
                or marker["funding"] not in ("personal", "sponsored")
            ):
                raise ProjectError("Original Personal diagnostic unavailable.")
            funding = marker["funding"]
            job = call = None
            if marker["model"] == _STALE_TOMBSTONE:
                if any(
                    marker[key] is not None
                    for key in ("job_id", "call_id", "reserved_units", "reserved_tokens")
                ):
                    raise ProjectError("Original stale diagnostic has unexpected billing rows.")
            else:
                attempt = ledger.ProviderAttempt(
                    marker["job_id"] or "",
                    marker["call_id"] or "",
                    marker["model"],
                    native_claim=(
                        workspace.workspace_id,
                        operation_id,
                        browser.owner,
                        marker["fingerprint"],
                    ),
                    native_funding=funding,
                    native_authored_sha256=hashlib.sha256(
                        marker["authored_intent"].encode()
                    ).hexdigest(),
                )
                marker, job, call = _original_rows(db, attempt, historical_epoch=marker["epoch"])
            _require_no_registered_result(db, operation)
            status = "unknown"
            verified = False
            http_status = None
            if marker["state"] != "reserved":
                if not _closed_projection_matches(marker, job, call):
                    raise ProjectError("Original Personal diagnostic settlement changed.")
                if marker["state"] == "not_dispatched":
                    status = "not_dispatched"
                elif marker["state"] == (
                    "usage_estimated" if funding == "sponsored" else "usage_reported"
                ):
                    status = "response_not_verified"
            encoded = marker["result_text"]
            if marker["model"] == _STALE_TOMBSTONE and (
                status != "not_dispatched"
                or marker["fingerprint"] != _stale_fingerprint(browser.owner, operation)
                or encoded is not None
                or marker["result_receipt_sha"] is not None
                or marker["result_source_text"] is not None
            ):
                raise ProjectError("Original stale consent settlement changed.")
            if encoded is not None:
                proof = json.loads(encoded)
                intent = proof["intent"]
                binding = InferenceBinding(**intent["binding"])
                prepared = prepare_openai(
                    binding,
                    _payload(binding.model, binding.effort, policy=intent["policy"]),
                    _limits(funding),
                    native_allowance=True,
                )
                wire = prepared.admission
                fingerprint = hashlib.sha256(
                    json.dumps(
                        [
                            intent["selection"],
                            json.loads(wire.body),
                            wire.output_limit,
                            _authored(operation),
                        ],
                        sort_keys=True,
                        separators=(",", ":"),
                        ensure_ascii=False,
                        allow_nan=False,
                    ).encode()
                ).hexdigest()
                if (
                    status != "response_not_verified"
                    or marker["result_receipt_sha"] != _result_digest(marker, encoded)
                    or intent["policy"]
                    not in (
                        (_SPONSORED_POLICY,)
                        if funding == "sponsored"
                        else (_LEGACY_POLICY, _POLICY)
                    )
                    or semantic_digest(intent) != operation.input_sha256
                    or marker["fingerprint"] != fingerprint
                    or binding.owner != browser.owner
                    or binding.project != operation.scope_key
                    or binding.operation_id != operation_id
                    or binding.model != marker["model"]
                    or (binding.family, binding.kind, binding.funding, binding.reasoning_mode)
                    != (
                        "openai",
                        "chatgpt_sponsored" if funding == "sponsored" else "chatgpt",
                        funding,
                        "standard",
                    )
                    or binding.effective_openai_mode() != "chatgpt"
                    or intent["selection"]["slot"] != operation.resource_id
                    or intent["wire_sha"] != wire.body_sha256
                    or intent["wire_bytes"] != wire.body_bytes
                    or proof["terminal"] != "completed"
                    or proof["http_status"] != 200
                    or proof["exact_ok"] is not True
                    or not proof["claim_id"]
                    or json.loads(marker["usage_json"]) != _settled_usage(funding, proof)
                ):
                    raise ProjectError("Original Personal diagnostic proof changed.")
                status, verified, http_status = "model_responded", True, 200
            elif marker["result_receipt_sha"] is not None:
                raise ProjectError("Original Personal diagnostic proof changed.")
            # Older ledgers have no diagnostic metadata; never infer a rejection.
            marker_keys = marker.keys()
            error_code = (
                marker["diagnostic_error_code"] if "diagnostic_error_code" in marker_keys else None
            )
            error_sha = (
                marker["diagnostic_error_sha"] if "diagnostic_error_sha" in marker_keys else None
            )
            if (error_code is not None or error_sha is not None) and (
                status != "unknown"
                or marker["state"] != "unknown"
                or marker["model"] == _STALE_TOMBSTONE
                or marker["result_source_text"] is not None
                or error_code != _USAGE_LIMIT_CODE
                or error_sha != _result_digest(marker, _USAGE_LIMIT_CODE)
            ):
                raise ProjectError("Original Personal diagnostic rejection changed.")
            original = {
                "slot": operation.resource_id,
                "model": marker["model"],
                "transport": "chatgpt",
                "funding": funding,
                "mode": "standard",
            }
            if encoded is not None:
                original["effort"] = json.loads(encoded)["intent"]["selection"]["effort"]
            _test_event(
                "status",
                status,
                operation_id,
                original=original,
                physical_send=(
                    "confirmed" if verified else "none" if status == "not_dispatched" else "unknown"
                ),
                send_scope="original_operation",
                provider_http_status=http_status,
            )
            return {
                "operation_id": operation_id,
                "slot": operation.resource_id,
                "funding": funding,
                "budget_kind": "native_subscription_allowance",
                "status": status,
                "http_status": http_status,
                "physical_receipt_verified": verified,
                **({"provider_error_code": error_code} if error_code is not None else {}),
            }
    except (sqlite3.Error, ValueError, TypeError, KeyError) as exc:
        raise ProjectError("Original Personal diagnostic unavailable.") from exc
