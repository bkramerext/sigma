"""B4 durable provider attempt admission on the existing cloud ledger.

Not activated by any domain caller yet. The caller must supply a trusted
credential lifecycle fence, live project authorization, and reviewed pricing
and billable bounds. Never use a browser DTO or imported history as authority.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Literal

from sigma import cloud_research, cloud_workspaces
from sigma.inference_adapter import (
    AttemptReceipt,
    CredentialLease,
    InferenceBinding,
    UsageObservation,
    WireAdmission,
)
from sigma.provider_accounting import (
    CandidateTariff,
    CandidateTariffs,
    ContextRateBand,
    Tariff,
    maximum_liability,
    receipt_usage_cost,
    settlement_cache_tokens,
)

if TYPE_CHECKING:
    from sigma.provider_auxiliary_jobs import AuxiliaryJob
    from sigma.provider_draft_dispatch import DraftDiagnosticClaim
    from sigma.provider_model_test import DiagnosticClaim
    from sigma.provider_research_auxiliary import ResearchAuxiliaryIntent
    from sigma.provider_workspace_operations import WorkspaceJob

_ERROR = cloud_research.CloudResearchUnavailable


class ProviderLimitError(_ERROR):
    """A confirmed admission limit, not a provider transport failure."""

    def __init__(self, provider: str, code: str, message: str) -> None:
        super().__init__(message)
        self.provider = provider
        self.code = code

    def availability(self) -> dict[str, str]:
        return {
            "provider": self.provider,
            "code": self.code,
            "message": str(self),
            "scope": "provider" if self.code == "sponsored_allowance" else "shared",
        }


@dataclass(frozen=True)
class AdmissionPolicy:
    """Trusted per-attempt budget evidence, not client-supplied settings.

    input_bound includes all billable input and overhead. Tariff is already
    the conservative applicable schedule (including context tier). Unsupported
    extra billable categories must fail closed before constructing this policy.
    A subscription has no asserted dollar tariff or dollar cost cap.
    """

    job_id: str
    workspace_id: str
    input_bound: int
    output_bound: int
    call_limit: int
    token_limit: int
    cost_limit: Decimal | None
    tariff: Tariff | CandidateTariffs | None
    complete_billable_bounds: bool
    cost_scope: Literal["all_provider", "metered"] = "all_provider"
    session_generation: str = ""
    project_relpath: str | None = None
    job_kind: Literal["research", "auxiliary", "workspace"] | None = None
    auxiliary_job: AuxiliaryJob | None = None
    research_auxiliary: ResearchAuxiliaryIntent | None = None
    workspace_job: WorkspaceJob | None = None
    cumulative_input_limit: int | None = None
    diagnostic_claim: DiagnosticClaim | DraftDiagnosticClaim | None = None


def _binding_json(binding: InferenceBinding) -> str:
    snapshot = asdict(binding)
    # Preserve existing durable evidence/digests for pre-mode bindings.
    if binding.openai_mode is None:
        snapshot.pop("openai_mode")
    if binding.reasoning_mode == "standard":
        snapshot.pop("reasoning_mode")
    if not getattr(binding, "candidate_models", ()):
        snapshot.pop("candidate_models", None)
    if getattr(binding, "default_candidate_model", None) is None:
        snapshot.pop("default_candidate_model", None)
    return json.dumps(snapshot, sort_keys=True, separators=(",", ":"))


def _digest(binding: InferenceBinding) -> str:
    return hashlib.sha256(_binding_json(binding).encode()).hexdigest()


def _receipt_digest(receipt: AttemptReceipt) -> str:
    snapshot = asdict(receipt)
    # Historical Standard receipts had no effective-mode field.
    if receipt.observed_effective_mode is None:
        snapshot.pop("observed_effective_mode")
    if getattr(receipt, "observed_served_model", None) is None:
        snapshot.pop("observed_served_model", None)
    if getattr(receipt, "observed_served_effort", None) is None:
        snapshot.pop("observed_served_effort", None)
    if getattr(receipt.usage, "cache_write_input_tokens", None) is None:
        snapshot["usage"].pop("cache_write_input_tokens", None)
    return hashlib.sha256(
        json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _receipt_from_row(raw: sqlite3.Row) -> AttemptReceipt:
    """Reconstruct authenticated evidence including original legacy rows."""
    names = set(raw.keys())
    mode = raw["observed_effective_mode"] if "observed_effective_mode" in names else None
    if mode not in (None, "pro"):
        raise _ERROR("Invalid provider receipt mode evidence.")
    usage_fields = {}
    if "cache_write_input_tokens" in names:
        usage_fields["cache_write_input_tokens"] = raw["cache_write_input_tokens"]
    receipt_fields = {}
    for name in ("observed_served_model", "observed_served_effort"):
        if name in names:
            receipt_fields[name] = raw[name]
    # Blue's isolated branch is based before Cyan's shared optional fields.
    # The combined branch has the exact agreed dataclasses and consumes these
    # fields; retain old readers on this isolated branch until integration.
    if "cache_write_input_tokens" not in UsageObservation.__dataclass_fields__:
        usage_fields.clear()
    if "observed_served_model" not in AttemptReceipt.__dataclass_fields__:
        receipt_fields.clear()
    return AttemptReceipt(
        raw["state"],
        UsageObservation(
            raw["input_tokens"],
            raw["output_tokens"],
            raw["cached_input_tokens"],
            raw["reasoning_output_tokens"],
            bool(raw["invalid"]),
            **usage_fields,
        ),
        raw["http_status"],
        observed_effective_mode=mode,
        **receipt_fields,
    )


def _units(amount: Decimal) -> int:
    if not amount.is_finite() or amount < 0:
        raise _ERROR("Invalid provider liability.")
    return cloud_research._money_units(amount, upward=True)


def _encode_tariff(tariff: Tariff) -> dict[str, object]:
    # Preserve byte-for-byte legacy five-field serialization.
    result: dict[str, object] = {
        "revision": tariff.revision,
        "input_rate": str(tariff.input_rate),
        "output_rate": str(tariff.output_rate),
        "cached_input_rate": (
            str(tariff.cached_input_rate) if tariff.cached_input_rate is not None else None
        ),
        "reasoning_output_rate": (
            str(tariff.reasoning_output_rate) if tariff.reasoning_output_rate is not None else None
        ),
    }
    if tariff.cache_write_input_rate is not None:
        result["cache_write_input_rate"] = str(tariff.cache_write_input_rate)
    if tariff.context_bands:
        result["context_bands"] = [
            {
                "min_input_tokens": band.min_input_tokens,
                "input_rate": str(band.input_rate),
                "output_rate": str(band.output_rate),
                "cached_input_rate": str(band.cached_input_rate),
                "reasoning_output_rate": str(band.reasoning_output_rate),
                "cache_write_input_rate": str(band.cache_write_input_rate),
            }
            for band in tariff.context_bands
        ]
    return result


def _decode_tariff(row: dict[str, object]) -> Tariff:
    bands = row.get("context_bands", [])
    if not isinstance(bands, list):
        raise TypeError("Invalid frozen context-band evidence")
    return Tariff(
        str(row["revision"]),
        Decimal(str(row["input_rate"])),
        Decimal(str(row["output_rate"])),
        Decimal(str(row["cached_input_rate"])) if row["cached_input_rate"] is not None else None,
        Decimal(str(row["reasoning_output_rate"]))
        if row["reasoning_output_rate"] is not None
        else None,
        Decimal(str(row["cache_write_input_rate"]))
        if row.get("cache_write_input_rate") is not None
        else None,
        tuple(
            ContextRateBand(
                int(band["min_input_tokens"]),
                Decimal(str(band["input_rate"])),
                Decimal(str(band["output_rate"])),
                Decimal(str(band["cached_input_rate"])),
                Decimal(str(band["reasoning_output_rate"])),
                Decimal(str(band["cache_write_input_rate"])),
            )
            for band in bands
        ),
    )


def _tariff_json(tariff: Tariff | CandidateTariffs | None) -> str | None:
    if tariff is None:
        return None
    if isinstance(tariff, CandidateTariffs):
        data = {
            "kind": "candidate_tariffs_v1",
            "revision": tariff.revision,
            "candidates": [
                {"model": item.model, "effort": item.effort, "tariff": _encode_tariff(item.tariff)}
                for item in tariff.candidates
            ],
        }
    else:
        data = _encode_tariff(tariff)
    return json.dumps(data, sort_keys=True)


def _read_tariff(raw: str | None) -> Tariff | CandidateTariffs | None:
    if raw is None:
        return None
    row = json.loads(raw)
    if row.get("kind") == "candidate_tariffs_v1":
        return CandidateTariffs(
            row["revision"],
            tuple(
                CandidateTariff(item["model"], item["effort"], _decode_tariff(item["tariff"]))
                for item in row["candidates"]
            ),
        )
    if "kind" in row:
        raise ValueError("Unknown frozen tariff kind")
    return _decode_tariff(row)


def _input_cap_schema(db: sqlite3.Connection) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS provider_job_input_caps_v1 (
            workspace_id TEXT NOT NULL,
            job_id TEXT NOT NULL,
            input_limit INTEGER NOT NULL CHECK(input_limit > 0),
            PRIMARY KEY(workspace_id, job_id)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS provider_job_input_policy_v1 (
            workspace_id TEXT NOT NULL,
            job_id TEXT NOT NULL,
            input_limit INTEGER CHECK(input_limit IS NULL OR input_limit > 0),
            PRIMARY KEY(workspace_id, job_id)
        )
    """)


def _read_input_cap(db: sqlite3.Connection, workspace_id: str, job_id: str) -> int | None:
    identity = (workspace_id, job_id)
    limit = None
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='provider_job_input_caps_v1'"
    ).fetchone():
        row = db.execute(
            "SELECT input_limit FROM provider_job_input_caps_v1 WHERE workspace_id=? AND job_id=?",
            identity,
        ).fetchone()
        if row is not None:
            limit = row[0]
            if type(limit) is not int or not 0 < limit <= 2**63 - 1:
                raise _ERROR("Invalid original cumulative input cap.")
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='provider_job_input_policy_v1'"
    ).fetchone():
        marker = db.execute(
            "SELECT input_limit FROM provider_job_input_policy_v1 WHERE workspace_id=? AND job_id=?",
            identity,
        ).fetchone()
        if marker is not None and marker[0] != limit:
            raise _ERROR("Original cumulative input cap evidence conflicts.")
    return limit


def _read_frozen_input_policy(
    db: sqlite3.Connection, workspace_id: str, job_id: str
) -> tuple[bool, int | None]:
    """Return explicit policy presence and cap; absent legacy is never a positive cap."""
    limit = _read_input_cap(db, workspace_id, job_id)
    marker = None
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='provider_job_input_policy_v1'"
    ).fetchone():
        marker = db.execute(
            "SELECT input_limit FROM provider_job_input_policy_v1 WHERE workspace_id=? AND job_id=?",
            (workspace_id, job_id),
        ).fetchone()
    if marker is None and limit is not None:
        raise _ERROR("Original cumulative input cap lacks freeze evidence.")
    return marker is not None, limit


def _freeze_input_cap(
    db: sqlite3.Connection,
    workspace_id: str,
    job_id: str,
    limit: int | None,
    *,
    creating: bool,
) -> None:
    _input_cap_schema(db)
    if limit is not None and (type(limit) is not int or not 0 < limit <= 2**63 - 1):
        raise _ERROR("Invalid cumulative input cap.")
    saved = _read_input_cap(db, workspace_id, job_id)
    if creating:
        if (
            saved is not None
            or db.execute(
                "SELECT 1 FROM provider_job_input_policy_v1 WHERE workspace_id=? AND job_id=?",
                (workspace_id, job_id),
            ).fetchone()
        ):
            raise _ERROR("Historical cumulative input cap requires reconciliation.")
        # Explicit absence for a new job is different from legacy missing evidence.
        db.execute(
            "INSERT INTO provider_job_input_policy_v1 VALUES (?, ?, ?)",
            (workspace_id, job_id, limit),
        )
        if limit is not None:
            db.execute(
                "INSERT INTO provider_job_input_caps_v1 VALUES (?, ?, ?)",
                (workspace_id, job_id, limit),
            )
    else:
        _, original = _read_frozen_input_policy(db, workspace_id, job_id)
        if original != limit:
            raise _ERROR("Existing cumulative input cap requires explicit reconciliation.")


def _verified_settled_input(db: sqlite3.Connection, row: sqlite3.Row) -> int:
    """Release capacity only against reconstructed, conflict-free terminal usage."""
    raw = db.execute(
        "SELECT r.*,g.cache_write_input_tokens,g.observed_served_model,g.observed_served_effort "
        "FROM provider_receipt_evidence_v1 r LEFT JOIN provider_receipt_gateway_evidence_v1 g "
        "ON g.attempt_id=r.attempt_id AND g.digest=r.digest WHERE r.attempt_id=? AND r.digest=?",
        (row["attempt_id"], row["receipt_digest"]),
    ).fetchone()
    if raw is None or raw["state"] != "terminal" or raw["invalid"] != 0 or row["conflict"]:
        raise _ERROR("Settled call lacks verified input usage.")
    incoming, outgoing = raw["input_tokens"], raw["output_tokens"]
    cached, reasoning = raw["cached_input_tokens"], raw["reasoning_output_tokens"]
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
        raise _ERROR("Settled call lacks verified input usage.")
    receipt = _receipt_from_row(raw)
    digest = _receipt_digest(receipt)
    projection = db.execute(
        "SELECT workspace_id,session_id,status,input_tokens,output_tokens,token_reservation "
        "FROM calls WHERE call_id=?",
        (row["attempt_id"],),
    ).fetchone()
    if (
        digest != row["receipt_digest"]
        or projection is None
        or tuple(projection)
        != (
            row["workspace_id"],
            row["job_id"],
            "usage_estimated",
            incoming,
            outgoing,
            incoming + outgoing,
        )
    ):
        raise _ERROR("Settled call lacks verified input usage.")
    return incoming


def _check_cumulative_input(
    db: sqlite3.Connection, policy: AdmissionPolicy, binding: InferenceBinding, count: int
) -> None:
    _input_cap_schema(db)
    identity = (policy.workspace_id, policy.job_id)
    registered = (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='admitted_research_jobs_v1'"
        ).fetchone()
        and db.execute(
            "SELECT 1 FROM admitted_research_jobs_v1 WHERE session_id=?", (policy.job_id,)
        ).fetchone()
    )
    stored = (
        _read_frozen_input_policy(db, *identity)[1]
        if registered
        else _read_input_cap(db, *identity)
    )
    limit = policy.cumulative_input_limit
    if stored is not None and stored != limit:
        raise _ERROR("Existing cumulative input cap requires explicit reconciliation.")
    if limit is None:
        return
    if type(limit) is not int or not 0 < limit <= 2**63 - 1:
        raise _ERROR("Invalid cumulative input cap.")
    if stored is None:
        # Registered research caps are frozen at job preparation, not first send.
        if count or registered:
            raise _ERROR("Historical job has no verified cumulative input cap.")
        _freeze_input_cap(db, *identity, limit, creating=True)
    rows = db.execute(
        "SELECT a.* FROM calls c JOIN provider_attempts_v1 a ON a.attempt_id=c.call_id "
        "AND a.workspace_id=c.workspace_id AND a.job_id=c.session_id "
        "WHERE c.workspace_id=? AND c.session_id=?",
        identity,
    ).fetchall()
    attempt_count = db.execute(
        "SELECT COUNT(*) FROM provider_attempts_v1 WHERE workspace_id=? AND job_id=?",
        identity,
    ).fetchone()[0]
    if len(rows) != count or attempt_count != count:
        raise _ERROR("Historical call lacks verified input accounting.")
    used = 0
    for row in rows:
        bound = row["input_bound"]
        if type(bound) is not int or bound <= 0:
            raise _ERROR("Historical input bound is invalid.")
        if row["state"] == "settled":
            used += _verified_settled_input(db, row)
        else:
            used += bound
    if used + policy.input_bound > limit:
        raise ProviderLimitError(
            binding.kind, "operation_cap", "Project cumulative input cap would be exceeded."
        )


def _schema(db: sqlite3.Connection) -> None:
    # Same transaction as existing calls reservation, no executescript implicit commit.
    db.execute("""
        CREATE TABLE IF NOT EXISTS provider_attempts_v1 (
            attempt_id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            job_id TEXT NOT NULL,
            operation_id TEXT NOT NULL,
            binding_digest TEXT NOT NULL,
            claim_id TEXT NOT NULL,
            family TEXT NOT NULL,
            kind TEXT NOT NULL,
            funding TEXT NOT NULL,
            model TEXT NOT NULL,
            effort TEXT NOT NULL,
            wire_sha TEXT NOT NULL,
            wire_bytes INTEGER NOT NULL,
            input_bound INTEGER NOT NULL,
            output_bound INTEGER NOT NULL,
            tariff TEXT,
            held_units INTEGER,
            charged_units INTEGER,
            token_hold INTEGER NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('intent','unknown','settled')),
            receipt_digest TEXT,
            observed_input INTEGER,
            observed_output INTEGER,
            conflict INTEGER NOT NULL DEFAULT 0
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS provider_binding_evidence_v1 (
            attempt_id TEXT PRIMARY KEY,
            binding_json TEXT NOT NULL,
            session_generation TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS provider_receipt_evidence_v1 (
            attempt_id TEXT NOT NULL,
            digest TEXT NOT NULL,
            state TEXT NOT NULL,
            http_status INTEGER,
            input_tokens INTEGER,
            output_tokens INTEGER,
            cached_input_tokens INTEGER,
            reasoning_output_tokens INTEGER,
            invalid INTEGER NOT NULL,
            observed_effective_mode TEXT
                CHECK(observed_effective_mode IS NULL OR observed_effective_mode='pro'),
            PRIMARY KEY(attempt_id,digest)
        )
    """)
    receipt_columns = {
        row[1] for row in db.execute("PRAGMA table_info(provider_receipt_evidence_v1)")
    }
    if "observed_effective_mode" not in receipt_columns:
        db.execute(
            "ALTER TABLE provider_receipt_evidence_v1 ADD COLUMN observed_effective_mode TEXT "
            "CHECK(observed_effective_mode IS NULL OR observed_effective_mode='pro')"
        )
    # Keep the original receipt table's legacy ten-column shape. Gateway-only
    # observations belong in an additive keyed sidecar, never a second ledger.
    db.execute("""
        CREATE TABLE IF NOT EXISTS provider_receipt_gateway_evidence_v1 (
            attempt_id TEXT NOT NULL,
            digest TEXT NOT NULL,
            cache_write_input_tokens INTEGER,
            observed_served_model TEXT,
            observed_served_effort TEXT,
            PRIMARY KEY(attempt_id,digest)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS provider_job_caps_v1 (
            workspace_id TEXT NOT NULL,
            job_id TEXT NOT NULL,
            cost_scope TEXT NOT NULL,
            cost_limit_units INTEGER,
            PRIMARY KEY(workspace_id,job_id)
        )
    """)
    # Preserve the old monetary-cap schema and migrate in the same transaction.
    columns = {row[1] for row in db.execute("PRAGMA table_info(provider_job_caps_v1)")}
    for name in ("call_limit", "token_limit"):
        if name not in columns:
            db.execute(f"ALTER TABLE provider_job_caps_v1 ADD COLUMN {name} INTEGER")
    db.execute(
        "CREATE INDEX IF NOT EXISTS provider_attempts_v1_job "
        "ON provider_attempts_v1(workspace_id,job_id)"
    )


@dataclass(frozen=True)
class FencedQuota:
    workspace: cloud_workspaces.Workspace
    unlimited_admin: bool
    global_cap_exempt: bool
    global_cap_units: int | None
    user_cap_units: int | None
    user_token_budget: int
    global_window_start: str | None
    include_exempt: bool


def reserve_intent(
    wire: WireAdmission,
    claim_id: str,
    policy: AdmissionPolicy,
    *,
    quota: FencedQuota | None = None,
    reviewed_gateway_input_bound: int | None = None,
) -> None:
    """Called only while the authoritative credential fence is held.

    Existing calls remains the legacy hosted token/sponsor quota projection.
    Non-sponsor rows consume token quota, not sponsor dollar quota. New
    per-attempt evidence distinguishes subscription unknown dollars from zero.
    Both rows are committed atomically before any provider send.
    """
    binding = wire.binding
    workspace = quota.workspace if quota is not None else cloud_research._ledger_workspace()
    if (
        workspace is None
        or workspace.workspace_id != policy.workspace_id
        or workspace.verified_subject != binding.owner
        or not claim_id
        or not policy.session_generation
        or not policy.complete_billable_bounds
        or any(
            type(value) is not int or value <= 0
            for value in (
                policy.input_bound,
                policy.output_bound,
                policy.call_limit,
                policy.token_limit,
                wire.body_bytes,
                wire.output_limit,
            )
        )
        or wire.body_bytes != len(wire.body)
        or hashlib.sha256(wire.body).hexdigest() != wire.body_sha256
        # Native paths keep their existing conservative byte-based guard.
        # Only the trusted registered gateway fence can attest an independent
        # reviewed token bound (wire bytes are verified separately above).
        or (reviewed_gateway_input_bound is None and policy.input_bound < wire.body_bytes)
        or (
            reviewed_gateway_input_bound is not None
            and (
                binding.family != "gateway"
                or type(reviewed_gateway_input_bound) is not int
                or reviewed_gateway_input_bound != policy.input_bound
            )
        )
        or policy.output_bound != wire.output_limit
    ):
        raise _ERROR("Provider admission binding or billable bound is invalid.")
    if policy.cost_scope not in ("all_provider", "metered"):
        raise _ERROR("Unknown monetary cap scope.")
    if policy.cost_limit is not None and (
        not policy.cost_limit.is_finite() or policy.cost_limit < 0
    ):
        raise _ERROR("Invalid project dollar cap.")
    cap_units = (
        cloud_research._ceiling_units(policy.cost_limit) if policy.cost_limit is not None else None
    )
    # The candidate universe and every applicable rate are frozen before
    # physical dispatch. Browser/catalog choices cannot extend this authority.
    candidates = getattr(binding, "candidate_models", ())
    if binding.family == "gateway":
        if isinstance(policy.tariff, CandidateTariffs):
            if (
                not candidates
                or {row.model for row in policy.tariff.candidates} != set(candidates)
                or getattr(binding, "default_candidate_model", None) not in candidates
            ):
                raise _ERROR("Gateway candidate tariff universe conflicts with the binding.")
            approved_tariffs = [row.tariff for row in policy.tariff.candidates]
        elif isinstance(policy.tariff, Tariff) and not candidates:
            approved_tariffs = [policy.tariff]
        else:
            raise _ERROR("Gateway has no reviewed tariff for the frozen model set.")
        if any(
            tariff.cache_write_input_rate is None
            or any(band.cache_write_input_rate is None for band in tariff.context_bands)
            for tariff in approved_tariffs
        ):
            raise _ERROR("Gateway cache-write liability is not reviewed.")
    elif isinstance(policy.tariff, CandidateTariffs) or candidates:
        raise _ERROR("Non-gateway provider cannot use candidate model pricing.")
    if binding.funding == "personal":
        if policy.tariff is not None or (cap_units is not None and policy.cost_scope != "metered"):
            raise _ERROR("Subscription dollar liability is unknown.")
        held_units = None
    else:
        if policy.cost_limit is None or policy.tariff is None:
            raise _ERROR("Required provider cost ceiling or tariff is unavailable.")
        held_units = _units(
            maximum_liability(policy.tariff, policy.input_bound, policy.output_bound)
        )
    token_hold = policy.input_bound + policy.output_bound
    sponsor = binding.funding == "sponsored"
    sponsor_units = held_units if sponsor else 0
    if sponsor_units is None:
        raise _ERROR("Sponsored provider liability is unavailable.")
    with cloud_research._transaction() as db:
        _schema(db)
        job = db.execute(
            "SELECT workspace_id,project_id,status,process_epoch,project_relpath,job_kind "
            "FROM jobs WHERE session_id=?",
            (policy.job_id,),
        ).fetchone()
        if (
            job is None
            or job["workspace_id"] != policy.workspace_id
            or job["project_id"] != binding.project
            or job["status"] != "running"
            or job["process_epoch"] != cloud_research._PROCESS_EPOCH
            or (
                policy.project_relpath is not None
                and (not policy.project_relpath or job["project_relpath"] != policy.project_relpath)
            )
            or (policy.job_kind is not None and job["job_kind"] != policy.job_kind)
        ):
            raise _ERROR("Provider attempt has no active authorized job.")
        from sigma.provider_workspace_operations import check_workspace_claim

        check_workspace_claim(db, policy, binding, wire=wire)
        if job["job_kind"] == "workspace" and policy.workspace_job is None:
            raise _ERROR("Workspace job requires exact registered authority.")
        if policy.auxiliary_job is not None:
            from sigma.provider_auxiliary_jobs import check_auxiliary_binding

            check_auxiliary_binding(db, policy.auxiliary_job, policy, binding)
            if (
                policy.auxiliary_job.kind == "paper"
                and db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='native_auxiliary_claims_v1'"
                ).fetchone()
            ):
                native = db.execute(
                    "SELECT n.state,c.status,c.workspace_id,c.session_id,n.owner,n.project_id,n.funding,"
                    "n.locator,n.operation_id,n.kind FROM native_auxiliary_claims_v1 n "
                    "LEFT JOIN calls c ON c.call_id=n.call_id "
                    "AND c.workspace_id=n.workspace_id AND c.session_id=n.job_id "
                    "WHERE n.job_id=? AND n.workspace_id=?",
                    (policy.job_id, policy.workspace_id),
                ).fetchall()
                if any(
                    row["status"] != "usage_estimated"
                    or row["state"] != "settled"
                    or row["owner"] != binding.owner
                    or row["project_id"] != binding.project
                    or (policy.cost_scope == "all_provider" and row["funding"] == "personal")
                    or row["locator"] != policy.project_relpath
                    or row["operation_id"] != binding.operation_id
                    or row["kind"] != "paper"
                    for row in native
                ):
                    raise _ERROR("Native paper auxiliary history requires reconciliation.")
        elif (
            db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='admitted_auxiliary_jobs_v1'"
            ).fetchone()
            and db.execute(
                "SELECT 1 FROM admitted_auxiliary_jobs_v1 WHERE job_id=?", (policy.job_id,)
            ).fetchone()
        ):
            raise _ERROR("Auxiliary job requires exact registered authority.")
        from sigma.provider_research_auxiliary import check_research_auxiliary_claim

        check_research_auxiliary_claim(db, policy, binding)
        if (
            db.execute("SELECT 1 FROM calls WHERE call_id=?", (binding.attempt_id,)).fetchone()
            or db.execute(
                "SELECT 1 FROM provider_attempts_v1 WHERE attempt_id=?", (binding.attempt_id,)
            ).fetchone()
        ):
            raise _ERROR("Provider attempt already claimed.")
        # Preserve historical call/token use in this job, including legacy rows.
        count, tokens = db.execute(
            "SELECT COUNT(*),COALESCE(SUM(token_reservation),0) FROM calls "
            "WHERE session_id=? AND workspace_id=?",
            (policy.job_id, policy.workspace_id),
        ).fetchone()
        if count + 1 > policy.call_limit or tokens + token_hold > policy.token_limit:
            raise ProviderLimitError(
                binding.kind, "operation_cap", "Project call or token cap would be exceeded."
            )
        if db.execute(
            "SELECT 1 FROM provider_attempts_v1 WHERE job_id=? AND workspace_id=? AND conflict=1",
            (policy.job_id, policy.workspace_id),
        ).fetchone():
            raise _ERROR("Provider attempt receipt conflict requires reconciliation.")
        if (
            policy.job_kind == "research"
            and db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='native_session_attempts_v1'"
            ).fetchone()
        ):
            native = db.execute(
                "SELECT n.state,c.status FROM native_session_attempts_v1 n LEFT JOIN calls c "
                "ON c.call_id=n.attempt_id AND c.workspace_id=n.workspace_id AND c.session_id=n.job_id "
                "WHERE n.workspace_id=? AND n.job_id=?",
                (policy.workspace_id, policy.job_id),
            ).fetchall()
            if native and (
                policy.cost_scope != "metered"
                or policy.cumulative_input_limit is not None
                or any(tuple(row) != ("settled", "usage_estimated") for row in native)
            ):
                raise _ERROR("Original native Session allowance requires reconciliation.")
        _check_cumulative_input(db, policy, binding, count)
        cap = db.execute(
            "SELECT cost_scope,cost_limit_units,call_limit,token_limit FROM provider_job_caps_v1 "
            "WHERE workspace_id=? AND job_id=?",
            (policy.workspace_id, policy.job_id),
        ).fetchone()
        expected_cap = (policy.cost_scope, cap_units, policy.call_limit, policy.token_limit)
        if cap is not None and tuple(cap) != expected_cap:
            raise _ERROR("Existing budget scope or ceiling requires explicit reconciliation.")
        if cap is None:
            # Historical registered research calls without a complete cap cannot
            # establish their original ceilings from a new resume request.
            if count and (
                policy.cost_scope == "metered" or policy.job_kind in ("research", "workspace")
            ):
                raise _ERROR("Historical budget requires explicit scope reconciliation.")
            db.execute(
                "INSERT INTO provider_job_caps_v1 "
                "(workspace_id,job_id,cost_scope,cost_limit_units,call_limit,token_limit) "
                "VALUES (?,?,?,?,?,?)",
                (policy.workspace_id, policy.job_id, *expected_cap),
            )
        if cap_units is not None:
            # Count all metered liabilities; subscription remains unknown/not
            # metered, excluded only under an explicitly scoped metered cap.
            rows = db.execute(
                "SELECT held_units,charged_units FROM provider_attempts_v1 "
                "WHERE job_id=? AND workspace_id=?",
                (policy.job_id, policy.workspace_id),
            ).fetchall()
            if policy.cost_scope == "all_provider" and any(row[0] is None for row in rows):
                raise _ERROR("Historical subscription liability cannot satisfy a dollar cap.")
            used = sum(
                row[1] if row[1] is not None else row[0] for row in rows if row[0] is not None
            )
            # Legacy monetary rows are not reinterpreted or re-priced.
            legacy = db.execute(
                "SELECT amount_usd,maximum_liability_usd,status FROM calls "
                "WHERE session_id=? AND workspace_id=? AND call_id NOT IN "
                "(SELECT attempt_id FROM provider_attempts_v1)",
                (policy.job_id, policy.workspace_id),
            )
            for amount, liability, state in legacy:
                used += cloud_research._usd_units(
                    max(amount, liability) if state in ("reserved", "unknown") else amount
                )
            if used + (held_units if held_units is not None else 0) > cap_units:
                raise ProviderLimitError(
                    binding.kind, "operation_cap", "Project dollar cap would be exceeded."
                )
        unlimited = quota.unlimited_admin if quota else cloud_research._admin_has_unlimited_spend()
        exempt = (
            quota.global_cap_exempt
            if quota
            else cloud_research._local_default_admin_global_exempt()
        )
        if not unlimited:
            budget = (
                quota.user_token_budget
                if quota
                else cloud_research._positive_int("SIGMA_CLOUD_USER_TOKEN_BUDGET", 2_000_000)
            )
            if cloud_research._user_call_tokens(db, policy.workspace_id) + token_hold > budget:
                raise ProviderLimitError(
                    binding.kind, "user_token_cap", "Per-user token cap would be exceeded."
                )
        if sponsor:
            global_cap = (
                quota.global_cap_units
                if quota
                else cloud_research._ceiling_units(cloud_research._spend_ceiling_decimal())
            )
            user_cap = (
                quota.user_cap_units
                if quota
                else cloud_research._ceiling_units(
                    cloud_research._effective_user_spend_ceiling_decimal()
                )
            )
            if global_cap is None or user_cap is None:
                raise _ERROR("Sponsored allowance is unavailable.")
            used_global = (
                cloud_research._global_call_amount_units_for_window(
                    db, quota.global_window_start, include_exempt=quota.include_exempt
                )
                if quota
                else cloud_research._global_call_amount_units(db)
            )
            if (not exempt and used_global + sponsor_units > global_cap) or (
                not unlimited
                and cloud_research._user_call_amount_units(db, policy.workspace_id) + sponsor_units
                > user_cap
            ):
                raise ProviderLimitError(
                    binding.kind,
                    "sponsored_allowance",
                    "Sponsored provider allowance would be exceeded.",
                )
        now = cloud_research._now()
        sponsor_amount = sponsor_units / cloud_research.USD_UNITS
        db.execute(
            "INSERT INTO calls (call_id,session_id,workspace_id,amount_usd,status,"
            "token_reservation,input_tokens,output_tokens,created_at,updated_at,"
            "maximum_liability_usd,global_cap_exempt) VALUES (?,?,?,?,'reserved',?,NULL,NULL,?,?,?,?)",
            (
                binding.attempt_id,
                policy.job_id,
                policy.workspace_id,
                sponsor_amount,
                token_hold,
                now,
                now,
                sponsor_amount,
                int(exempt),
            ),
        )
        db.execute(
            "INSERT INTO provider_attempts_v1 (attempt_id,workspace_id,job_id,operation_id,"
            "binding_digest,claim_id,family,kind,funding,model,effort,wire_sha,wire_bytes,"
            "input_bound,output_bound,tariff,held_units,token_hold,state) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'intent')",
            (
                binding.attempt_id,
                policy.workspace_id,
                policy.job_id,
                binding.operation_id,
                _digest(binding),
                claim_id,
                binding.family,
                binding.kind,
                binding.funding,
                binding.model,
                binding.effort,
                wire.body_sha256,
                wire.body_bytes,
                policy.input_bound,
                policy.output_bound,
                _tariff_json(policy.tariff),
                held_units,
                token_hold,
            ),
        )

        db.execute(
            "INSERT INTO provider_binding_evidence_v1 VALUES (?,?,?)",
            (binding.attempt_id, _binding_json(binding), policy.session_generation),
        )


def historical_binding(attempt_id: str) -> InferenceBinding | None:
    """Owner-scoped historical evidence only; never authorizes a new dispatch."""
    workspace = cloud_research._ledger_workspace()
    if workspace is None:
        raise _ERROR("Provider attempt owner is unavailable.")
    with cloud_research._transaction() as db:
        _schema(db)
        row = db.execute(
            "SELECT a.binding_digest,e.binding_json FROM provider_attempts_v1 a "
            "JOIN provider_binding_evidence_v1 e USING(attempt_id) "
            "WHERE a.attempt_id=? AND a.workspace_id=?",
            (attempt_id, workspace.workspace_id),
        ).fetchone()
        if row is None:
            return None
        binding = InferenceBinding(**json.loads(row["binding_json"]))
        if binding.owner != workspace.verified_subject or _digest(binding) != row["binding_digest"]:
            raise _ERROR("Historical provider binding evidence is inconsistent.")
        return binding


def _record_observation(
    db: sqlite3.Connection, binding: InferenceBinding, receipt: AttemptReceipt
) -> tuple[str, bool]:
    """Append credential-free evidence; contradictory terminals never reprice."""
    attempt_id = binding.attempt_id
    digest = _receipt_digest(receipt)
    prior = db.execute(
        "SELECT r.*,g.cache_write_input_tokens,g.observed_served_model,g.observed_served_effort "
        "FROM provider_receipt_evidence_v1 r LEFT JOIN provider_receipt_gateway_evidence_v1 g "
        "ON g.attempt_id=r.attempt_id AND g.digest=r.digest WHERE r.attempt_id=?",
        (attempt_id,),
    ).fetchall()
    recorded = any(row["digest"] == digest for row in prior)
    if not recorded and len(prior) >= 16:
        return digest, True
    usage = receipt.usage
    write = getattr(usage, "cache_write_input_tokens", None)
    served_model = getattr(receipt, "observed_served_model", None)
    served_effort = getattr(receipt, "observed_served_effort", None)
    fields = (
        receipt.http_status,
        usage.input_tokens,
        usage.output_tokens,
        usage.cached_input_tokens,
        usage.reasoning_output_tokens,
    )
    comparison = (
        receipt.http_status,
        usage.input_tokens,
        usage.output_tokens,
        settlement_cache_tokens(binding, receipt),
        usage.reasoning_output_tokens,
        write,
        served_model,
        served_effort,
    )
    mode = receipt.observed_effective_mode
    contradiction = mode is not None and (
        mode != "pro"
        or binding.reasoning_mode != "pro"
        or binding.family != "openai"
        or binding.openai_mode != "api_key"
        or receipt.state != "terminal"
        or receipt.http_status != 200
    )
    if binding.family != "gateway" and (
        served_model is not None or served_effort is not None or write is not None
    ):
        contradiction = True
    if binding.family == "gateway" and (
        (served_model is not None and not binding.permits_served_model(served_model))
        or (served_effort is not None and served_model is None)
    ):
        contradiction = True
    if receipt.state == "terminal":
        for row in prior:
            if row["state"] != "terminal" or row["digest"] == digest:
                continue
            old_receipt = _receipt_from_row(row)
            old_usage = old_receipt.usage
            old_comparison = (
                old_receipt.http_status,
                old_usage.input_tokens,
                old_usage.output_tokens,
                settlement_cache_tokens(binding, old_receipt),
                old_usage.reasoning_output_tokens,
                getattr(old_usage, "cache_write_input_tokens", None),
                getattr(old_receipt, "observed_served_model", None),
                getattr(old_receipt, "observed_served_effort", None),
            )
            if (
                row["invalid"]
                or usage.invalid
                or old_receipt.observed_effective_mode != mode
                or any(
                    before is not None and after is not None and before != after
                    for before, after in zip(old_comparison, comparison, strict=True)
                )
            ):
                contradiction = True
    if not recorded and mode in (None, "pro"):
        db.execute(
            "INSERT INTO provider_receipt_evidence_v1 "
            "(attempt_id,digest,state,http_status,input_tokens,output_tokens,"
            "cached_input_tokens,reasoning_output_tokens,invalid,observed_effective_mode) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (attempt_id, digest, receipt.state, *fields, int(usage.invalid), mode),
        )
        if binding.family == "gateway" and (
            write is not None or served_model is not None or served_effort is not None
        ):
            db.execute(
                "INSERT INTO provider_receipt_gateway_evidence_v1 "
                "(attempt_id,digest,cache_write_input_tokens,"
                "observed_served_model,observed_served_effort) VALUES (?,?,?,?,?)",
                (attempt_id, digest, write, served_model, served_effort),
            )
    return digest, contradiction


def finish_intent(binding: InferenceBinding, receipt: AttemptReceipt, claim_id: str) -> None:
    """Only the winning invocation can reconcile. Unknown retains liability."""
    workspace = cloud_research._ledger_workspace()
    if workspace is None or workspace.verified_subject != binding.owner:
        raise _ERROR("Provider attempt owner is unavailable.")
    with cloud_research._transaction() as db:
        _schema(db)
        row = db.execute(
            "SELECT * FROM provider_attempts_v1 WHERE attempt_id=?", (binding.attempt_id,)
        ).fetchone()
        if row is None:
            return
        if row["workspace_id"] != workspace.workspace_id:
            raise _ERROR("Provider attempt identity conflicts.")
        if row["claim_id"] != claim_id:
            return
        snapshot = db.execute(
            "SELECT binding_json FROM provider_binding_evidence_v1 WHERE attempt_id=?",
            (binding.attempt_id,),
        ).fetchone()
        if (
            row["binding_digest"] != _digest(binding)
            or snapshot is None
            or snapshot["binding_json"] != _binding_json(binding)
        ):
            raise _ERROR("Provider attempt identity conflicts.")
        projection = db.execute(
            "SELECT workspace_id,session_id,status FROM calls WHERE call_id=?",
            (binding.attempt_id,),
        ).fetchone()
        if (
            projection is None
            or projection["workspace_id"] != workspace.workspace_id
            or projection["session_id"] != row["job_id"]
            or projection["status"] == "not_dispatched"
        ):
            raise _ERROR("Provider attempt projection conflicts with durable intent.")
        digest, contradiction = _record_observation(db, binding, receipt)
        if row["state"] == "settled":
            if contradiction or (receipt.state == "terminal" and row["receipt_digest"] != digest):
                db.execute(
                    "UPDATE provider_attempts_v1 SET conflict=1 WHERE attempt_id=?",
                    (binding.attempt_id,),
                )
            return
        if contradiction or row["conflict"]:
            db.execute(
                "UPDATE provider_attempts_v1 SET conflict=1,state='unknown' WHERE attempt_id=?",
                (binding.attempt_id,),
            )
            db.execute(
                "UPDATE calls SET status='unknown',updated_at=? WHERE call_id=?",
                (cloud_research._now(), binding.attempt_id),
            )
            return
        usage = receipt.usage
        incoming, outgoing = usage.input_tokens, usage.output_tokens
        known = (
            receipt.state == "terminal"
            and not usage.invalid
            and type(incoming) is int
            and type(outgoing) is int
            and incoming >= 0
            and outgoing >= 0
            and (
                usage.cached_input_tokens is None
                or (
                    type(usage.cached_input_tokens) is int
                    and 0 <= usage.cached_input_tokens <= incoming
                )
            )
            and (
                usage.reasoning_output_tokens is None
                or (
                    type(usage.reasoning_output_tokens) is int
                    and 0 <= usage.reasoning_output_tokens <= outgoing
                )
            )
            and (
                getattr(usage, "cache_write_input_tokens", None) is None
                or (
                    type(usage.cache_write_input_tokens) is int
                    and 0 <= usage.cache_write_input_tokens <= incoming
                    and (
                        usage.cached_input_tokens is None
                        or usage.cache_write_input_tokens + usage.cached_input_tokens <= incoming
                    )
                )
            )
        )
        charge = None
        if known and binding.funding != "personal":
            charge = receipt_usage_cost(_read_tariff(row["tariff"]), binding, receipt)
            known = charge is not None
        if not known:
            db.execute(
                "UPDATE provider_attempts_v1 SET state='unknown' WHERE attempt_id=?",
                (binding.attempt_id,),
            )
            db.execute(
                "UPDATE calls SET status='unknown',updated_at=? WHERE call_id=?",
                (cloud_research._now(), binding.attempt_id),
            )
            return
        assert incoming is not None and outgoing is not None
        units = _units(charge) if charge is not None else None
        # Actual excess is recorded, never clamped to the reservation.
        conflict = int(
            incoming > row["input_bound"]
            or outgoing > row["output_bound"]
            or (units is not None and units > row["held_units"])
        )
        db.execute(
            "UPDATE provider_attempts_v1 SET state='settled',receipt_digest=?,"
            "charged_units=?,observed_input=?,observed_output=?,token_hold=?,conflict=? "
            "WHERE attempt_id=?",
            (digest, units, incoming, outgoing, incoming + outgoing, conflict, binding.attempt_id),
        )
        sponsor_amount = (
            units / cloud_research.USD_UNITS
            if binding.funding == "sponsored" and units is not None
            else 0.0
        )
        db.execute(
            "UPDATE calls SET status='usage_estimated',amount_usd=?,token_reservation=?,"
            "input_tokens=?,output_tokens=?,updated_at=? WHERE call_id=?",
            (
                sponsor_amount,
                incoming + outgoing,
                incoming,
                outgoing,
                cloud_research._now(),
                binding.attempt_id,
            ),
        )


def reconcile_short_gemini_terminal(operation_id: str) -> bool:
    """Reconcile one historical short Gemini receipt without provider I/O.

    Internal maintenance entrypoint, not an HTTP request handler. Requires
    the existing verified ledger workspace and a unique, digest-checked
    terminal observation from the original physical attempt. It does not
    recover unpublished domain output or authorize any new dispatch.
    """
    workspace = cloud_research._ledger_workspace()
    if workspace is None or not workspace.verified_subject:
        raise _ERROR("Provider attempt owner is unavailable.")
    if not isinstance(operation_id, str) or not operation_id:
        raise _ERROR("Provider operation identity is unavailable.")
    with cloud_research._transaction() as db:
        _schema(db)
        rows = db.execute(
            "SELECT * FROM provider_attempts_v1 WHERE workspace_id=? AND operation_id=?",
            (workspace.workspace_id, operation_id),
        ).fetchall()
        if len(rows) != 1:
            return False
        row = rows[0]
        if row["state"] not in {"unknown", "settled"} or row["conflict"]:
            return False
        attempt_id, claim_id = row["attempt_id"], row["claim_id"]
        snapshot = db.execute(
            "SELECT * FROM provider_binding_evidence_v1 WHERE attempt_id=?",
            (attempt_id,),
        ).fetchone()
        observed = db.execute(
            "SELECT * FROM provider_receipt_evidence_v1 WHERE attempt_id=? AND state='terminal'",
            (attempt_id,),
        ).fetchall()
        if snapshot is None or not snapshot["session_generation"] or len(observed) != 1:
            return False
        binding = InferenceBinding(**json.loads(snapshot["binding_json"]))
        if (
            (binding.owner, binding.operation_id, binding.attempt_id)
            != (workspace.verified_subject, operation_id, attempt_id)
            or _binding_json(binding) != snapshot["binding_json"]
            or _digest(binding) != row["binding_digest"]
            or (binding.family, binding.kind, binding.funding, binding.model, binding.effort)
            != (row["family"], row["kind"], row["funding"], row["model"], row["effort"])
        ):
            return False
        raw = observed[0]
        if raw["invalid"] != 0 or raw["cached_input_tokens"] is not None:
            return False
        receipt = _receipt_from_row(raw)
        usage = receipt.usage
        if receipt.observed_effective_mode is not None:
            return False
        digest = _receipt_digest(receipt)
        if (
            digest != raw["digest"]
            or settlement_cache_tokens(binding, receipt) != 0
            or (row["state"] == "settled" and row["receipt_digest"] != digest)
            or type(usage.input_tokens) is not int
            or type(usage.output_tokens) is not int
            or not 0 <= usage.input_tokens <= row["input_bound"]
            or not 0 <= usage.output_tokens <= row["output_bound"]
        ):
            return False
        tariff = _read_tariff(row["tariff"])
        charge = receipt_usage_cost(tariff, binding, receipt)
        if (
            tariff is None
            or charge is None
            or type(row["held_units"]) is not int
            or row["held_units"]
            != _units(maximum_liability(tariff, row["input_bound"], row["output_bound"]))
            or _units(charge) > row["held_units"]
        ):
            return False
        expected_units = _units(charge)
    # The existing owner, binding, claim and contradiction fences revalidate
    # under the settlement transaction, including any concurrent observation.
    finish_intent(binding, receipt, claim_id)
    with cloud_research._transaction() as db:
        settled = db.execute(
            "SELECT state,conflict,receipt_digest,charged_units FROM provider_attempts_v1 "
            "WHERE workspace_id=? AND attempt_id=? AND claim_id=?",
            (workspace.workspace_id, attempt_id, claim_id),
        ).fetchone()
        return settled is not None and tuple(settled) == ("settled", 0, digest, expected_units)


class DurableAttemptAuthority:
    """B1 interface; actual provider-specific lifecycle fences are mandatory.

    fence must hold the authoritative credential lifecycle lock while yielding
    a freshly validated policy for the exact lease. It must not yield stale
    authority after revoke/rebind. No production fence is wired in this increment.
    """

    def __init__(
        self,
        resolve_credential: Callable[[InferenceBinding], Awaitable[CredentialLease]],
        fence: Callable[
            [WireAdmission, CredentialLease], AbstractAsyncContextManager[AdmissionPolicy]
        ],
    ) -> None:
        self._resolve_credential = resolve_credential
        self._fence = fence

    async def resolve(self, binding: InferenceBinding) -> CredentialLease:
        lease = await self._resolve_credential(binding)
        if lease.binding != binding:
            raise _ERROR("Provider credential binding changed.")
        return lease

    async def before_dispatch(
        self, wire: WireAdmission, lease: CredentialLease, claim_id: str
    ) -> None:
        if lease.binding != wire.binding:
            raise _ERROR("Provider credential binding changed.")
        async with self._fence(wire, lease) as policy:
            reserve_intent(wire, claim_id, policy)

    async def finish(
        self, binding: InferenceBinding, receipt: AttemptReceipt, claim_id: str
    ) -> None:
        finish_intent(binding, receipt, claim_id)
