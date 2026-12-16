"""Detached, server-owned auxiliary funding lifecycle."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from sigma import cloud_research, cloud_sponsor, projects
from sigma.provider_inventory import _live_policy
from sigma.provider_lifecycle import BrowserAuthority, FencedRole, locked_job_quota, role_fence

if TYPE_CHECKING:
    from sigma.inference_adapter import InferenceBinding
    from sigma.provider_admission import AdmissionPolicy


AuxiliaryFunding = Literal["sponsored", "personal", "google_project", "api_key"]


def _funding_quota(
    live: FencedRole, owner: str, funding: AuxiliaryFunding, scope: str, *, paper: bool = False
):
    """Job registration only; actual wire still requires exact credential and tariff."""
    if funding not in ("sponsored", "personal", "google_project", "api_key"):
        raise projects.ProjectError("Auxiliary funding authorization unavailable.")
    if funding == "personal" and scope != "metered":
        raise projects.ProjectError("Subscription dollar liability is unknown.")
    if funding == "sponsored":
        eligible, _ = _live_policy(live)
        allowed = ("api_key", "chatgpt") if paper else ("api_key",)
        if not eligible or cloud_sponsor.inference_provider() not in allowed:
            raise projects.ProjectError("Auxiliary funding authorization unavailable.")
    return locked_job_quota(live, owner, funding)


@dataclass(frozen=True)
class AuxiliaryJob:
    job_id: str
    owner: str
    workspace_id: str
    project_id: str
    locator: str
    operation_id: str
    kind: str
    reservation_owner: str
    key: str
    lifetime: str


def _schema(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS admitted_auxiliary_jobs_v1 (
            job_id TEXT PRIMARY KEY,
            owner TEXT NOT NULL,
            workspace_id TEXT NOT NULL,
            project_id TEXT NOT NULL,
            locator TEXT NOT NULL,
            operation_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            reservation_owner TEXT NOT NULL,
            UNIQUE(workspace_id,project_id,kind,operation_id)
        )
    """)


def _budget_schema(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS admitted_auxiliary_budget_v1 (
            job_id TEXT PRIMARY KEY,
            call_limit INTEGER NOT NULL,
            token_limit INTEGER NOT NULL,
            cost_scope TEXT NOT NULL,
            cost_limit_units INTEGER NOT NULL,
            lifetime TEXT NOT NULL
        )
    """)


def _budget_values(
    budget: tuple[int, int, Literal["all_provider", "metered"], Decimal | None],
) -> tuple[int, int, str, int]:
    call_limit, token_limit, cost_scope, cost_limit = budget
    if (
        type(call_limit) is not int
        or call_limit < 1
        or type(token_limit) is not int
        or token_limit < 1
        or cost_scope not in ("all_provider", "metered")
        or not isinstance(cost_limit, Decimal)
        or not cost_limit.is_finite()
        or cost_limit <= 0
    ):
        raise projects.ProjectError("Auxiliary budget unavailable.")
    from sigma.provider_admission import _units

    return call_limit, token_limit, cost_scope, _units(cost_limit)


def _precheck_paper_history(db, job_id: str) -> None:
    """Prove every prior physical attempt belongs to the original paper job."""
    has_calls = db.execute("SELECT 1 FROM calls WHERE session_id=?", (job_id,)).fetchone()
    tables = {
        row[0]
        for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
            "('provider_attempts_v1','provider_binding_evidence_v1',"
            "'provider_receipt_evidence_v1','native_auxiliary_claims_v1')"
        )
    }
    registered_tables = {
        "provider_attempts_v1",
        "provider_binding_evidence_v1",
        "provider_receipt_evidence_v1",
    }
    if not tables and not has_calls:
        return
    if tables & registered_tables != registered_tables:
        raise projects.ProjectError("Auxiliary history requires reconciliation.")
    if db.execute(
        "SELECT 1 FROM provider_attempts_v1 p LEFT JOIN calls c "
        "ON p.attempt_id=c.call_id AND p.workspace_id=c.workspace_id "
        "AND p.job_id=c.session_id "
        "LEFT JOIN provider_binding_evidence_v1 b ON p.attempt_id=b.attempt_id "
        "LEFT JOIN provider_receipt_evidence_v1 r "
        "ON p.attempt_id=r.attempt_id AND p.receipt_digest=r.digest "
        "WHERE p.job_id=? AND (c.call_id IS NULL OR b.attempt_id IS NULL "
        "OR p.state!='settled' OR p.conflict=1 OR r.attempt_id IS NULL "
        "OR c.status!='usage_estimated')",
        (job_id,),
    ).fetchone():
        raise projects.ProjectError("Auxiliary history requires reconciliation.")
    native_ids: set[str] = set()
    if "native_auxiliary_claims_v1" in tables:
        import json

        marker = db.execute(
            "SELECT a.owner,a.workspace_id,a.project_id,a.locator,a.operation_id,a.kind,"
            "b.cost_scope FROM admitted_auxiliary_jobs_v1 a "
            "JOIN admitted_auxiliary_budget_v1 b ON a.job_id=b.job_id WHERE a.job_id=?",
            (job_id,),
        ).fetchone()
        for row in db.execute(
            "SELECT n.*,c.status AS call_status,c.workspace_id AS call_workspace,"
            "c.session_id AS call_job,c.input_tokens AS call_input,"
            "c.output_tokens AS call_output,c.token_reservation AS call_tokens,"
            "c.amount_usd AS call_amount,c.maximum_liability_usd AS call_liability "
            "FROM native_auxiliary_claims_v1 n LEFT JOIN calls c ON c.call_id=n.call_id "
            "WHERE n.job_id=?",
            (job_id,),
        ):
            try:
                usage = json.loads(row["usage_json"])
                valid = (
                    isinstance(usage, dict)
                    and type(usage.get("input_tokens")) is int
                    and type(usage.get("output_tokens")) is int
                    and usage["input_tokens"] >= 0
                    and usage["output_tokens"] >= 0
                    and hashlib.sha256(json.dumps(usage, sort_keys=True).encode()).hexdigest()
                    == row["receipt_sha"]
                    and (usage["input_tokens"], usage["output_tokens"])
                    == (row["call_input"], row["call_output"])
                    and usage["input_tokens"] + usage["output_tokens"] == row["call_tokens"]
                )
            except (TypeError, ValueError, KeyError):
                valid = False
            if (
                marker is None
                or tuple(
                    row[k]
                    for k in (
                        "owner",
                        "workspace_id",
                        "project_id",
                        "locator",
                        "operation_id",
                        "kind",
                    )
                )
                != tuple(marker)[:6]
                or row["state"] != "settled"
                or row["call_status"] != "usage_estimated"
                or row["call_workspace"] != row["workspace_id"]
                or row["call_job"] != job_id
                or not valid
                or (
                    row["funding"] == "personal"
                    and (
                        marker["cost_scope"] != "metered"
                        or row["call_amount"] != 0
                        or row["call_liability"] != 0
                    )
                )
                or (
                    row["funding"] == "sponsored"
                    and (
                        row["reserved_units"] is None
                        or row["call_liability"] is None
                        or cloud_research._usd_units(row["call_liability"]) != row["reserved_units"]
                    )
                )
                or row["funding"] not in ("personal", "sponsored")
            ):
                raise projects.ProjectError("Native paper continuation requires reconciliation.")
            native_ids.add(row["call_id"])
    for row in db.execute(
        "SELECT c.call_id,p.attempt_id FROM calls c LEFT JOIN provider_attempts_v1 p "
        "ON c.call_id=p.attempt_id AND c.workspace_id=p.workspace_id "
        "AND c.session_id=p.job_id WHERE c.session_id=?",
        (job_id,),
    ):
        if (row["attempt_id"] is not None) == (row["call_id"] in native_ids):
            raise projects.ProjectError("Paper continuation requires reconciliation.")


def validate_paper_continuation_budget(
    browser: BrowserAuthority,
    project_id: str,
    locator: str,
    run_id: str,
    *,
    budget: tuple[int, int, Literal["all_provider", "metered"], Decimal | None],
    funding: AuxiliaryFunding = "sponsored",
    allow_unfunded_rewind: bool = False,
) -> bool:
    """Read-only cap and history precheck before reopening the domain reservation.

    Caller verifies the canonical project locator and continuation intent.
    This is not dispatch authority: start_auxiliary rechecks all ownership,
    history and immutable caps atomically when claiming the funded job. A pristine
    rewind seed may be unfunded; return False only for that verified absence.
    """
    if not all((project_id, locator, run_id)):
        raise projects.ProjectError("Auxiliary execution identity unavailable.")
    budget_row = _budget_values(budget)
    with role_fence(browser) as live:
        quota = _funding_quota(live, browser.owner, funding, budget_row[2], paper=True)
        workspace_id = quota.workspace.workspace_id
        key = hashlib.sha256(repr((workspace_id, project_id, "paper", run_id)).encode()).hexdigest()
        with cloud_research._transaction() as db:
            tables = db.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name IN "
                "('admitted_auxiliary_jobs_v1','admitted_auxiliary_budget_v1')"
            ).fetchone()[0]
            if tables == 0 and allow_unfunded_rewind:
                return False
            if tables != 2:
                raise projects.ProjectError("Paper continuation requires an existing funded job.")
            previous = db.execute(
                "SELECT a.owner,a.locator,a.reservation_owner,j.status,j.workspace_id,"
                "j.project_id,j.project_relpath,j.idempotency_key,j.job_kind,j.session_slot,"
                "b.call_limit,b.token_limit,b.cost_scope,b.cost_limit_units,a.job_id "
                "FROM admitted_auxiliary_jobs_v1 a LEFT JOIN jobs j ON a.job_id=j.session_id "
                "LEFT JOIN admitted_auxiliary_budget_v1 b ON a.job_id=b.job_id "
                "WHERE a.workspace_id=? AND a.project_id=? AND a.kind='paper' AND a.operation_id=?",
                (workspace_id, project_id, run_id),
            ).fetchone()
            if previous is None and allow_unfunded_rewind:
                return False
            if previous is None:
                raise projects.ProjectError("Paper continuation requires an existing funded job.")
            if (
                tuple(previous)[:10]
                != (
                    browser.owner,
                    locator,
                    browser.owner,
                    "terminal",
                    workspace_id,
                    project_id,
                    locator,
                    key,
                    "auxiliary",
                    0,
                )
                or tuple(previous)[10:14] != budget_row
            ):
                raise projects.ProjectError("Paper continuation requires reconciliation.")
            _precheck_paper_history(db, previous["job_id"])
            return True


def start_auxiliary(
    browser: BrowserAuthority,
    project_id: str,
    locator: str,
    operation_id: str,
    kind: str,
    reservation_owner: str,
    *,
    budget: tuple[int, int, Literal["all_provider", "metered"], Decimal | None],
    continue_paper: bool = False,
    funding: AuxiliaryFunding = "sponsored",
    require_new_paper: bool = False,
) -> AuxiliaryJob:
    """Caller holds canonical project authorization and logical reservation fence."""
    if kind not in (
        "proposal",
        "paper",
        "score",
        "eli5",
        "preview",
        "agentic",
        "research_qa",
        "text_conversion",
    ) or not all((project_id, locator, operation_id, reservation_owner)):
        raise projects.ProjectError("Auxiliary execution identity unavailable.")
    if (
        (continue_paper or require_new_paper)
        and kind != "paper"
        or (continue_paper and require_new_paper)
    ):
        raise projects.ProjectError("Auxiliary budget unavailable.")
    budget_row = _budget_values(budget)
    with role_fence(browser) as live:
        quota = _funding_quota(live, browser.owner, funding, budget_row[2], paper=kind == "paper")
        workspace_id = quota.workspace.workspace_id
        key = hashlib.sha256(
            repr((workspace_id, project_id, kind, operation_id)).encode()
        ).hexdigest()
        job = AuxiliaryJob(
            uuid4().hex,
            browser.owner,
            workspace_id,
            project_id,
            locator,
            operation_id,
            kind,
            reservation_owner,
            key,
            uuid4().hex,
        )
        with cloud_research._transaction() as db:
            _schema(db)
            _budget_schema(db)
            if (
                kind == "agentic"
                and db.execute(
                    "SELECT 1 FROM admitted_auxiliary_jobs_v1 WHERE kind='agentic' "
                    "AND operation_id=?",
                    (operation_id,),
                ).fetchone()
            ):
                raise projects.ProjectError("Agentic run already admitted.")
            previous = db.execute(
                "SELECT a.job_id,a.owner,a.locator,a.reservation_owner,j.status,"
                "j.workspace_id,j.project_id,"
                "j.project_relpath,j.idempotency_key,j.job_kind,j.session_slot "
                "FROM admitted_auxiliary_jobs_v1 a LEFT JOIN jobs j ON a.job_id=j.session_id "
                "WHERE a.workspace_id=? AND a.project_id=? AND a.kind=? AND a.operation_id=?",
                (workspace_id, project_id, kind, operation_id),
            ).fetchone()
            resume = False
            if require_new_paper and previous is not None:
                raise projects.ProjectError("Paper rewind was already funded; reopen and retry.")
            if continue_paper and previous is None:
                raise projects.ProjectError("Paper continuation requires an existing funded job.")
            if previous is not None:
                previous_id = previous["job_id"]
                if (
                    previous["owner"] != browser.owner
                    or previous["locator"] != locator
                    or previous["status"] != "terminal"
                    or previous["workspace_id"] != workspace_id
                    or previous["project_id"] != project_id
                    or previous["project_relpath"] != locator
                    or previous["idempotency_key"] != key
                    or previous["job_kind"] != "auxiliary"
                    or previous["session_slot"] != 0
                ):
                    raise projects.ProjectError("Auxiliary operation already admitted.")
                has_calls = db.execute(
                    "SELECT 1 FROM calls WHERE session_id=?", (previous_id,)
                ).fetchone()
                attempts_exist = db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='provider_attempts_v1'"
                ).fetchone()
                if (
                    attempts_exist
                    and db.execute(
                        "SELECT 1 FROM provider_attempts_v1 p LEFT JOIN calls c "
                        "ON p.attempt_id=c.call_id AND p.workspace_id=c.workspace_id "
                        "AND p.job_id=c.session_id "
                        "LEFT JOIN provider_binding_evidence_v1 b ON p.attempt_id=b.attempt_id "
                        "LEFT JOIN provider_receipt_evidence_v1 r "
                        "ON p.attempt_id=r.attempt_id AND p.receipt_digest=r.digest "
                        "WHERE p.job_id=? AND (c.call_id IS NULL OR b.attempt_id IS NULL "
                        "OR p.state!='settled' OR p.conflict=1 OR r.attempt_id IS NULL)",
                        (previous_id,),
                    ).fetchone()
                ):
                    raise projects.ProjectError("Auxiliary history requires reconciliation.")
                if continue_paper:
                    saved = db.execute(
                        "SELECT call_limit,token_limit,cost_scope,cost_limit_units "
                        "FROM admitted_auxiliary_budget_v1 WHERE job_id=?",
                        (previous_id,),
                    ).fetchone()
                    if (
                        previous["reservation_owner"] != reservation_owner
                        or saved is None
                        or tuple(saved) != budget_row
                        or db.execute(
                            "SELECT 1 FROM calls WHERE session_id=? "
                            "AND status IN ('reserved','unknown')",
                            (previous_id,),
                        ).fetchone()
                    ):
                        raise projects.ProjectError("Paper continuation requires reconciliation.")
                    _precheck_paper_history(db, previous_id)
                    job = replace(job, job_id=previous_id)
                    resume = True
                elif has_calls or kind == "agentic":
                    raise projects.ProjectError("Auxiliary operation already admitted.")
                else:
                    db.execute(
                        "DELETE FROM admitted_auxiliary_budget_v1 WHERE job_id=?", (previous_id,)
                    )
                    db.execute(
                        "DELETE FROM admitted_auxiliary_jobs_v1 WHERE job_id=?", (previous_id,)
                    )
                    db.execute("DELETE FROM jobs WHERE session_id=?", (previous_id,))
            if (
                funding == "sponsored"
                and (
                    quota.global_cap_units is None
                    or quota.user_cap_units is None
                    or (
                        not quota.global_cap_exempt
                        and cloud_research._global_call_amount_units_for_window(
                            db, quota.global_window_start, include_exempt=quota.include_exempt
                        )
                        >= quota.global_cap_units
                    )
                    or (
                        not quota.unlimited_admin
                        and cloud_research._user_call_amount_units(db, workspace_id)
                        >= quota.user_cap_units
                    )
                )
            ) or (
                not quota.unlimited_admin
                and cloud_research._user_call_tokens(db, workspace_id) >= quota.user_token_budget
            ):
                raise projects.ProjectError("Auxiliary funding allowance exhausted.")
            now = cloud_research._now()
            if resume:
                db.execute(
                    "UPDATE jobs SET status='running',process_epoch=?,updated_at=? "
                    "WHERE session_id=?",
                    (cloud_research._PROCESS_EPOCH, now, job.job_id),
                )
                db.execute(
                    "UPDATE admitted_auxiliary_budget_v1 SET lifetime=? WHERE job_id=?",
                    (job.lifetime, job.job_id),
                )
                return job
            db.execute(
                "INSERT INTO jobs(session_id,workspace_id,project_id,idempotency_key,"
                "status,created_at,updated_at,project_relpath,process_epoch,session_slot,"
                "job_kind) VALUES(?,?,?,?,'running',?,?,?,?,0,'auxiliary')",
                (
                    job.job_id,
                    workspace_id,
                    project_id,
                    key,
                    now,
                    now,
                    locator,
                    cloud_research._PROCESS_EPOCH,
                ),
            )
            db.execute(
                "INSERT INTO admitted_auxiliary_jobs_v1 VALUES(?,?,?,?,?,?,?,?)",
                (
                    job.job_id,
                    job.owner,
                    workspace_id,
                    project_id,
                    locator,
                    operation_id,
                    kind,
                    reservation_owner,
                ),
            )
            db.execute(
                "INSERT INTO admitted_auxiliary_budget_v1 VALUES(?,?,?,?,?,?)",
                (job.job_id, *budget_row, job.lifetime),
            )
        return job


def check_auxiliary_binding(
    db, job: AuxiliaryJob, policy: AdmissionPolicy, binding: InferenceBinding
) -> None:
    """Called inside the exact reserve_intent transaction, never prechecked."""
    if (
        job.job_id != policy.job_id
        or job.workspace_id != policy.workspace_id
        or job.locator != policy.project_relpath
        or policy.job_kind != "auxiliary"
        or job.owner != binding.owner
        or job.project_id != binding.project
        or job.operation_id != binding.operation_id
    ):
        raise projects.ProjectError("Auxiliary attempt binding changed.")
    _check(db, job, ("running",))
    if job.kind == "agentic":
        from sigma.provider_agentic_lifecycle import check_agentic_attempt

        check_agentic_attempt(db, job, binding.attempt_id)
    from sigma.provider_admission import _units

    budget = db.execute(
        "SELECT call_limit,token_limit,cost_scope,cost_limit_units "
        "FROM admitted_auxiliary_budget_v1 WHERE job_id=?",
        (job.job_id,),
    ).fetchone()
    if budget is None or tuple(budget) != (
        policy.call_limit,
        policy.token_limit,
        policy.cost_scope,
        _units(policy.cost_limit) if policy.cost_limit is not None else None,
    ):
        raise projects.ProjectError("Auxiliary budget changed.")


def _check(db, job: AuxiliaryJob, states: tuple[str, ...]):
    _schema(db)
    _budget_schema(db)
    row = db.execute(
        "SELECT owner,workspace_id,project_id,locator,operation_id,kind,reservation_owner "
        "FROM admitted_auxiliary_jobs_v1 WHERE job_id=?",
        (job.job_id,),
    ).fetchone()
    current = db.execute("SELECT * FROM jobs WHERE session_id=?", (job.job_id,)).fetchone()
    lifetime = db.execute(
        "SELECT lifetime FROM admitted_auxiliary_budget_v1 WHERE job_id=?", (job.job_id,)
    ).fetchone()
    if (
        lifetime is None
        or lifetime[0] != job.lifetime
        or row is None
        or tuple(row)
        != (
            job.owner,
            job.workspace_id,
            job.project_id,
            job.locator,
            job.operation_id,
            job.kind,
            job.reservation_owner,
        )
        or current is None
        or current["workspace_id"] != job.workspace_id
        or current["project_id"] != job.project_id
        or current["project_relpath"] != job.locator
        or current["idempotency_key"] != job.key
        or current["process_epoch"] != cloud_research._PROCESS_EPOCH
        or current["job_kind"] != "auxiliary"
        or current["session_slot"] != 0
        or current["status"] not in states
    ):
        raise projects.ProjectError("Auxiliary job ownership changed.")
    return current


def finish_auxiliary(job: AuxiliaryJob) -> None:
    """Release exact owned job after I/O ends, retaining unresolved liability."""
    with cloud_research._transaction() as db:
        current = _check(db, job, ("running", "stopping", "terminal"))
        if current["status"] == "terminal":
            return
        now = cloud_research._now()
        db.execute(
            "UPDATE calls SET status='unknown',updated_at=? "
            "WHERE session_id=? AND workspace_id=? AND status='reserved'",
            (now, job.job_id, job.workspace_id),
        )
        cloud_research._reconcile_claimed_unknown(db)
        db.execute(
            "UPDATE jobs SET status='terminal',updated_at=? WHERE session_id=?",
            (now, job.job_id),
        )
