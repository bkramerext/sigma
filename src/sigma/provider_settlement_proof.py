"""Read-only proof of a settled admitted research attempt.

Historical observations and imported checkpoints cannot authorize a send.
This is a minimized accounting proof, not proof of accepted domain output.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import ExitStack, closing
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Literal

from sigma import cloud_auth, cloud_research, cloud_workspaces, project_collaboration, projects
from sigma.inference_adapter import InferenceBinding, UsageObservation
from sigma.provider_accounting import maximum_liability, receipt_usage_cost
from sigma.provider_admission import (
    _binding_json,
    _digest,
    _read_frozen_input_policy,
    _read_tariff,
    _receipt_digest,
    _receipt_from_row,
    _units,
)
from sigma.provider_lifecycle import BrowserAuthority, role_fence
from sigma.provider_research_auxiliary import ResearchAuxiliaryIntent


@dataclass(frozen=True)
class ResearchSettlementProof:
    attempt_id: str
    claim_id: str
    wire_sha256: str
    receipt_digest: str
    family: str
    model: str
    effort: str
    funding: str
    usage: UsageObservation
    charged_units: int | None
    # Original single-attempt maximum liability, not a current hold or invoice.
    reserved_liability_units: int | None = None
    # Actual served identity is distinct from the originally requested route.
    observed_served_model: str | None = None
    observed_served_effort: str | None = None


def _read_native_compiler(
    db: sqlite3.Connection,
    *,
    workspace_id: str,
    owner: str,
    locator: str,
    project_id: str,
    session_id: str,
    attempt_id: str,
    claim_id: str,
    wire_sha256: str,
    family: str,
    model: str,
    effort: str,
    cap: tuple[str, int | None, int, int],
    auxiliary: ResearchAuxiliaryIntent,
) -> ResearchSettlementProof | None:
    """Verify a native allowance receipt only for an exact closed compiler slot.

    Caller already matched the original job and frozen cap, and found no
    registered attempt with this ID. Native evidence is not registered tariff
    or hard-bound proof. Never reconstruct it from current provider selection.
    """
    from sigma.inference_adapter import AttemptReceipt
    from sigma.provider_native_session_allowance import _known, _receipt_json
    from sigma.provider_native_session_allowance import _receipt_digest as native_digest
    from sigma.research_sessions import _estimate_cost

    if (
        family != "openai"
        or auxiliary.purpose != "reference_compiler"
        or (auxiliary.project_id, auxiliary.session_id, auxiliary.attempt_id)
        != (project_id, session_id, attempt_id)
        or cap[0] != "metered"
        or cap[1] is None
        or _read_frozen_input_policy(db, workspace_id, session_id) != (True, None)
    ):
        return None
    slot = db.execute(
        "SELECT session_id,owner,workspace_id,project_id,locator,task_id,"
        "purpose,context_sha256,process_epoch,closed "
        "FROM admitted_research_auxiliary_intents_v1 WHERE attempt_id=?",
        (attempt_id,),
    ).fetchone()
    if (
        slot is None
        or tuple(slot)[:8]
        != (
            session_id,
            owner,
            workspace_id,
            project_id,
            locator,
            auxiliary.task_id,
            auxiliary.purpose,
            auxiliary.context_sha256,
        )
        or not slot["process_epoch"]
        or slot["closed"] != 1
    ):
        return None
    native = db.execute(
        "SELECT * FROM native_session_attempts_v1 WHERE attempt_id=?", (attempt_id,)
    ).fetchone()
    if (
        native is None
        or (native["workspace_id"], native["job_id"], native["claim_id"], native["wire_sha"])
        != (workspace_id, session_id, claim_id, wire_sha256)
        or native["state"] != "settled"
        or not native["receipt_sha"]
        or not native["receipt_json"]
        or not claim_id
        or len(wire_sha256) != 64
        or any(char not in "0123456789abcdef" for char in wire_sha256)
    ):
        return None
    binding = InferenceBinding(**json.loads(native["binding_json"]))
    if (
        _binding_json(binding) != native["binding_json"]
        or (binding.owner, binding.project, binding.operation_id, binding.attempt_id)
        != (owner, project_id, session_id, attempt_id)
        or (binding.family, binding.model, binding.effort) != (family, model, effort)
        or binding.effective_openai_mode() != "chatgpt"
        or binding.reasoning_mode != "standard"
        or (binding.kind, binding.funding)
        not in (("chatgpt", "personal"), ("chatgpt_sponsored", "sponsored"))
    ):
        return None
    raw = json.loads(native["receipt_json"])
    usage = UsageObservation(**raw.pop("usage"))
    receipt = AttemptReceipt(usage=usage, **raw)
    if (
        not _known(receipt)
        or usage.invalid is not False
        or receipt.http_status != 200
        or receipt.observed_effective_mode is not None
        or receipt.observed_served_model is not None
        or receipt.observed_served_effort is not None
        or usage.cache_write_input_tokens is not None
        or _receipt_json(receipt) != native["receipt_json"]
        or native_digest(receipt) != native["receipt_sha"]
    ):
        return None
    incoming, outgoing = usage.input_tokens, usage.output_tokens
    assert incoming is not None and outgoing is not None
    if (
        incoming + outgoing > cap[3]
        or (
            usage.cached_input_tokens is not None
            and (
                type(usage.cached_input_tokens) is not int
                or not 0 <= usage.cached_input_tokens <= incoming
            )
        )
        or (
            usage.reasoning_output_tokens is not None
            and (
                type(usage.reasoning_output_tokens) is not int
                or not 0 <= usage.reasoning_output_tokens <= outgoing
            )
        )
    ):
        return None
    call = db.execute(
        "SELECT workspace_id,session_id,status,input_tokens,output_tokens,token_reservation,"
        "amount_usd,maximum_liability_usd FROM calls WHERE call_id=?",
        (attempt_id,),
    ).fetchone()
    if call is None or tuple(call)[:6] != (
        workspace_id,
        session_id,
        "usage_estimated",
        incoming,
        outgoing,
        incoming + outgoing,
    ):
        return None
    if binding.funding == "personal":
        if call["amount_usd"] != 0 or call["maximum_liability_usd"] != 0:
            return None
        charge = liability = None
    else:
        amount = _estimate_cost(binding.model, json.loads(native["receipt_json"])["usage"])
        if amount is None or call["amount_usd"] != amount:
            return None
        charge = cloud_research._usd_units(amount)
        liability = cloud_research._usd_units(call["maximum_liability_usd"])
        if not 0 <= charge <= liability <= cap[1]:
            return None
    count = db.execute(
        "SELECT COUNT(*) FROM calls WHERE workspace_id=? AND session_id=?",
        (workspace_id, session_id),
    ).fetchone()[0]
    if not 0 < count <= cap[2]:
        return None
    return ResearchSettlementProof(
        attempt_id,
        claim_id,
        wire_sha256,
        native["receipt_sha"],
        family,
        model,
        effort,
        binding.funding,
        usage,
        charge,
        reserved_liability_units=liability,
    )


def _read(
    db: sqlite3.Connection,
    *,
    workspace_id: str,
    owner: str,
    locator: str,
    project_id: str,
    session_id: str,
    attempt_id: str,
    claim_id: str,
    wire_sha256: str,
    family: str,
    model: str,
    effort: str,
    cap: tuple[str, int | None, int, int],
    auxiliary: ResearchAuxiliaryIntent | None = None,
) -> ResearchSettlementProof | None:
    job = db.execute(
        "SELECT a.owner,a.workspace_id,a.project_id,a.project_relpath,a.idempotency_key,"
        "j.workspace_id,j.project_id,j.project_relpath,j.idempotency_key,j.job_kind,j.session_slot "
        "FROM admitted_research_jobs_v1 a JOIN jobs j ON j.session_id=a.session_id "
        "WHERE a.session_id=?",
        (session_id,),
    ).fetchone()
    if (
        job is None
        or tuple(job)[:4] != (owner, workspace_id, project_id, locator)
        or not job[4]
        or tuple(job)[5:] != (workspace_id, project_id, locator, job[4], "research", 1)
    ):
        return None
    saved_cap = db.execute(
        "SELECT cost_scope,cost_limit_units,call_limit,token_limit FROM provider_job_caps_v1 "
        "WHERE workspace_id=? AND job_id=?",
        (workspace_id, session_id),
    ).fetchone()
    if saved_cap is None or tuple(saved_cap) != cap:
        return None
    row = db.execute(
        "SELECT * FROM provider_attempts_v1 WHERE attempt_id=?",
        (attempt_id,),
    ).fetchone()
    if (
        row is None
        and auxiliary is not None
        and db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='native_session_attempts_v1'"
        ).fetchone()
    ):
        return _read_native_compiler(
            db,
            workspace_id=workspace_id,
            owner=owner,
            locator=locator,
            project_id=project_id,
            session_id=session_id,
            attempt_id=attempt_id,
            claim_id=claim_id,
            wire_sha256=wire_sha256,
            family=family,
            model=model,
            effort=effort,
            cap=cap,
            auxiliary=auxiliary,
        )
    if (
        row is None
        or row["workspace_id"] != workspace_id
        or row["job_id"] != session_id
        or row["operation_id"] != session_id
        or row["claim_id"] != claim_id
        or row["wire_sha"] != wire_sha256
        or (row["family"], row["model"], row["effort"]) != (family, model, effort)
        or row["state"] != "settled"
        or row["conflict"] != 0
        or type(row["wire_bytes"]) is not int
        or row["wire_bytes"] <= 0
        or type(row["input_bound"]) is not int
        or row["input_bound"] <= 0
        or (family != "gateway" and row["wire_bytes"] > row["input_bound"])
        or type(row["output_bound"]) is not int
        or row["output_bound"] < 1
        or not row["receipt_digest"]
    ):
        return None
    # A compiler/curation attempt cannot serve as an accepted role proof.
    # An auxiliary proof requires its exact closed durable semantic slot.
    auxiliary_row = None
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' "
        "AND name='admitted_research_auxiliary_intents_v1'"
    ).fetchone():
        auxiliary_row = db.execute(
            "SELECT session_id,owner,workspace_id,project_id,locator,task_id,"
            "purpose,context_sha256,process_epoch,closed "
            "FROM admitted_research_auxiliary_intents_v1 WHERE attempt_id=?",
            (attempt_id,),
        ).fetchone()
    if auxiliary is None:
        if auxiliary_row is not None:
            return None
    elif (
        auxiliary_row is None
        or (auxiliary.session_id, auxiliary.project_id, auxiliary.attempt_id)
        != (session_id, project_id, attempt_id)
        or tuple(auxiliary_row)[:8]
        != (
            session_id,
            owner,
            workspace_id,
            project_id,
            locator,
            auxiliary.task_id,
            auxiliary.purpose,
            auxiliary.context_sha256,
        )
        or not auxiliary_row["process_epoch"]
        or auxiliary_row["closed"] != 1
    ):
        return None
    snapshot = db.execute(
        "SELECT binding_json,session_generation FROM provider_binding_evidence_v1 "
        "WHERE attempt_id=?",
        (attempt_id,),
    ).fetchone()
    if snapshot is None or not snapshot["session_generation"]:
        return None
    binding = InferenceBinding(**json.loads(snapshot["binding_json"]))
    if (
        (binding.owner, binding.project, binding.operation_id, binding.attempt_id)
        != (owner, project_id, session_id, attempt_id)
        or (binding.family, binding.model, binding.effort) != (family, model, effort)
        or (binding.kind, binding.funding) != (row["kind"], row["funding"])
        or _binding_json(binding) != snapshot["binding_json"]
        or _digest(binding) != row["binding_digest"]
    ):
        return None
    if binding.family == "gateway":
        # The sidecar belongs to the exact physical receipt, not the latest
        # receipt for this attempt or the currently selected provider.
        receipt_row = db.execute(
            "SELECT r.*,g.cache_write_input_tokens,g.observed_served_model,g.observed_served_effort "
            "FROM provider_receipt_evidence_v1 r JOIN provider_receipt_gateway_evidence_v1 g "
            "ON g.attempt_id=r.attempt_id AND g.digest=r.digest "
            "WHERE r.attempt_id=? AND r.digest=?",
            (attempt_id, row["receipt_digest"]),
        ).fetchone()
    else:
        # Legacy ledgers need not contain a gateway sidecar table at all.
        receipt_row = db.execute(
            "SELECT * FROM provider_receipt_evidence_v1 WHERE attempt_id=? AND digest=?",
            (attempt_id, row["receipt_digest"]),
        ).fetchone()
    if receipt_row is None or receipt_row["state"] != "terminal" or receipt_row["invalid"] != 0:
        return None
    incoming, outgoing = receipt_row["input_tokens"], receipt_row["output_tokens"]
    cached = receipt_row["cached_input_tokens"]
    reasoning = receipt_row["reasoning_output_tokens"]
    if (
        type(incoming) is not int
        or type(outgoing) is not int
        or not 0 <= incoming <= row["input_bound"]
        or not 0 <= outgoing <= row["output_bound"]
        or (cached is not None and (type(cached) is not int or not 0 <= cached <= incoming))
        or (
            reasoning is not None and (type(reasoning) is not int or not 0 <= reasoning <= outgoing)
        )
        or (incoming, outgoing, incoming + outgoing)
        != (row["observed_input"], row["observed_output"], row["token_hold"])
    ):
        return None
    # Reconstruct the exact authenticated physical terminal receipt using
    # admission's legacy-compatible canonicalization. The requested Mode is
    # intent, never evidence that Pro actually ran.
    try:
        receipt = _receipt_from_row(receipt_row)
    except cloud_research.CloudResearchUnavailable:
        return None
    if (binding.reasoning_mode == "pro" and receipt.observed_effective_mode != "pro") or (
        binding.reasoning_mode != "pro" and receipt.observed_effective_mode is not None
    ):
        return None
    usage = receipt.usage
    digest = _receipt_digest(receipt)
    if digest != row["receipt_digest"]:
        return None
    charge = row["charged_units"]
    if binding.funding == "personal":
        if (
            cap[0] != "metered"
            or charge is not None
            or row["tariff"] is not None
            or row["held_units"] is not None
        ):
            return None
    else:
        tariff = _read_tariff(row["tariff"])
        measured = receipt_usage_cost(tariff, binding, receipt)
        if (
            measured is None
            or type(charge) is not int
            or charge != _units(measured)
            or type(row["held_units"]) is not int
            or row["held_units"]
            != _units(maximum_liability(tariff, row["input_bound"], row["output_bound"]))
            or not 0 <= charge <= row["held_units"]
            or cap[1] is None
            or row["held_units"] > cap[1]
        ):
            return None
    call = db.execute(
        "SELECT workspace_id,session_id,status,input_tokens,output_tokens,token_reservation,"
        "amount_usd,maximum_liability_usd FROM calls WHERE call_id=?",
        (attempt_id,),
    ).fetchone()
    sponsor_amount = (
        charge / cloud_research.USD_UNITS
        if binding.funding == "sponsored" and charge is not None
        else 0
    )
    if call is None or tuple(call) != (
        workspace_id,
        session_id,
        "usage_estimated",
        incoming,
        outgoing,
        incoming + outgoing,
        sponsor_amount,
        row["held_units"] / cloud_research.USD_UNITS if binding.funding == "sponsored" else 0,
    ):
        return None
    return ResearchSettlementProof(
        attempt_id,
        claim_id,
        wire_sha256,
        digest,
        family,
        model,
        effort,
        binding.funding,
        usage,
        charge,
        reserved_liability_units=row["held_units"],
        observed_served_model=receipt.observed_served_model,
        observed_served_effort=receipt.observed_served_effort,
    )


@dataclass(frozen=True)
class OriginalRunAttempt:
    attempt_id: str
    state: Literal["settled", "unknown", "intent", "unverified"]
    settlement: ResearchSettlementProof | None = None
    auxiliary_purpose: Literal["reference_compiler", "obligation_curation"] | None = None
    auxiliary_task_id: str | None = None
    auxiliary_context_sha256: str | None = None


@dataclass(frozen=True)
class OriginalRunProof:
    job_status: str
    attempts: tuple[OriginalRunAttempt, ...]
    cumulative_input_limit: int | None = None
    input_policy_present: bool = False

    @property
    def clean(self) -> bool:
        return (
            self.job_status in ("terminal", "paused", "interrupted")
            and bool(self.attempts)
            and all(
                item.state == "settled" and item.settlement is not None for item in self.attempts
            )
        )


def _original_envelope_allows(
    cap: tuple[str, int | None, int, int],
    input_limit: int | None,
    attempt_count: int,
    settled: list[tuple[int, int, ResearchSettlementProof]],
) -> bool:
    """Check original per-call reservations and aggregate verified consumption.

    Bounds were held per physical claim, then released on settlement. Do not
    sum all historical maxima as if all calls were simultaneously in flight.
    Unsettled attempts cannot make the caller's original-run proof clean.
    """
    scope, dollar_units, call_limit, token_limit = cap
    if attempt_count > call_limit:
        return False
    total_input = total_tokens = total_units = 0
    for input_bound, output_bound, proof in settled:
        incoming, outgoing = proof.usage.input_tokens, proof.usage.output_tokens
        charge = proof.charged_units
        if (
            type(input_bound) is not int
            or input_bound < 1
            or type(output_bound) is not int
            or output_bound < 1
            or input_bound + output_bound > token_limit
            or (input_limit is not None and input_bound > input_limit)
            or type(incoming) is not int
            or not 0 <= incoming <= input_bound
            or type(outgoing) is not int
            or not 0 <= outgoing <= output_bound
        ):
            return False
        if charge is None:
            if proof.funding != "personal" or scope != "metered":
                return False
        elif (
            proof.funding == "personal"
            or type(charge) is not int
            or charge < 0
            or dollar_units is None
        ):
            return False
        else:
            total_units += charge
        total_input += incoming
        total_tokens += incoming + outgoing
    return (
        total_tokens <= token_limit
        and (input_limit is None or total_input <= input_limit)
        and (dollar_units is None or total_units <= dollar_units)
    )


def _read_original_run(
    db: sqlite3.Connection,
    *,
    project_id: str,
    session_id: str,
    idempotency_key: str | None,
    required_workspace_id: str | None = None,
) -> OriginalRunProof | None:
    markers = db.execute(
        "SELECT a.owner,a.workspace_id,a.project_id,a.project_relpath,a.idempotency_key,"
        "j.workspace_id,j.project_id,j.project_relpath,j.idempotency_key,j.job_kind,"
        "j.session_slot,j.status "
        "FROM admitted_research_jobs_v1 a JOIN jobs j ON j.session_id=a.session_id "
        "WHERE a.session_id=? LIMIT 2",
        (session_id,),
    ).fetchall()
    if len(markers) != 1:
        return None
    marker = markers[0]
    owner, workspace_id, original_project, locator, key = tuple(marker)[:5]
    if (
        not all(isinstance(value, str) and value for value in (owner, workspace_id, locator, key))
        or original_project != project_id
        or (required_workspace_id is not None and workspace_id != required_workspace_id)
        or (idempotency_key is not None and key != idempotency_key)
        or tuple(marker)[5:11] != (workspace_id, project_id, locator, key, "research", 1)
    ):
        return None
    # Session IDs are global. A foreign cap row for the same ID is not a
    # second valid history, even when the original workspace has a clean row.
    for table in (
        "provider_job_caps_v1",
        "provider_job_input_caps_v1",
        "provider_job_input_policy_v1",
    ):
        if (
            db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone()
            and db.execute(
                f"SELECT 1 FROM {table} WHERE job_id=? AND workspace_id IS NOT ? LIMIT 1",
                (session_id, workspace_id),
            ).fetchone()
        ):
            return None
    saved_cap = db.execute(
        "SELECT cost_scope,cost_limit_units,call_limit,token_limit FROM provider_job_caps_v1 "
        "WHERE workspace_id=? AND job_id=?",
        (workspace_id, session_id),
    ).fetchone()
    if saved_cap is None:
        return None
    scope, units, calls, tokens = tuple(saved_cap)
    if (
        scope not in ("metered", "all_provider")
        or (units is None and scope != "metered")
        or (units is not None and (type(units) is not int or units < 0))
        or type(calls) is not int
        or calls < 1
        or type(tokens) is not int
        or tokens < 1
    ):
        return None
    cap = (scope, units, calls, tokens)
    input_policy_present, input_limit = _read_frozen_input_policy(db, workspace_id, session_id)
    # Include both ledger projections and every auxiliary slot, even if one
    # projection is missing. A missing/zero-send slot cannot prove clean history.
    ids = {
        row[0]
        for row in db.execute(
            "SELECT call_id FROM calls WHERE session_id=? "
            "UNION SELECT attempt_id FROM provider_attempts_v1 WHERE job_id=? OR operation_id=?",
            (session_id, session_id, session_id),
        )
    }
    auxiliary_rows = {}
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' "
        "AND name='admitted_research_auxiliary_intents_v1'"
    ).fetchone():
        auxiliary_rows = {
            row["attempt_id"]: row
            for row in db.execute(
                "SELECT * FROM admitted_research_auxiliary_intents_v1 WHERE session_id=?",
                (session_id,),
            )
        }
        ids.update(auxiliary_rows)
    attempts = []
    settled: list[tuple[int, int, ResearchSettlementProof]] = []
    for attempt_id in sorted(ids):
        detail = db.execute(
            "SELECT * FROM provider_attempts_v1 WHERE attempt_id=?", (attempt_id,)
        ).fetchone()
        call = db.execute(
            "SELECT workspace_id,session_id,status FROM calls WHERE call_id=?", (attempt_id,)
        ).fetchone()
        if (
            detail is None
            or call is None
            or (detail["workspace_id"], detail["job_id"], detail["operation_id"])
            != (workspace_id, session_id, session_id)
            or tuple(call)[:2] != (workspace_id, session_id)
            or detail["conflict"] != 0
        ):
            attempts.append(OriginalRunAttempt(attempt_id, "unverified"))
            continue
        state = detail["state"]
        if state == "unknown" and call["status"] == "unknown":
            attempts.append(OriginalRunAttempt(attempt_id, "unknown"))
            continue
        if state == "intent" and call["status"] == "reserved":
            attempts.append(OriginalRunAttempt(attempt_id, "intent"))
            continue
        auxiliary = None
        raw = auxiliary_rows.get(attempt_id)
        if raw is not None:
            auxiliary = ResearchAuxiliaryIntent(
                locator,
                project_id,
                session_id,
                raw["task_id"],
                attempt_id,
                raw["purpose"],
                raw["context_sha256"],
            )
        proof = _read(
            db,
            workspace_id=workspace_id,
            owner=owner,
            locator=locator,
            project_id=project_id,
            session_id=session_id,
            attempt_id=attempt_id,
            claim_id=detail["claim_id"],
            wire_sha256=detail["wire_sha"],
            family=detail["family"],
            model=detail["model"],
            effort=detail["effort"],
            cap=cap,
            auxiliary=auxiliary,
        )
        if proof is not None:
            settled.append((detail["input_bound"], detail["output_bound"], proof))
        attempts.append(
            OriginalRunAttempt(
                attempt_id,
                "settled",
                proof,
                auxiliary.purpose if auxiliary is not None else None,
                auxiliary.task_id if auxiliary is not None else None,
                auxiliary.context_sha256 if auxiliary is not None else None,
            )
            if proof is not None
            else OriginalRunAttempt(attempt_id, "unverified")
        )
    if not _original_envelope_allows(cap, input_limit, len(ids), settled):
        return None
    return OriginalRunProof(marker["status"], tuple(attempts), input_limit, input_policy_present)


OriginalJobPresence = Literal["present", "absent", "unavailable"]


def _original_job_presence(db: sqlite3.Connection, session_id: str) -> OriginalJobPresence:
    # A local legacy job or orphaned record is still local evidence. Never
    # filter on the current owner/project or the potentially rekeyed copy.
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"jobs", "calls"} <= tables:
        return "unavailable"
    queries = (
        ("jobs", "session_id=?", (session_id,)),
        ("calls", "session_id=?", (session_id,)),
        ("admitted_research_jobs_v1", "session_id=?", (session_id,)),
        ("provider_attempts_v1", "job_id=? OR operation_id=?", (session_id, session_id)),
        ("provider_job_caps_v1", "job_id=?", (session_id,)),
        ("provider_job_input_caps_v1", "job_id=?", (session_id,)),
        ("provider_job_input_policy_v1", "job_id=?", (session_id,)),
        ("admitted_research_auxiliary_intents_v1", "session_id=?", (session_id,)),
    )
    for table, predicate, params in queries:
        if (
            table in tables
            and db.execute(f"SELECT 1 FROM {table} WHERE {predicate} LIMIT 1", params).fetchone()
        ):
            return "present"
    return "absent"


def read_original_job_presence(*, session_id: str) -> OriginalJobPresence:
    """Internal lineage check after source authorization, not an existence API.

    Absent means no matching evidence in the readable initialized ledger,
    not proof of a clean original run. Missing/corrupt ledger is unavailable.
    """
    if not isinstance(session_id, str) or not session_id:
        return "unavailable"
    try:
        uri = cloud_research._database().resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
            db.execute("BEGIN")
            return _original_job_presence(db, session_id)
    except (sqlite3.Error, cloud_research.CloudResearchUnavailable, OSError, ValueError):
        return "unavailable"


def read_original_run_attempts(
    *, project_id: str, session_id: str, idempotency_key: str
) -> OriginalRunProof | None:
    """Internal read after caller authorizes the exact saved source and lineage.

    Uses original durable identity, not the current caller's payer or credentials.
    Never expose the result directly as an API response or treat it as authority
    to send. Caller must also reconcile domain checkpoint identities and output.
    Missing original ledger evidence is not a clean local run.
    """
    if not isinstance(idempotency_key, str) or not idempotency_key:
        return None
    return _read_original_snapshot(
        project_id=project_id, session_id=session_id, idempotency_key=idempotency_key
    )


def read_original_rekeyed_run_attempts(
    *, session_id: str, project_id: str, required_workspace_id: str | None = None
) -> OriginalRunProof | None:
    """Verify known local root lineage after the caller authorizes the saved source.

    Resolves the original key inside the same ledger snapshot; the key and
    original owner are never returned. Not an authorization or existence API.
    A missing, conflicting or unresolved original must not become external
    historical material. The caller must still reconcile saved copy lineage,
    original attempt observations and the effective frozen cap. Monetary
    reporting for a copied root must additionally supply the authorized
    caller workspace, checked against original identity in this snapshot.
    Neither the original workspace nor the original key is exported.
    """
    return _read_original_snapshot(
        project_id=project_id,
        session_id=session_id,
        idempotency_key=None,
        required_workspace_id=required_workspace_id,
    )


def _read_original_snapshot(
    *,
    project_id: str,
    session_id: str,
    idempotency_key: str | None,
    required_workspace_id: str | None = None,
) -> OriginalRunProof | None:
    if not all(isinstance(value, str) and value for value in (project_id, session_id)) or (
        required_workspace_id is not None
        and (not isinstance(required_workspace_id, str) or not required_workspace_id)
    ):
        return None
    try:
        uri = cloud_research._database().resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            return _read_original_run(
                db,
                project_id=project_id,
                session_id=session_id,
                idempotency_key=idempotency_key,
                required_workspace_id=required_workspace_id,
            )
    except (
        sqlite3.Error,
        projects.ProjectError,
        cloud_research.CloudResearchUnavailable,
        InvalidOperation,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        OSError,
        OverflowError,
    ):
        return None


def read_research_settlement(
    *,
    path: str,
    project_id: str,
    session_id: str,
    attempt_id: str,
    claim_id: str,
    wire_sha256: str,
    family: str,
    model: str,
    effort: str,
    budget: tuple[int, int, Literal["all_provider", "metered"], Decimal | None],
) -> ResearchSettlementProof | None:
    """Read a historical role receipt, never an auxiliary attempt."""
    return _read_settlement(
        path=path,
        project_id=project_id,
        session_id=session_id,
        attempt_id=attempt_id,
        claim_id=claim_id,
        wire_sha256=wire_sha256,
        family=family,
        model=model,
        effort=effort,
        budget=budget,
    )


def read_research_auxiliary_settlement(
    intent: ResearchAuxiliaryIntent,
    *,
    claim_id: str,
    wire_sha256: str,
    family: str,
    model: str,
    effort: str,
    budget: tuple[int, int, Literal["all_provider", "metered"], Decimal | None],
    browser: BrowserAuthority | None = None,
) -> ResearchSettlementProof | None:
    """Read exact closed-task accounting evidence, never permission to dispatch.

    Caller separately verifies saved semantic task and accepted output identity.
    """
    return _read_settlement(
        path=intent.path,
        project_id=intent.project_id,
        session_id=intent.session_id,
        attempt_id=intent.attempt_id,
        claim_id=claim_id,
        wire_sha256=wire_sha256,
        family=family,
        model=model,
        effort=effort,
        budget=budget,
        auxiliary=intent,
        browser=browser,
    )


def _read_settlement(
    *,
    path: str,
    project_id: str,
    session_id: str,
    attempt_id: str,
    claim_id: str,
    wire_sha256: str,
    family: str,
    model: str,
    effort: str,
    budget: tuple[int, int, Literal["all_provider", "metered"], Decimal | None],
    auxiliary: ResearchAuxiliaryIntent | None = None,
    browser: BrowserAuthority | None = None,
) -> ResearchSettlementProof | None:
    """Read historical evidence under verified project/workspace and original cap."""
    try:
        with ExitStack() as stack:
            workspace = cloud_workspaces.current()
            principal = cloud_auth.current_principal()
            if (
                workspace is None
                or workspace.guest
                or principal is None
                or principal.subject != workspace.verified_subject
                or principal.email.casefold() != (workspace.email or "").casefold()
            ):
                return None
            if browser is not None:
                if (
                    browser.owner != principal.subject
                    or project_collaboration._current_write_transaction() is not None
                ):
                    return None
                resolved = stack.enter_context(projects.project_read_lock(path))
            else:
                resolved = projects.project_path(path)
            if projects.inspect_project(resolved).project.id != project_id:
                return None
            locator = cloud_research._project_relpath(
                {"project_path": str(resolved)}, workspace.path
            )
            calls, tokens, scope, dollars = budget
            if (
                not locator
                or type(calls) is not int
                or calls < 1
                or type(tokens) is not int
                or tokens < 1
                or scope not in ("all_provider", "metered")
                or (dollars is None and scope != "metered")
                or (
                    dollars is not None
                    and (not isinstance(dollars, Decimal) or not dollars.is_finite() or dollars < 0)
                )
            ):
                return None
            cap = (
                scope,
                cloud_research._ceiling_units(dollars) if dollars is not None else None,
                calls,
                tokens,
            )
            if browser is not None:
                # Match admission lock order: project file -> collaboration DB ->
                # live auth DB -> ledger. No project path/ACL reads after auth.
                membership_db = stack.enter_context(project_collaboration._db())
                membership_db.execute("BEGIN IMMEDIATE")
                project, _ = project_collaboration._membership(membership_db, str(resolved))
                if project["project_id"] != project_id:
                    return None
                live = stack.enter_context(role_fence(browser))
                if (
                    live.principal.subject != principal.subject
                    or live.principal.email.casefold() != principal.email.casefold()
                ):
                    return None
            # Explicit read-only connection: no schema creation, reservation,
            # reconciliation, or accidental creation of a missing database.
            uri = cloud_research._database().resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN")
                return _read(
                    db,
                    workspace_id=workspace.workspace_id,
                    owner=principal.subject,
                    locator=locator,
                    project_id=project_id,
                    session_id=session_id,
                    attempt_id=attempt_id,
                    claim_id=claim_id,
                    wire_sha256=wire_sha256,
                    family=family,
                    model=model,
                    effort=effort,
                    cap=cap,
                    auxiliary=auxiliary,
                )
    except (
        sqlite3.Error,
        projects.ProjectError,
        cloud_research.CloudResearchUnavailable,
        InvalidOperation,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        OSError,
        OverflowError,
    ):
        return None
