"""Managed direct subscription claims; no provider IO or legacy auth lookup.

Called only inside registration's verified credential, role and selection
fences. The sponsored amounts are legacy allowance estimates, not invoice
proof or an assertion of native transport hard token bounds. No startup
activation is performed here.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable
from contextlib import AbstractContextManager, closing, nullcontext
from dataclasses import asdict
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID, uuid4

from sigma import cloud_research as ledger
from sigma.projects import ProjectError
from sigma.provider_admission import FencedQuota
from sigma.provider_lifecycle import BrowserAuthority, FencedRole, locked_job_quota, role_fence
from sigma.provider_project_fence import current_project_admission
from sigma.provider_router import SelectedProvider
from sigma.provider_workspace_operations import (
    MAX_RESULT_BYTES,
    WorkspaceOperation,
    _same_operation,
    verified_workspace,
    workspace_scope_key,
)

_ERROR = ledger.CloudResearchUnavailable

if TYPE_CHECKING:
    from sigma.provider_auxiliary_jobs import AuxiliaryJob
    from sigma.provider_registration import ExecutionBudget


def _schema(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS native_workspace_claims_v1 (
            workspace_id TEXT NOT NULL,
            operation_id TEXT NOT NULL,
            owner TEXT NOT NULL,
            funding TEXT NOT NULL CHECK(funding IN ('personal','sponsored')),
            fingerprint TEXT NOT NULL,
            model TEXT NOT NULL,
            epoch TEXT NOT NULL,
            job_id TEXT UNIQUE,
            call_id TEXT UNIQUE,
            state TEXT NOT NULL,
            receipt_sha TEXT,
            authored_intent TEXT,
            usage_json TEXT,
            reserved_units INTEGER,
            reserved_tokens INTEGER,
            result_text TEXT,
            result_receipt_sha TEXT,
            result_source_text TEXT,
            PRIMARY KEY(workspace_id,operation_id)
        )
    """)
    columns = {row[1] for row in db.execute("PRAGMA table_info(native_workspace_claims_v1)")}
    for column, kind in (
        ("authored_intent", "TEXT"),
        ("usage_json", "TEXT"),
        ("reserved_units", "INTEGER"),
        ("reserved_tokens", "INTEGER"),
        ("result_text", "TEXT"),
        ("result_receipt_sha", "TEXT"),
        ("result_source_text", "TEXT"),
    ):
        if column not in columns:
            db.execute(f"ALTER TABLE native_workspace_claims_v1 ADD COLUMN {column} {kind}")


def _fingerprint(
    selected: SelectedProvider, payload: dict[str, Any], output_tokens: int, authored: str
) -> str:
    # The selected scope includes authorization generation, not raw credentials.
    # The in-memory catalog freshness closure is not authored identity.
    selection = asdict(selected)
    selection.pop("catalog_current", None)
    # Native subscriptions cannot execute Pro. The added Standard default
    # must not change historical native operation fingerprints.
    if selection.get("reasoning_mode") == "standard":
        selection.pop("reasoning_mode")
    return hashlib.sha256(
        json.dumps(
            [selection, payload, output_tokens, authored],
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode()
    ).hexdigest()


def _require_unused(db: sqlite3.Connection, workspace_id: str, operation_id: str) -> None:
    if db.execute(
        "SELECT 1 FROM native_workspace_claims_v1 WHERE workspace_id=? AND operation_id=?",
        (workspace_id, operation_id),
    ).fetchone():
        raise _ERROR("Native operation was already claimed; it cannot be dispatched again.")
    if (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' "
            "AND name='admitted_workspace_operations_v1'"
        ).fetchone()
        and db.execute(
            "SELECT 1 FROM admitted_workspace_operations_v1 WHERE workspace_id=? AND operation_id=?",
            (workspace_id, operation_id),
        ).fetchone()
    ):
        raise _ERROR("Operation already belongs to registered execution.")


def _reserve_allowance(
    db: sqlite3.Connection, quota: FencedQuota, amount: float, tokens: int
) -> None:
    # Pure queries on the existing ledger writer. In particular do NOT call
    # legacy reserve_call, which independently reads auth and model_access.
    units = ledger._usd_units(amount)
    global_cap, user_cap = quota.global_cap_units, quota.user_cap_units
    if (
        units <= 0
        or type(tokens) is not int
        or tokens <= 0
        or type(global_cap) is not int
        or type(user_cap) is not int
    ):
        raise _ERROR("Native Sponsored allowance unavailable.")
    if not quota.global_cap_exempt and (
        ledger._global_call_amount_units_for_window(
            db, quota.global_window_start, include_exempt=quota.include_exempt
        )
        + units
        > global_cap
    ):
        raise _ERROR("Native Sponsored global allowance exhausted.")
    if not quota.unlimited_admin and (
        ledger._user_call_amount_units(db, quota.workspace.workspace_id) + units > user_cap
        or ledger._user_call_tokens(db, quota.workspace.workspace_id) + tokens
        > quota.user_token_budget
    ):
        raise _ERROR("Native Sponsored user allowance exhausted.")


def reserve_native_workspace(
    live: FencedRole,
    selected: SelectedProvider,
    operation_id: str,
    payload: dict[str, Any],
    output_tokens: int,
    *,
    operation: WorkspaceOperation,
) -> ledger.ProviderAttempt:
    """NativeWorkspaceClaim port, under the already-held authoritative writer."""
    try:
        parsed = UUID(operation_id)
        if parsed.version != 4 or str(parsed) != operation_id:
            raise ValueError
    except (ValueError, TypeError, AttributeError) as exc:
        raise ProjectError("Invalid native operation identity.") from exc
    owner = live.principal.subject
    if (
        not live.database.in_transaction
        or selected.scope.owner != owner
        or selected.scope.connection_id != selected.connection_id
        or selected.family != "openai"
        or selected.scope.family != "openai"
        or selected.transport_mode != "chatgpt"
        or getattr(selected, "reasoning_mode", "standard") != "standard"
        or selected.kind not in ("chatgpt", "chatgpt_sponsored")
        or not selected.scope.authorization_generation
        or payload.get("model") != selected.model
        or (isinstance(payload.get("reasoning"), dict) and "mode" in payload["reasoning"])
        or type(output_tokens) is not int
        or output_tokens < 1
    ):
        raise ProjectError("Verified native claim authority changed.")
    funding: Literal["personal", "sponsored"] = (
        "sponsored" if selected.kind == "chatgpt_sponsored" else "personal"
    )
    quota = locked_job_quota(live, owner, funding)
    workspace_id = quota.workspace.workspace_id
    if (
        not isinstance(operation, WorkspaceOperation)
        or operation.workspace_id != workspace_id
        or operation.operation_id != operation_id
        or operation.kind not in ("chat_turn", "chat_supervisor", "lean_analysis")
        or operation.semantic_v2_sha256 is None
    ):
        raise ProjectError("Verified native authored operation changed.")
    scope = workspace_scope_key(workspace_id)
    authored = json.dumps(asdict(operation), sort_keys=True, separators=(",", ":"), allow_nan=False)
    fingerprint = _fingerprint(selected, payload, output_tokens, authored)
    # Retain the old standalone estimate (including its rounding/headroom).
    # Never treat this as a hard wire bound or use it for Personal billing.
    amount, tokens = (
        ledger.standalone_call_reservation(
            selected.model, ledger.provider_request_input_bytes(payload), output_tokens
        )
        if funding == "sponsored"
        else (0.0, 0)
    )
    try:
        with ledger._transaction() as db:
            _schema(db)
            _require_unused(db, workspace_id, operation_id)
            count = db.execute(
                "SELECT COUNT(*) FROM native_workspace_claims_v1 WHERE workspace_id=?",
                (workspace_id,),
            ).fetchone()[0]
            if count >= 10000:
                raise _ERROR("Native operation journal is full.")
            job_id = call_id = None
            if funding == "sponsored":
                _reserve_allowance(db, quota, amount, tokens)
                job_id, call_id = "native:" + uuid4().hex, uuid4().hex
                now = ledger._now()
                db.execute(
                    "INSERT INTO jobs(session_id,workspace_id,project_id,idempotency_key,status,"
                    "created_at,updated_at,project_relpath,process_epoch,session_slot,job_kind)"
                    " VALUES(?,?,?,?,'running',?,?,?,?,0,'auxiliary')",
                    (
                        job_id,
                        workspace_id,
                        scope,
                        "native:" + operation_id,
                        now,
                        now,
                        ".",
                        ledger._PROCESS_EPOCH,
                    ),
                )
                db.execute(
                    "INSERT INTO calls(call_id,session_id,workspace_id,amount_usd,status,"
                    "token_reservation,input_tokens,output_tokens,created_at,updated_at,"
                    "maximum_liability_usd,global_cap_exempt)"
                    " VALUES(?,?,?,?,'reserved',?,NULL,NULL,?,?,?,?)",
                    (
                        call_id,
                        job_id,
                        workspace_id,
                        amount,
                        tokens,
                        now,
                        now,
                        amount,
                        int(quota.global_cap_exempt),
                    ),
                )
            db.execute(
                "INSERT INTO native_workspace_claims_v1(workspace_id,operation_id,owner,funding,"
                "fingerprint,model,epoch,job_id,call_id,state,authored_intent,"
                "reserved_units,reserved_tokens)"
                " VALUES(?,?,?,?,?,?,?,?,?,'reserved',?,?,?)",
                (
                    workspace_id,
                    operation_id,
                    owner,
                    funding,
                    fingerprint,
                    selected.model,
                    ledger._PROCESS_EPOCH,
                    job_id,
                    call_id,
                    authored,
                    ledger._usd_units(amount) if funding == "sponsored" else None,
                    tokens if funding == "sponsored" else None,
                ),
            )
        # Personal gets a settlement handle, not a paid job/call.
        return ledger.ProviderAttempt(
            job_id or "",
            call_id or "",
            selected.model,
            native_claim=(workspace_id, operation_id, owner, fingerprint),
            native_funding=funding,
            native_authored_sha256=hashlib.sha256(authored.encode()).hexdigest(),
        )
    except sqlite3.Error as exc:
        raise _ERROR("Native claim ledger unavailable; no provider call was made.") from exc


def _project_schema(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS native_project_claims_v1 (
            call_id TEXT PRIMARY KEY,
            job_id TEXT NOT NULL UNIQUE,
            workspace_id TEXT NOT NULL,
            owner TEXT NOT NULL,
            project_id TEXT NOT NULL,
            locator TEXT NOT NULL,
            epoch TEXT NOT NULL,
            fingerprint TEXT NOT NULL,
            model TEXT NOT NULL,
            funding TEXT NOT NULL CHECK(funding='sponsored'),
            reserved_units INTEGER NOT NULL,
            reserved_tokens INTEGER NOT NULL,
            global_cap_exempt INTEGER NOT NULL,
            state TEXT NOT NULL,
            receipt_sha TEXT,
            usage_json TEXT
        )
    """)


def _native_auxiliary_schema(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS native_auxiliary_claims_v1 (
            call_id TEXT PRIMARY KEY, job_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
            owner TEXT NOT NULL, project_id TEXT NOT NULL, locator TEXT NOT NULL,
            operation_id TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind='paper'),
            fingerprint TEXT NOT NULL, wire_sha TEXT NOT NULL, model TEXT NOT NULL,
            funding TEXT NOT NULL CHECK(funding IN ('personal','sponsored')),
            reserved_units INTEGER, reserved_tokens INTEGER NOT NULL,
            global_cap_exempt INTEGER NOT NULL, state TEXT NOT NULL,
            receipt_sha TEXT, usage_json TEXT
        )
    """)


def reserve_native_auxiliary_attempt(
    live: FencedRole,
    selected: SelectedProvider,
    job: AuxiliaryJob,
    budget: ExecutionBudget,
    payload: dict[str, Any],
    output_tokens: int,
) -> ledger.ProviderAttempt:
    """Claim native Primary on the exact, already registered paper job."""
    proof = current_project_admission()
    owner = live.principal.subject
    if (
        proof is None
        or proof.owner != owner
        or proof.project_id != job.project_id
        or proof.locator != job.locator
        or proof.execution.kind != "paper"
        or proof.execution.run_id != job.operation_id
        or not live.database.in_transaction
        or job.owner != owner
        or job.kind != "paper"
        or selected.scope.owner != owner
        or selected.scope.connection_id != selected.connection_id
        or selected.family != "openai"
        or selected.scope.family != "openai"
        or selected.transport_mode != "chatgpt"
        or getattr(selected, "reasoning_mode", "standard") != "standard"
        or selected.kind not in ("chatgpt", "chatgpt_sponsored")
        or selected.slot != "primary"
        or not selected.scope.authorization_generation
        or payload.get("model") != selected.model
        or payload.get("reasoning") != {"effort": selected.effort}
        or payload.get("stream") is not True
        or "max_output_tokens" in payload
        or type(output_tokens) is not int
        or output_tokens <= 0
    ):
        raise ProjectError("Verified native paper auxiliary claim changed.")
    funding = "sponsored" if selected.kind == "chatgpt_sponsored" else "personal"
    if budget.cost_limit is None or budget.cost_scope not in ("metered", "all_provider"):
        raise ProjectError("Original paper budget is unavailable.")
    if funding == "personal" and budget.cost_scope == "all_provider":
        raise ProjectError("Paper all-provider dollar cap cannot bound subscription liability.")
    quota = locked_job_quota(live, owner, funding)
    if quota.workspace.workspace_id != job.workspace_id or proof.workspace_id != job.workspace_id:
        raise ProjectError("Native paper auxiliary workspace changed.")
    input_bytes = ledger.provider_request_input_bytes(payload)
    if funding == "sponsored":
        amount, _tokens = ledger.standalone_call_reservation(
            selected.model, input_bytes, output_tokens
        )
        liability, max_tokens = ledger.standalone_call_reservation(
            selected.model, input_bytes, output_tokens
        )
    else:
        amount = liability = 0.0
        max_tokens = input_bytes + output_tokens
    call_id = uuid4().hex
    authored = json.dumps(
        [
            job.job_id,
            job.owner,
            job.workspace_id,
            job.project_id,
            job.locator,
            job.operation_id,
            job.kind,
            budget.call_limit,
            budget.token_limit,
            budget.cost_scope,
            str(budget.cost_limit),
        ],
        sort_keys=True,
        separators=(",", ":"),
    )
    fingerprint = _fingerprint(selected, payload, output_tokens, authored)
    wire_sha = hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    try:
        with ledger._transaction() as db:
            from sigma.provider_admission import _schema as admission_schema

            admission_schema(db)
            _native_auxiliary_schema(db)
            marker = db.execute(
                "SELECT a.owner,a.workspace_id,a.project_id,a.locator,a.operation_id,a.kind,"
                "a.reservation_owner,j.status,j.process_epoch,j.job_kind,j.session_slot,"
                "b.call_limit,b.token_limit,b.cost_scope,b.cost_limit_units "
                "FROM admitted_auxiliary_jobs_v1 a JOIN jobs j ON j.session_id=a.job_id "
                "JOIN admitted_auxiliary_budget_v1 b ON b.job_id=a.job_id WHERE a.job_id=?",
                (job.job_id,),
            ).fetchone()
            expected = (
                owner,
                job.workspace_id,
                job.project_id,
                job.locator,
                job.operation_id,
                "paper",
                job.reservation_owner,
                "running",
                ledger._PROCESS_EPOCH,
                "auxiliary",
                0,
                budget.call_limit,
                budget.token_limit,
                budget.cost_scope,
                ledger._ceiling_units(budget.cost_limit),
            )
            if marker is None or tuple(marker) != expected:
                raise ProjectError("Original admitted paper job or budget changed.")
            from sigma.provider_auxiliary_jobs import _check

            _check(db, job, ("running",))
            # Mirror the exact immutable admitted auxiliary cap for a future
            # registered dispatch. This is a job cap, not a native wire bound.
            cap = db.execute(
                "SELECT cost_scope,cost_limit_units,call_limit,token_limit "
                "FROM provider_job_caps_v1 WHERE workspace_id=? AND job_id=?",
                (job.workspace_id, job.job_id),
            ).fetchone()
            original_cap = (
                budget.cost_scope,
                ledger._ceiling_units(budget.cost_limit),
                budget.call_limit,
                budget.token_limit,
            )
            if cap is None:
                if db.execute(
                    "SELECT 1 FROM calls WHERE session_id=?",
                    (job.job_id,),
                ).fetchone():
                    raise ProjectError("Original paper provider cap requires reconciliation.")
                db.execute(
                    "INSERT INTO provider_job_caps_v1 "
                    "(workspace_id,job_id,cost_scope,cost_limit_units,call_limit,token_limit) "
                    "VALUES(?,?,?,?,?,?)",
                    (job.workspace_id, job.job_id, *original_cap),
                )
            elif tuple(cap) != original_cap:
                raise ProjectError("Original paper provider cap changed.")
            prior = db.execute(
                "SELECT COUNT(*),COALESCE(SUM(token_reservation),0) FROM calls "
                "WHERE session_id=? AND workspace_id=?",
                (job.job_id, job.workspace_id),
            ).fetchone()
            # The registered payer's charged units can differ from the
            # local calls projection (e.g. Google project billing). Count
            # each physical attempt exactly once against the original cap.
            used_rows = db.execute(
                "SELECT c.status,c.amount_usd,c.maximum_liability_usd,"
                "p.attempt_id,p.funding,p.held_units,p.charged_units "
                "FROM calls c LEFT JOIN provider_attempts_v1 p "
                "ON c.call_id=p.attempt_id AND c.workspace_id=p.workspace_id "
                "AND c.session_id=p.job_id WHERE c.session_id=? AND c.workspace_id=?",
                (job.job_id, job.workspace_id),
            ).fetchall()
            used_units = 0
            for row in used_rows:
                if row["attempt_id"] is not None:
                    if row["funding"] == "personal":
                        if (
                            budget.cost_scope != "metered"
                            or row["held_units"] is not None
                            or row["charged_units"] is not None
                        ):
                            raise ProjectError("Original paper subscription liability changed.")
                    elif (
                        type(row["charged_units"]) is not int
                        or type(row["held_units"]) is not int
                        or not 0 <= row["charged_units"] <= row["held_units"]
                    ):
                        raise ProjectError("Original paper registered liability changed.")
                    else:
                        used_units += row["charged_units"]
                else:
                    used_units += ledger._usd_units(
                        max(row["amount_usd"], row["maximum_liability_usd"])
                        if row["status"] in ("reserved", "unknown")
                        else row["amount_usd"]
                    )
            registered_bad = (
                db.execute(
                    "SELECT 1 FROM provider_attempts_v1 p LEFT JOIN calls c "
                    "ON c.call_id=p.attempt_id AND c.workspace_id=p.workspace_id AND c.session_id=p.job_id "
                    "WHERE p.job_id=? AND (c.call_id IS NULL OR p.state!='settled' "
                    "OR p.conflict!=0 OR c.status!='usage_estimated')",
                    (job.job_id,),
                ).fetchone()
                if db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='provider_attempts_v1'"
                ).fetchone()
                else None
            )
            native_bad = db.execute(
                "SELECT 1 FROM native_auxiliary_claims_v1 n LEFT JOIN calls c "
                "ON c.call_id=n.call_id AND c.workspace_id=n.workspace_id AND c.session_id=n.job_id "
                "WHERE n.job_id=? AND (c.call_id IS NULL "
                "OR n.state NOT IN ('intent','unknown','settled','not_dispatched') "
                "OR (n.state='intent' AND c.status!='reserved') "
                "OR (n.state='unknown' AND c.status!='unknown') "
                "OR (n.state='settled' AND c.status!='usage_estimated') "
                "OR (n.state='not_dispatched' AND c.status!='not_dispatched'))",
                (job.job_id,),
            ).fetchone()
            covered = db.execute(
                "SELECT COUNT(*) FROM calls WHERE session_id=? AND workspace_id=? "
                "AND call_id NOT IN (SELECT attempt_id FROM provider_attempts_v1 "
                "WHERE job_id=? AND workspace_id=?) "
                "AND call_id NOT IN (SELECT call_id FROM native_auxiliary_claims_v1 WHERE job_id=?)",
                (job.job_id, job.workspace_id, job.job_id, job.workspace_id, job.job_id),
            ).fetchone()[0]
            if registered_bad or native_bad or covered:
                raise ProjectError("Original paper attempt history requires reconciliation.")
            if prior[0] + 1 > budget.call_limit or prior[1] + max_tokens > budget.token_limit:
                raise ProjectError("Original paper attempt allowance exhausted.")
            if used_units + ledger._usd_units(liability) > ledger._ceiling_units(budget.cost_limit):
                raise ProjectError("Original paper all-provider cost ceiling exhausted.")
            if funding == "sponsored":
                _reserve_allowance(db, quota, liability, max_tokens)
            elif not quota.unlimited_admin and (
                ledger._user_call_tokens(db, job.workspace_id) + max_tokens
                > quota.user_token_budget
            ):
                raise _ERROR("Native Personal user token allowance exhausted.")
            now = ledger._now()
            db.execute(
                "INSERT INTO calls(call_id,session_id,workspace_id,amount_usd,status,"
                "token_reservation,input_tokens,output_tokens,created_at,updated_at,"
                "maximum_liability_usd,global_cap_exempt) "
                "VALUES(?,?,?,?,'reserved',?,NULL,NULL,?,?,?,?)",
                (
                    call_id,
                    job.job_id,
                    job.workspace_id,
                    amount,
                    max_tokens,
                    now,
                    now,
                    liability,
                    int(quota.global_cap_exempt),
                ),
            )
            db.execute(
                "INSERT INTO native_auxiliary_claims_v1 VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,NULL)",
                (
                    call_id,
                    job.job_id,
                    job.workspace_id,
                    owner,
                    job.project_id,
                    job.locator,
                    job.operation_id,
                    "paper",
                    fingerprint,
                    wire_sha,
                    selected.model,
                    funding,
                    ledger._usd_units(liability) if funding == "sponsored" else None,
                    max_tokens,
                    int(quota.global_cap_exempt),
                    "intent",
                ),
            )
        return ledger.ProviderAttempt(
            job.job_id,
            call_id,
            selected.model,
            native_funding=funding,
            native_auxiliary_claim=(job.workspace_id, job.job_id, owner, fingerprint),
        )
    except sqlite3.Error as exc:
        raise _ERROR("Native paper auxiliary claim failed; no provider call was made.") from exc


def settle_native_auxiliary_attempt(
    attempt: ledger.ProviderAttempt,
    *,
    input_tokens: int | None,
    output_tokens: int | None,
    estimated_cost_usd: float | None,
    cached_input_tokens: int | None = None,
) -> None:
    claim = attempt.native_auxiliary_claim
    if claim is None:
        raise _ERROR("Native paper auxiliary receipt identity unavailable.")
    usage = {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cached_input_tokens": cached_input_tokens,
    }
    valid = (
        type(input_tokens) is int
        and input_tokens >= 0
        and type(output_tokens) is int
        and output_tokens >= 0
        and (cached_input_tokens is None or 0 <= cached_input_tokens <= input_tokens)
    )
    with ledger._transaction() as db:
        _native_auxiliary_schema(db)
        row = db.execute(
            "SELECT * FROM native_auxiliary_claims_v1 WHERE call_id=?", (attempt.call_id,)
        ).fetchone()
        if (
            row is None
            or tuple(row[k] for k in ("workspace_id", "job_id", "owner", "fingerprint")) != claim
        ):
            raise _ERROR("Native paper auxiliary claim changed.")
        digest = hashlib.sha256(json.dumps(usage, sort_keys=True).encode()).hexdigest()
        if row["state"] == "settled":
            if row["receipt_sha"] != digest:
                db.execute(
                    "UPDATE native_auxiliary_claims_v1 SET state='conflict' WHERE call_id=?",
                    (attempt.call_id,),
                )
                db.execute("UPDATE calls SET status='unknown' WHERE call_id=?", (attempt.call_id,))
            return
        if (
            row["state"] != "intent"
            or not valid
            or (row["funding"] == "sponsored" and estimated_cost_usd is None)
        ):
            db.execute(
                "UPDATE native_auxiliary_claims_v1 SET state='unknown' WHERE call_id=?",
                (attempt.call_id,),
            )
            db.execute("UPDATE calls SET status='unknown' WHERE call_id=?", (attempt.call_id,))
            return
        assert input_tokens is not None and output_tokens is not None
        amount = estimated_cost_usd if row["funding"] == "sponsored" else 0.0
        db.execute(
            "UPDATE calls SET status='usage_estimated',amount_usd=?,token_reservation=?,"
            "input_tokens=?,output_tokens=?,updated_at=? WHERE call_id=?",
            (
                amount,
                input_tokens + output_tokens,
                input_tokens,
                output_tokens,
                ledger._now(),
                attempt.call_id,
            ),
        )
        db.execute(
            "UPDATE native_auxiliary_claims_v1 SET state='settled',receipt_sha=?,usage_json=? WHERE call_id=?",
            (digest, json.dumps(usage, sort_keys=True), attempt.call_id),
        )
    attempt.settled = True


def finish_native_auxiliary_attempt(attempt: ledger.ProviderAttempt) -> None:
    if attempt.native_auxiliary_claim is None or attempt.settled:
        return
    with ledger._transaction() as db:
        _native_auxiliary_schema(db)
        if attempt.dispatched:
            db.execute(
                "UPDATE native_auxiliary_claims_v1 SET state='unknown' WHERE call_id=? AND state='intent'",
                (attempt.call_id,),
            )
            db.execute(
                "UPDATE calls SET status='unknown',updated_at=? WHERE call_id=? AND status='reserved'",
                (ledger._now(), attempt.call_id),
            )
        else:
            db.execute(
                "UPDATE native_auxiliary_claims_v1 SET state='not_dispatched' WHERE call_id=? AND state='intent'",
                (attempt.call_id,),
            )
            db.execute(
                "UPDATE calls SET status='not_dispatched',amount_usd=0,maximum_liability_usd=0,"
                "token_reservation=0,updated_at=? WHERE call_id=? AND status='reserved'",
                (ledger._now(), attempt.call_id),
            )


def reserve_legacy_project_attempt(
    live: FencedRole,
    selected: SelectedProvider,
    project_id: str,
    path: str,
    payload: dict[str, Any],
    output_tokens: int,
) -> ledger.ProviderAttempt | None:
    """Claim one existing legacy non-session call under its actual live fences.

    Sponsored uses the original standalone allowance, never a synthetic
    wire bound. Personal is verified nonbilling. No workspace operation
    journal, session substitution, or independent ambient auth lookup.
    """
    owner = live.principal.subject
    proof = current_project_admission()
    if (
        proof is None
        or proof.owner != owner
        or proof.project_id != project_id
        or proof.path != path
        or not proof.locator
        or proof.execution.kind == "session"
        or not live.database.in_transaction
        or selected.scope.owner != owner
        or selected.scope.connection_id != selected.connection_id
        or selected.family != "openai"
        or selected.scope.family != "openai"
        or selected.transport_mode != "chatgpt"
        or getattr(selected, "reasoning_mode", "standard") != "standard"
        or selected.kind not in ("chatgpt", "chatgpt_sponsored")
        or not selected.scope.authorization_generation
        or payload.get("model") != selected.model
        or payload.get("reasoning") != {"effort": selected.effort}
        or payload.get("stream") is not True
        or "max_output_tokens" in payload
        or type(output_tokens) is not int
        or output_tokens <= 0
    ):
        raise ProjectError("Verified native project claim changed.")
    funding = "sponsored" if selected.kind == "chatgpt_sponsored" else "personal"
    quota = locked_job_quota(live, owner, funding)
    if quota.workspace.workspace_id != proof.workspace_id:
        raise ProjectError("Verified native project workspace changed.")
    if funding == "personal":
        return None
    amount, tokens = ledger.standalone_call_reservation(
        selected.model, ledger.provider_request_input_bytes(payload), output_tokens
    )
    # Freeze only hashes/identities; never persist the credential or prompt.
    job_id, call_id = "native-project:" + uuid4().hex, uuid4().hex
    identity = ledger.NativeProjectClaimIdentity(
        job_id,
        call_id,
        proof.workspace_id,
        owner,
        project_id,
        proof.locator,
        ledger._PROCESS_EPOCH,
        _fingerprint(
            selected,
            payload,
            output_tokens,
            json.dumps(
                [proof.workspace_id, project_id, proof.locator, asdict(proof.execution)],
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            ),
        ),
        ledger._usd_units(amount),
        tokens,
        quota.global_cap_exempt,
    )
    try:
        with ledger._transaction() as db:
            _project_schema(db)
            _reserve_allowance(db, quota, amount, tokens)
            now = ledger._now()
            db.execute(
                "INSERT INTO jobs(session_id,workspace_id,project_id,idempotency_key,status,"
                "created_at,updated_at,project_relpath,process_epoch,session_slot,job_kind)"
                " VALUES(?,?,?,?,'running',?,?,?,?,0,'auxiliary')",
                (
                    job_id,
                    identity.workspace_id,
                    identity.project_id,
                    job_id,
                    now,
                    now,
                    identity.locator,
                    identity.epoch,
                ),
            )
            db.execute(
                "INSERT INTO calls(call_id,session_id,workspace_id,amount_usd,status,"
                "token_reservation,input_tokens,output_tokens,created_at,updated_at,"
                "maximum_liability_usd,global_cap_exempt)"
                " VALUES(?,?,?,?,'reserved',?,NULL,NULL,?,?,?,?)",
                (
                    call_id,
                    job_id,
                    identity.workspace_id,
                    amount,
                    tokens,
                    now,
                    now,
                    amount,
                    int(identity.global_cap_exempt),
                ),
            )
            db.execute(
                "INSERT INTO native_project_claims_v1(call_id,job_id,workspace_id,owner,"
                "project_id,locator,epoch,fingerprint,model,funding,reserved_units,reserved_tokens,"
                "global_cap_exempt,state) VALUES(?,?,?,?,?,?,?,?,?,'sponsored',?,?,?,'reserved')",
                (
                    call_id,
                    job_id,
                    identity.workspace_id,
                    identity.owner,
                    identity.project_id,
                    identity.locator,
                    identity.epoch,
                    identity.fingerprint,
                    selected.model,
                    identity.reserved_units,
                    identity.reserved_tokens,
                    int(identity.global_cap_exempt),
                ),
            )
        return ledger.ProviderAttempt(
            job_id,
            call_id,
            selected.model,
            native_funding="sponsored",
            native_project_claim=identity,
        )
    except sqlite3.Error as exc:
        raise _ERROR("Native project claim ledger unavailable; no provider call was made.") from exc


def _original_project_rows(
    db: sqlite3.Connection,
    attempt: ledger.ProviderAttempt,
    *,
    historical_epoch: str | None = None,
) -> tuple[sqlite3.Row, sqlite3.Row, sqlite3.Row]:
    claim = attempt.native_project_claim
    if (
        claim is None
        or attempt.native_claim is not None
        or attempt.native_funding != "sponsored"
        or (attempt.job_id, attempt.call_id) != (claim.job_id, claim.call_id)
        or claim.epoch != (ledger._PROCESS_EPOCH if historical_epoch is None else historical_epoch)
    ):
        raise _ERROR("Original native project claim identity unavailable.")
    marker = db.execute(
        "SELECT * FROM native_project_claims_v1 WHERE call_id=?", (attempt.call_id,)
    ).fetchone()
    job = db.execute("SELECT * FROM jobs WHERE session_id=?", (attempt.job_id,)).fetchone()
    call = db.execute("SELECT * FROM calls WHERE call_id=?", (attempt.call_id,)).fetchone()
    if (
        marker is None
        or job is None
        or call is None
        or tuple(
            marker[key]
            for key in (
                "job_id",
                "workspace_id",
                "owner",
                "project_id",
                "locator",
                "epoch",
                "fingerprint",
                "model",
                "funding",
                "reserved_units",
                "reserved_tokens",
                "global_cap_exempt",
            )
        )
        != (
            attempt.job_id,
            claim.workspace_id,
            claim.owner,
            claim.project_id,
            claim.locator,
            claim.epoch,
            claim.fingerprint,
            attempt.model,
            "sponsored",
            claim.reserved_units,
            claim.reserved_tokens,
            int(claim.global_cap_exempt),
        )
        or tuple(
            job[key]
            for key in (
                "workspace_id",
                "project_id",
                "project_relpath",
                "process_epoch",
                "idempotency_key",
                "job_kind",
                "session_slot",
            )
        )
        != (
            claim.workspace_id,
            claim.project_id,
            claim.locator,
            claim.epoch,
            attempt.job_id,
            "auxiliary",
            0,
        )
        or (call["workspace_id"], call["session_id"], call["global_cap_exempt"])
        != (claim.workspace_id, attempt.job_id, int(claim.global_cap_exempt))
        or ledger._usd_units(call["maximum_liability_usd"]) != claim.reserved_units
    ):
        raise _ERROR("Original native project reservation changed.")
    return marker, job, call


def _original_rows(
    db: sqlite3.Connection,
    attempt: ledger.ProviderAttempt,
    *,
    historical_epoch: str | None = None,
):
    if attempt.native_project_claim is not None:
        if historical_epoch is not None:
            raise _ERROR("Project claim has no workspace result replay.")
        return _original_project_rows(db, attempt)
    # Only the authenticated read path can use a historical epoch.
    epoch = ledger._PROCESS_EPOCH if historical_epoch is None else historical_epoch
    if attempt.native_claim is None or attempt.native_funding not in ("personal", "sponsored"):
        raise _ERROR("Native claim identity unavailable.")
    workspace_id, operation_id, owner, fingerprint = attempt.native_claim
    marker = db.execute(
        "SELECT * FROM native_workspace_claims_v1 WHERE workspace_id=? AND operation_id=?",
        (workspace_id, operation_id),
    ).fetchone()
    if (
        marker is None
        or not isinstance(marker["authored_intent"], str)
        or not marker["authored_intent"]
        or hashlib.sha256(marker["authored_intent"].encode()).hexdigest()
        != attempt.native_authored_sha256
        or (
            marker["funding"],
            marker["owner"],
            marker["fingerprint"],
            marker["model"],
            marker["epoch"],
            marker["job_id"],
            marker["call_id"],
        )
        != (
            attempt.native_funding,
            owner,
            fingerprint,
            attempt.model,
            epoch,
            attempt.job_id or None,
            attempt.call_id or None,
        )
    ):
        raise _ERROR("Original native claim identity changed.")
    if attempt.native_funding == "personal":
        if (
            attempt.job_id
            or attempt.call_id
            or marker["reserved_units"] is not None
            or marker["reserved_tokens"] is not None
        ):
            raise _ERROR("Personal claim cannot own paid billing rows.")
        return marker, None, None
    job = db.execute("SELECT * FROM jobs WHERE session_id=?", (attempt.job_id,)).fetchone()
    call = db.execute("SELECT * FROM calls WHERE call_id=?", (attempt.call_id,)).fetchone()
    if (
        job is None
        or call is None
        or (
            job["workspace_id"],
            job["idempotency_key"],
            job["process_epoch"],
            job["job_kind"],
            job["project_id"],
            job["session_slot"],
        )
        != (
            workspace_id,
            "native:" + operation_id,
            epoch,
            "auxiliary",
            workspace_scope_key(workspace_id),
            0,
        )
        or job["project_relpath"] != "."
        or (call["workspace_id"], call["session_id"]) != (workspace_id, attempt.job_id)
        or type(marker["reserved_units"]) is not int
        or marker["reserved_units"] <= 0
        or type(marker["reserved_tokens"]) is not int
        or marker["reserved_tokens"] <= 0
        or ledger._usd_units(call["maximum_liability_usd"]) != marker["reserved_units"]
    ):
        raise _ERROR("Original native claim identity changed.")
    return marker, job, call


NativeState = Literal["usage_estimated", "usage_reported", "unknown", "not_dispatched"]


def _closed_projection_matches(
    marker: sqlite3.Row, job: sqlite3.Row | None, call: sqlite3.Row | None
) -> bool:
    """Verify saved receipt and financial projection without repricing."""
    raw = marker["usage_json"]
    if (
        not isinstance(raw, str)
        or hashlib.sha256(raw.encode()).hexdigest() != marker["receipt_sha"]
    ):
        return False
    try:
        state, incoming, outgoing, amount, cached = json.loads(raw)
    except (TypeError, ValueError):
        return False
    if state != marker["state"]:
        return False
    if state in ("usage_reported", "usage_estimated"):
        if (
            type(incoming) is not int
            or incoming < 0
            or type(outgoing) is not int
            or outgoing < 0
            or (cached is not None and (type(cached) is not int or not 0 <= cached <= incoming))
        ):
            return False
    elif state not in ("unknown", "not_dispatched") or any(
        value is not None for value in (incoming, outgoing, amount, cached)
    ):
        return False
    if call is None:
        return state in ("usage_reported", "unknown", "not_dispatched") and amount is None
    if job is None or job["status"] != "terminal" or call["status"] != state:
        return False
    if state == "usage_estimated":
        if type(amount) not in (int, float) or amount < 0:
            return False
        return (
            call["input_tokens"],
            call["output_tokens"],
            call["token_reservation"],
            call["amount_usd"],
        ) == (incoming, outgoing, incoming + outgoing, amount)
    if state == "unknown":
        return (
            call["input_tokens"] is None
            and call["output_tokens"] is None
            and call["token_reservation"] == marker["reserved_tokens"]
            and ledger._usd_units(call["amount_usd"]) == marker["reserved_units"]
        )
    return state == "not_dispatched" and (
        call["input_tokens"] is None
        and call["output_tokens"] is None
        and call["token_reservation"] == 0
        and call["amount_usd"] == 0
    )


def _close(
    db: sqlite3.Connection,
    attempt: ledger.ProviderAttempt,
    state: NativeState,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    amount: float | None = None,
    cached_input_tokens: int | None = None,
) -> None:
    marker, job, call = _original_rows(db, attempt)
    observation = json.dumps(
        [state, input_tokens, output_tokens, amount, cached_input_tokens],
        separators=(",", ":"),
        allow_nan=False,
    )
    receipt = hashlib.sha256(observation.encode()).hexdigest()
    if marker["state"] != "reserved":
        if (
            marker["state"] == state
            and marker["receipt_sha"] == receipt
            and marker["usage_json"] == observation
            and _closed_projection_matches(marker, job, call)
        ):
            return
        raise _ERROR("Original native receipt conflicts with saved evidence.")
    if call is not None:
        if (
            job is None
            or call["status"] != "reserved"
            or job["status"] not in ("running", "stopping")
            or call["input_tokens"] is not None
            or call["output_tokens"] is not None
            or call["token_reservation"] != marker["reserved_tokens"]
            or ledger._usd_units(call["amount_usd"]) != marker["reserved_units"]
        ):
            raise _ERROR("Native reservation requires reconciliation.")
        known = state == "usage_estimated"
        unsent = state == "not_dispatched"
        if known:
            if input_tokens is None or output_tokens is None or amount is None:
                raise _ERROR("Native settlement usage is incomplete.")
            token_hold = input_tokens + output_tokens
        else:
            token_hold = 0 if unsent else call["token_reservation"]
        now = ledger._now()
        db.execute(
            "UPDATE calls SET status=?,amount_usd=?,token_reservation=?,input_tokens=?,"
            "output_tokens=?,updated_at=? WHERE call_id=?",
            (
                state,
                amount if known else 0 if unsent else call["amount_usd"],
                token_hold,
                input_tokens if known else None,
                output_tokens if known else None,
                now,
                attempt.call_id,
            ),
        )
        db.execute(
            "UPDATE jobs SET status='terminal',updated_at=? WHERE session_id=?",
            (now, attempt.job_id),
        )
    elif amount is not None or state == "usage_estimated":
        raise _ERROR("Personal settlement must not estimate Sponsored charges.")
    if attempt.native_project_claim is not None:
        db.execute(
            "UPDATE native_project_claims_v1 SET state=?,receipt_sha=?,usage_json=? WHERE call_id=?",
            (state, receipt, observation, attempt.call_id),
        )
    else:
        assert attempt.native_claim is not None
        db.execute(
            "UPDATE native_workspace_claims_v1 SET state=?,receipt_sha=?,usage_json=? "
            "WHERE workspace_id=? AND operation_id=?",
            (state, receipt, observation, *attempt.native_claim[:2]),
        )


def settle_native_workspace(
    attempt: ledger.ProviderAttempt,
    *,
    input_tokens: int | None,
    output_tokens: int | None,
    estimated_cost_usd: float | None,
    cached_input_tokens: int | None = None,
) -> None:
    """Settle only the frozen original claim, independent of current selection."""
    if not attempt.dispatched:
        raise _ERROR("Native attempt was not dispatched.")
    personal = attempt.native_funding == "personal"
    if personal and estimated_cost_usd is not None:
        raise _ERROR("Personal settlement must not estimate Sponsored charges.")
    known = (
        type(input_tokens) is int
        and input_tokens >= 0
        and type(output_tokens) is int
        and output_tokens >= 0
        and (
            cached_input_tokens is None
            or type(cached_input_tokens) is int
            and 0 <= cached_input_tokens <= input_tokens
        )
        and (personal or estimated_cost_usd is not None)
    )
    if known:
        assert input_tokens is not None and output_tokens is not None
        if input_tokens + output_tokens > 2**63 - 1:
            known = False
        elif not personal:
            assert estimated_cost_usd is not None
            ledger._usd_units(estimated_cost_usd)
    state: NativeState = (
        ("usage_reported" if personal else "usage_estimated") if known else "unknown"
    )
    with ledger._transaction() as db:
        _close(
            db,
            attempt,
            state,
            input_tokens if known else None,
            output_tokens if known else None,
            estimated_cost_usd if known else None,
            cached_input_tokens if known else None,
        )


def finish_native_workspace(attempt: ledger.ProviderAttempt) -> None:
    with ledger._transaction() as db:
        marker, job, call = _original_rows(db, attempt)
        if marker["state"] == "reserved":
            _close(db, attempt, "unknown" if attempt.dispatched else "not_dispatched")
        elif not _closed_projection_matches(marker, job, call):
            raise _ERROR("Original native settlement projection changed.")


def _authored(operation: WorkspaceOperation) -> str:
    return json.dumps(asdict(operation), sort_keys=True, separators=(",", ":"), allow_nan=False)


def _result_digest(marker: sqlite3.Row, text: str, *, source_text: str | None = None) -> str:
    # Commit to original intent, payer, physical claim and verified settlement;
    # a result hash alone cannot prove which execution produced it.
    fields = (
        "workspace_id",
        "operation_id",
        "owner",
        "funding",
        "fingerprint",
        "model",
        "epoch",
        "job_id",
        "call_id",
        "authored_intent",
        "reserved_units",
        "reserved_tokens",
        "state",
        "receipt_sha",
        "usage_json",
    )
    return hashlib.sha256(
        json.dumps(
            (
                ["native-chat-result-v1", [marker[name] for name in fields], text]
                if source_text is None
                else [
                    "native-domain-result-v1",
                    [marker[name] for name in fields],
                    source_text,
                    text,
                ]
            ),
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
    ).hexdigest()


def _require_result_settlement(
    marker: sqlite3.Row, job: sqlite3.Row | None, call: sqlite3.Row | None
) -> None:
    expected = "usage_reported" if marker["funding"] == "personal" else "usage_estimated"
    if marker["state"] != expected or not _closed_projection_matches(marker, job, call):
        raise ProjectError("Native operation has no verified terminal usage receipt.")


def _result_text_valid(text: object) -> bool:
    return isinstance(text, str) and bool(text.strip()) and len(text.encode()) <= MAX_RESULT_BYTES


def _require_no_registered_result(db: sqlite3.Connection, operation: WorkspaceOperation) -> None:
    if (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' "
            "AND name='admitted_workspace_operations_v1'"
        ).fetchone()
        and db.execute(
            "SELECT 1 FROM admitted_workspace_operations_v1 "
            "WHERE workspace_id=? AND operation_id=?",
            (operation.workspace_id, operation.operation_id),
        ).fetchone()
    ):
        raise ProjectError("Native and registered operation evidence conflicts.")


def complete_native_workspace(
    browser: BrowserAuthority,
    operation: WorkspaceOperation,
    attempt: ledger.ProviderAttempt,
    *,
    text: str,
) -> dict[str, str]:
    """Publish a trusted server result after successful native settlement.

    No client-supplied receipt, current payer lookup, or provider call.
    The winning in-process claim handle is mandatory for publication.
    """
    if (
        verified_workspace(browser).workspace_id != operation.workspace_id
        or operation.kind != "chat_turn"
        or operation.semantic_v2_sha256 is None
        or attempt.native_claim is None
        or attempt.native_claim[:3]
        != (operation.workspace_id, operation.operation_id, browser.owner)
        or not attempt.dispatched
        or not attempt.settled
        or not _result_text_valid(text)
    ):
        raise ProjectError("Native result publication identity changed.")
    try:
        with role_fence(browser), ledger._transaction() as db:
            _schema(db)
            _require_no_registered_result(db, operation)
            marker, job, call = _original_rows(db, attempt)
            if marker["authored_intent"] != _authored(operation):
                raise ProjectError("Native result publication intent changed.")
            _require_result_settlement(marker, job, call)
            digest = _result_digest(marker, text)
            if marker["result_text"] is not None or marker["result_receipt_sha"] is not None:
                if (marker["result_text"], marker["result_receipt_sha"]) != (text, digest):
                    raise ProjectError("Native result conflicts with saved evidence.")
                return {"text": text}
            total = db.execute(
                "SELECT COALESCE(SUM(COALESCE(length(CAST(result_text AS BLOB)),0)"
                "+COALESCE(length(CAST(result_source_text AS BLOB)),0)),0) "
                "FROM native_workspace_claims_v1 WHERE workspace_id=?",
                (operation.workspace_id,),
            ).fetchone()[0]
            if total + len(text.encode()) > 128_000_000:
                raise ProjectError("Native operation result journal is full.")
            db.execute(
                "UPDATE native_workspace_claims_v1 SET result_text=?,result_receipt_sha=? "
                "WHERE workspace_id=? AND operation_id=?",
                (text, digest, operation.workspace_id, operation.operation_id),
            )
            return {"text": text}
    except (sqlite3.Error, ledger.CloudResearchUnavailable, ValueError, TypeError) as exc:
        raise ProjectError("Native result publication could not be verified.") from exc


def replay_native_workspace(
    browser: BrowserAuthority,
    operation: WorkspaceOperation,
    *,
    resource_fence: Callable[[], AbstractContextManager[None]] = nullcontext,
) -> dict[str, Any] | None:
    """Authorized historical read; never resume or redispatch a native claim.

    A missing operation may proceed to the registered journal; any matching
    native marker without an exact verified result instead blocks execution.
    """
    if verified_workspace(browser).workspace_id != operation.workspace_id:
        raise ProjectError("Native operation authority changed.")
    if operation.kind == "lean_analysis" and resource_fence is nullcontext:
        raise ProjectError("Native Lean replay requires an exact source fence.")
    try:
        with resource_fence(), role_fence(browser):
            path = ledger._database()
            try:
                path.stat()
            except FileNotFoundError:
                return None
            uri = path.resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN")
                if not db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' "
                    "AND name='native_workspace_claims_v1'"
                ).fetchone():
                    return None
                marker = db.execute(
                    "SELECT * FROM native_workspace_claims_v1 "
                    "WHERE workspace_id=? AND operation_id=?",
                    (operation.workspace_id, operation.operation_id),
                ).fetchone()
                if marker is None:
                    return None
                _require_no_registered_result(db, operation)
                if (
                    marker["owner"] != browser.owner
                    or operation.semantic_v2_sha256 is None
                    or not isinstance(marker["authored_intent"], str)
                    or not isinstance(marker["epoch"], str)
                    or not marker["epoch"]
                    or not isinstance(marker["fingerprint"], str)
                    or not marker["fingerprint"]
                    or marker["funding"] not in ("personal", "sponsored")
                ):
                    raise ProjectError("Native operation identity changed.")
                saved = json.loads(marker["authored_intent"])
                if (
                    not isinstance(saved, dict)
                    or not saved.get("semantic_v2_sha256")
                    or not _same_operation(saved, operation)
                ):
                    raise ProjectError("Native operation belongs to a different request.")
                # Revalidate the original projection using its own saved epoch,
                # never the current credential, selection, quota or process.
                attempt = ledger.ProviderAttempt(
                    marker["job_id"] or "",
                    marker["call_id"] or "",
                    marker["model"],
                    native_claim=(
                        operation.workspace_id,
                        operation.operation_id,
                        browser.owner,
                        marker["fingerprint"],
                    ),
                    native_funding=marker["funding"],
                    native_authored_sha256=hashlib.sha256(
                        marker["authored_intent"].encode()
                    ).hexdigest(),
                )
                marker, job, call = _original_rows(db, attempt, historical_epoch=marker["epoch"])
                _require_result_settlement(marker, job, call)
                return _read_result(marker, operation)
    except (
        sqlite3.Error,
        OSError,
        ledger.CloudResearchUnavailable,
        ValueError,
        TypeError,
        IndexError,
        KeyError,
    ) as exc:
        raise ProjectError("Native operation result could not be verified.") from exc


def _domain_result(operation: WorkspaceOperation, text: str, result: object) -> dict[str, Any]:
    if not isinstance(result, dict):
        raise ProjectError("Native domain result is invalid.")
    if operation.kind == "chat_supervisor":
        from sigma.chat_supervisor import parse_assessment

        if result != parse_assessment(text):
            raise ProjectError("Native Supervisor result changed.")
    elif operation.kind == "lean_analysis":
        if (
            set(result) != {"type", "text", "saved", "entry", "sources"}
            or result["type"] != "complete"
            or result["text"] != text
            or type(result["saved"]) is not bool
            or not isinstance(result["sources"], list)
            or not all(isinstance(source, dict) for source in result["sources"])
            or (result["saved"] != (result["entry"] is not None))
            or (
                result["entry"] is not None
                and (
                    not isinstance(result["entry"], dict)
                    or result["entry"].get("id") != operation.operation_id
                    or result["entry"].get("text") != text.strip()
                )
            )
            or result["saved"] != (operation.resource_id != "standalone")
        ):
            raise ProjectError("Native Lean publication result changed.")
    else:
        raise ProjectError("Native domain operation is unsupported.")
    return result


def _encode_domain(result: dict[str, Any]) -> str:
    return json.dumps(
        result, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )


def _read_result(marker: sqlite3.Row, operation: WorkspaceOperation) -> dict[str, Any]:
    encoded = marker["result_text"]
    if not _result_text_valid(encoded):
        raise ProjectError("Native operation has no verified saved result.")
    if operation.kind == "chat_turn":
        if marker["result_receipt_sha"] != _result_digest(marker, encoded):
            raise ProjectError("Native operation has no verified saved result.")
        return {"text": encoded}
    source = marker["result_source_text"]
    if not _result_text_valid(source) or marker["result_receipt_sha"] != _result_digest(
        marker, encoded, source_text=source
    ):
        raise ProjectError("Native domain operation has no verified saved result.")
    result = _domain_result(operation, source, json.loads(encoded))
    if _encode_domain(result) != encoded:
        raise ProjectError("Native domain result is not canonical.")
    return result


def complete_native_domain(
    browser: BrowserAuthority,
    operation: WorkspaceOperation,
    attempt: ledger.ProviderAttempt,
    *,
    text: str,
    publish: Callable[[str], dict[str, Any]],
    resource_fence: Callable[[], AbstractContextManager[None]],
) -> dict[str, Any]:
    """Publish the domain result once, after verified original usage settlement.

    The caller supplies the existing server-side domain publisher, not a
    browser result. Lean's source/dossier fence must include packet freshness.
    Like registered publication, a failure after domain publication but before
    ledger commit blocks replay and cannot authorize another send.
    """
    if (
        verified_workspace(browser).workspace_id != operation.workspace_id
        or operation.kind not in ("chat_supervisor", "lean_analysis")
        or operation.semantic_v2_sha256 is None
        or (operation.kind == "lean_analysis" and resource_fence is nullcontext)
        or attempt.native_claim is None
        or attempt.native_claim[:3]
        != (operation.workspace_id, operation.operation_id, browser.owner)
        or not attempt.dispatched
        or not attempt.settled
        or not _result_text_valid(text)
    ):
        raise ProjectError("Native domain result publication identity changed.")
    try:
        with resource_fence(), role_fence(browser), ledger._transaction() as db:
            _schema(db)
            _require_no_registered_result(db, operation)
            marker, job, call = _original_rows(db, attempt)
            if marker["authored_intent"] != _authored(operation):
                raise ProjectError("Native domain publication intent changed.")
            _require_result_settlement(marker, job, call)
            if any(
                marker[key] is not None
                for key in ("result_text", "result_receipt_sha", "result_source_text")
            ):
                if marker["result_source_text"] != text:
                    raise ProjectError("Native domain result conflicts with saved evidence.")
                return _read_result(marker, operation)
            # Check raw supervisor schema before invoking the trusted publisher.
            if operation.kind == "chat_supervisor":
                from sigma.chat_supervisor import parse_assessment

                parse_assessment(text)
            result = _domain_result(operation, text, publish(text))
            encoded = _encode_domain(result)
            size = len(encoded.encode()) + len(text.encode())
            total = db.execute(
                "SELECT COALESCE(SUM(COALESCE(length(CAST(result_text AS BLOB)),0)"
                "+COALESCE(length(CAST(result_source_text AS BLOB)),0)),0) "
                "FROM native_workspace_claims_v1 WHERE workspace_id=?",
                (operation.workspace_id,),
            ).fetchone()[0]
            if size > MAX_RESULT_BYTES or total + size > 128_000_000:
                raise ProjectError("Native operation result journal is full.")
            digest = _result_digest(marker, encoded, source_text=text)
            db.execute(
                "UPDATE native_workspace_claims_v1 SET result_text=?,result_receipt_sha=?,"
                "result_source_text=? WHERE workspace_id=? AND operation_id=?",
                (encoded, digest, text, operation.workspace_id, operation.operation_id),
            )
            return result
    except (sqlite3.Error, ledger.CloudResearchUnavailable, ValueError, TypeError) as exc:
        raise ProjectError("Native domain publication could not be verified.") from exc


def require_native_session_reservation(
    live: FencedRole, selected: SelectedProvider, session_id: str, call_id: str
) -> None:
    """Check the original legacy Session reservation immediately before send.

    The caller holds the actual credential/project/role/selection fences.
    The existing exclusive Session worker owns dispatch and settlement.
    This is a read-only allowance check, not a new claim or hard wire bound.
    """
    proof = current_project_admission()
    owner = live.principal.subject
    if (
        not session_id
        or not call_id
        or proof is None
        or proof.execution.kind != "session"
        or proof.execution.run_id != session_id
        or proof.owner != owner
        or not proof.locator
        or not live.database.in_transaction
        or selected.scope.owner != owner
        or selected.scope.connection_id != selected.connection_id
        or selected.family != "openai"
        or selected.scope.family != "openai"
        or selected.transport_mode != "chatgpt"
        or getattr(selected, "reasoning_mode", "standard") != "standard"
        or selected.kind not in ("chatgpt", "chatgpt_sponsored")
        or not selected.scope.authorization_generation
    ):
        raise ProjectError("Verified native Session reservation changed.")
    funding = "sponsored" if selected.kind == "chatgpt_sponsored" else "personal"
    quota = locked_job_quota(live, owner, funding)
    if quota.workspace.workspace_id != proof.workspace_id:
        raise ProjectError("Verified native Session workspace changed.")
    try:
        path = ledger._database()
        if not path.exists():
            if funding == "personal":
                return
            raise _ERROR("Original Sponsored Session reservation unavailable.")
        uri = path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            if (
                db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' "
                    "AND name='admitted_research_jobs_v1'"
                ).fetchone()
                and db.execute(
                    "SELECT 1 FROM admitted_research_jobs_v1 WHERE session_id=?",
                    (session_id,),
                ).fetchone()
            ):
                raise _ERROR("Original Session requires bounded execution authority.")
            job = db.execute("SELECT * FROM jobs WHERE session_id=?", (session_id,)).fetchone()
            call = db.execute("SELECT * FROM calls WHERE call_id=?", (call_id,)).fetchone()
            if job is not None and (
                job["workspace_id"],
                job["project_id"],
                job["project_relpath"],
                job["job_kind"],
            ) != (proof.workspace_id, proof.project_id, proof.locator, "research"):
                raise _ERROR("Original native Session job identity changed.")
            # Personal calls have no paid reservation. Earlier Sponsored
            # history may still exist, but never pay for a fresh Personal call.
            if funding == "personal":
                if call is not None:
                    raise _ERROR("Personal Session call conflicts with paid evidence.")
                if (
                    job is not None
                    and db.execute(
                        "SELECT 1 FROM calls WHERE session_id=? AND status='reserved' LIMIT 1",
                        (session_id,),
                    ).fetchone()
                ):
                    raise _ERROR("Original Sponsored reservation requires reconciliation.")
                return
            if (
                job is None
                or call is None
                or job["status"] != "running"
                or job["process_epoch"] != ledger._PROCESS_EPOCH
                or (call["workspace_id"], call["session_id"], call["status"])
                != (proof.workspace_id, session_id, "reserved")
                or call["input_tokens"] is not None
                or call["output_tokens"] is not None
                or type(call["token_reservation"]) is not int
                or call["token_reservation"] <= 0
                or ledger._usd_units(call["amount_usd"]) <= 0
                or ledger._usd_units(call["maximum_liability_usd"])
                < ledger._usd_units(call["amount_usd"])
                or bool(call["global_cap_exempt"]) != quota.global_cap_exempt
            ):
                raise _ERROR("Original Sponsored Session reservation unavailable.")
            ledger._reject_claimed_provider_call(db, call_id)
            global_cap, user_cap = quota.global_cap_units, quota.user_cap_units
            if (
                type(global_cap) is not int
                or type(user_cap) is not int
                or (
                    not quota.global_cap_exempt
                    and ledger._global_call_amount_units_for_window(
                        db, quota.global_window_start, include_exempt=quota.include_exempt
                    )
                    > global_cap
                )
                or (
                    not quota.unlimited_admin
                    and (
                        ledger._user_call_amount_units(db, proof.workspace_id) > user_cap
                        or ledger._user_call_tokens(db, proof.workspace_id)
                        > quota.user_token_budget
                    )
                )
            ):
                raise _ERROR("Original Sponsored Session allowance exhausted.")
    except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
        raise _ERROR("Original native Session reservation could not be verified.") from exc
