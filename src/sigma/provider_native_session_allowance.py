"""Ordinary native Session allowance claims in the existing funded job.

The calls projection is the actual accounting ledger. This sidecar freezes
native attempt identity/receipt, not a registered hard-bound claim.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

from sigma import cloud_research as ledger
from sigma.inference_adapter import AttemptReceipt, CredentialLease, InferenceBinding, WireAdmission
from sigma.projects import ProjectError
from sigma.provider_admission import _binding_json, _read_frozen_input_policy
from sigma.provider_lifecycle import BrowserAuthority, locked_job_quota, role_fence
from sigma.provider_openai_authority import (
    _matches,
    context_scope,
    credential_fence,
    sponsored_plan_credential_fence,
)
from sigma.provider_project_fence import (
    ExecutionIdentity,
    execution_locator,
    project_admission_fence,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from sigma.provider_registration import ExecutionBudget
    from sigma.provider_router import SelectedProvider
    from sigma.provider_settings import ProviderSettings


def _schema(db) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS native_session_attempts_v1 (
            attempt_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL,
            job_id TEXT NOT NULL, binding_json TEXT NOT NULL,
            claim_id TEXT NOT NULL, wire_sha TEXT NOT NULL,
            state TEXT NOT NULL, receipt_sha TEXT, receipt_json TEXT
        )
    """)


def _receipt_json(receipt: AttemptReceipt) -> str:
    snapshot = asdict(receipt)
    # Preserve native allowance receipt bytes written before gateway evidence
    # was added. Unlike registered receipt digests, native evidence includes
    # observed_effective_mode even when absent.
    if receipt.observed_served_model is None:
        snapshot.pop("observed_served_model")
    if receipt.observed_served_effort is None:
        snapshot.pop("observed_served_effort")
    if receipt.usage.cache_write_input_tokens is None:
        snapshot["usage"].pop("cache_write_input_tokens")
    return json.dumps(snapshot, sort_keys=True, separators=(",", ":"))


def _receipt_digest(receipt: AttemptReceipt) -> str:
    return hashlib.sha256(_receipt_json(receipt).encode()).hexdigest()


def _known(receipt: AttemptReceipt) -> bool:
    usage = receipt.usage
    return (
        receipt.state == "terminal"
        and not usage.invalid
        and type(usage.input_tokens) is int
        and type(usage.output_tokens) is int
        and min(usage.input_tokens, usage.output_tokens) >= 0
    )


@dataclass(frozen=True)
class NativeSessionAllowanceAuthority:
    browser: BrowserAuthority
    store: ProviderSettings
    selected: SelectedProvider
    path: str
    budget: ExecutionBudget
    require_intent: Callable[[InferenceBinding], None]

    def _credential_fence(self):
        if self.selected.kind == "chatgpt_sponsored":
            return sponsored_plan_credential_fence(self.browser)
        return credential_fence(self.browser, "chatgpt")

    async def resolve(self, binding: InferenceBinding) -> CredentialLease:
        async with self._credential_fence() as fresh:
            self._check_binding(binding, fresh)
            return CredentialLease(
                binding,
                {"mode": fresh["mode"], "status": fresh["status"], "token": fresh["token"]},
            )

    def _check_binding(self, binding, fresh) -> None:
        if (
            self.budget.cost_scope != "metered"
            or self.budget.cumulative_input_limit is not None
            or binding.effective_openai_mode() != "chatgpt"
            or self.selected.transport_mode != "chatgpt"
            or self.selected.kind not in ("chatgpt", "chatgpt_sponsored")
            or binding.kind != self.selected.kind
            or (binding.model, binding.effort) != (self.selected.model, self.selected.effort)
            or fresh["mode"] != "chatgpt"
            or fresh["status"] != "connected"
            or fresh.get("transport") is not None
            or context_scope(self.browser, self.selected.kind, fresh) != self.selected.scope
            or not _matches(binding, self.selected.scope)
        ):
            raise ProjectError("Native Session allowance authority or original cap changed.")

    async def before_dispatch(
        self, wire: WireAdmission, lease: CredentialLease, claim_id: str
    ) -> None:
        binding = wire.binding
        payload = json.loads(wire.body)
        if (
            lease.binding != binding
            or not claim_id
            or wire.body_bytes != len(wire.body)
            or hashlib.sha256(wire.body).hexdigest() != wire.body_sha256
            or payload.get("model") != binding.model
            or payload.get("reasoning") != {"effort": binding.effort}
            or payload.get("store") is not False
            or payload.get("stream") is not True
            or "max_output_tokens" in payload
            or not 0 < wire.output_limit <= self.budget.limits.output_tokens
            or not 0 < wire.body_bytes <= self.budget.limits.max_request_bytes
        ):
            raise ProjectError("Native Session wire or allowance estimate changed.")
        locator = execution_locator(self.browser, self.path)
        async with self._credential_fence() as fresh:
            self._check_binding(binding, fresh)
            if lease.credential.get("token") != fresh["token"]:
                raise ProjectError("Native Session credential changed.")
            with (
                project_admission_fence(
                    self.browser,
                    binding.project,
                    self.path,
                    ExecutionIdentity("session", binding.operation_id),
                    locator,
                ),
                role_fence(self.browser) as live,
                self.selected.dispatch_fence(self.store, self.browser.owner),
            ):
                self.require_intent(binding)
                quota = locked_job_quota(live, binding.owner, binding.funding)
                self._reserve(wire, claim_id, quota, locator)

    def _reserve(self, wire, claim_id, quota, locator) -> None:
        from sigma.research_sessions import MODEL_OUTPUT_LIMITS

        binding = wire.binding
        sponsor = binding.funding == "sponsored"
        owner = quota.workspace.workspace_id
        run = binding.operation_id
        amount = liability = 0.0
        maximum_output = MODEL_OUTPUT_LIMITS.get(binding.model)
        if type(maximum_output) is not int or maximum_output < wire.output_limit:
            raise ProjectError("Native Session model output allowance is unavailable.")
        tokens = wire.body_bytes + 8192 + maximum_output
        if sponsor:
            amount, _ = ledger.standalone_call_reservation(
                binding.model, wire.body_bytes, wire.output_limit
            )
            liability, tokens = ledger.standalone_call_reservation(
                binding.model, wire.body_bytes, maximum_output
            )
        with ledger._transaction() as db:
            _schema(db)
            job = db.execute(
                "SELECT j.workspace_id,j.project_id,j.project_relpath,j.status,j.process_epoch,"
                "a.owner,a.workspace_id,a.project_id,a.project_relpath "
                "FROM jobs j JOIN admitted_research_jobs_v1 a ON a.session_id=j.session_id "
                "WHERE j.session_id=?",
                (run,),
            ).fetchone()
            cap = db.execute(
                "SELECT cost_scope,cost_limit_units,call_limit,token_limit "
                "FROM provider_job_caps_v1 WHERE workspace_id=? AND job_id=?",
                (owner, run),
            ).fetchone()
            budget = self.budget
            if (
                job is None
                or tuple(job)
                != (
                    owner,
                    binding.project,
                    locator,
                    "running",
                    ledger._PROCESS_EPOCH,
                    binding.owner,
                    owner,
                    binding.project,
                    locator,
                )
                or budget.cost_limit is None
                or cap is None
                or tuple(cap)
                != (
                    "metered",
                    ledger._ceiling_units(budget.cost_limit),
                    budget.call_limit,
                    budget.token_limit,
                )
                or _read_frozen_input_policy(db, owner, run) != (True, None)
            ):
                raise ProjectError("Original ordinary Session allowance is unavailable.")
            # All prior native/registered attempts remain on the same logical job.
            rows = db.execute(
                "SELECT c.*,p.held_units,p.charged_units,p.conflict,p.state AS registered_state,"
                "p.attempt_id AS registered,n.attempt_id AS native,n.state AS native_state "
                "FROM calls c LEFT JOIN provider_attempts_v1 p ON p.attempt_id=c.call_id "
                "AND p.workspace_id=c.workspace_id AND p.job_id=c.session_id "
                "LEFT JOIN native_session_attempts_v1 n ON n.attempt_id=c.call_id "
                "AND n.workspace_id=c.workspace_id AND n.job_id=c.session_id "
                "WHERE c.session_id=? AND c.workspace_id=?",
                (run, owner),
            ).fetchall()
            used_units = used_tokens = 0
            for row in rows:
                if (
                    row["status"] != "usage_estimated"
                    or (row["registered"] is None) == (row["native"] is None)
                    or row["conflict"]
                    or (row["registered"] is not None and row["registered_state"] != "settled")
                    or (row["native"] is not None and row["native_state"] != "settled")
                ):
                    raise ProjectError("Prior Session attempt requires reconciliation.")
                used_tokens += row["token_reservation"]
                if row["registered"] is not None:
                    used_units += row["charged_units"] or 0
                else:
                    used_units += ledger._usd_units(row["amount_usd"])
            if (
                len(rows) + 1 > budget.call_limit
                or used_tokens + tokens > budget.token_limit
                or used_units + ledger._usd_units(liability) > cap[1]
            ):
                raise ProjectError("Original Session allowance exhausted.")
            if sponsor:
                from sigma.provider_native_claims import _reserve_allowance

                _reserve_allowance(db, quota, liability, tokens)
            elif not quota.unlimited_admin and (
                ledger._user_call_tokens(db, owner) + tokens > quota.user_token_budget
            ):
                raise ProjectError("Native Personal user token allowance exhausted.")
            now = ledger._now()
            db.execute(
                "INSERT INTO calls(call_id,session_id,workspace_id,amount_usd,status,"
                "token_reservation,input_tokens,output_tokens,created_at,updated_at,"
                "maximum_liability_usd,global_cap_exempt) "
                "VALUES(?,?,?,?,'reserved',?,NULL,NULL,?,?,?,?)",
                (
                    binding.attempt_id,
                    run,
                    owner,
                    amount,
                    tokens,
                    now,
                    now,
                    liability,
                    int(quota.global_cap_exempt),
                ),
            )
            db.execute(
                "INSERT INTO native_session_attempts_v1 VALUES (?,?,?,?,?,?,'intent',NULL,NULL)",
                (
                    binding.attempt_id,
                    owner,
                    run,
                    _binding_json(binding),
                    claim_id,
                    wire.body_sha256,
                ),
            )

    async def finish(
        self, binding: InferenceBinding, receipt: AttemptReceipt, claim_id: str
    ) -> None:
        from sigma.research_sessions import _estimate_cost

        with ledger._transaction() as db:
            _schema(db)
            row = db.execute(
                "SELECT * FROM native_session_attempts_v1 WHERE attempt_id=?",
                (binding.attempt_id,),
            ).fetchone()
            if row is None or row["claim_id"] != claim_id:
                return
            if row["binding_json"] != _binding_json(binding):
                raise ProjectError("Original native Session claim changed.")
            call = db.execute(
                "SELECT * FROM calls WHERE call_id=?", (binding.attempt_id,)
            ).fetchone()
            if call is None or (call["workspace_id"], call["session_id"]) != (
                row["workspace_id"],
                row["job_id"],
            ):
                raise ProjectError("Original native Session projection changed.")
            digest = _receipt_digest(receipt)
            if row["state"] == "settled":
                if receipt.state == "terminal" and row["receipt_sha"] != digest:
                    db.execute(
                        "UPDATE native_session_attempts_v1 SET state='conflict' WHERE attempt_id=?",
                        (binding.attempt_id,),
                    )
                return
            if row["state"] == "conflict":
                return
            usage = receipt.usage
            amount = (
                _estimate_cost(binding.model, asdict(usage))
                if binding.funding == "sponsored"
                else 0.0
            )
            if not _known(receipt) or amount is None:
                db.execute(
                    "UPDATE calls SET status='unknown',updated_at=? WHERE call_id=?",
                    (ledger._now(), binding.attempt_id),
                )
                db.execute(
                    "UPDATE native_session_attempts_v1 SET state='unknown' WHERE attempt_id=?",
                    (binding.attempt_id,),
                )
                return
            assert usage.input_tokens is not None and usage.output_tokens is not None
            db.execute(
                "UPDATE calls SET status='usage_estimated',amount_usd=?,token_reservation=?,"
                "input_tokens=?,output_tokens=?,updated_at=? WHERE call_id=?",
                (
                    amount,
                    usage.input_tokens + usage.output_tokens,
                    usage.input_tokens,
                    usage.output_tokens,
                    ledger._now(),
                    binding.attempt_id,
                ),
            )
            db.execute(
                "UPDATE native_session_attempts_v1 SET state='settled',receipt_sha=?,receipt_json=? "
                "WHERE attempt_id=?",
                (digest, _receipt_json(receipt), binding.attempt_id),
            )
