"""Paper native claims use the exact registered auxiliary job and budget."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Literal
from unittest.mock import Mock, patch

import pytest

from sigma import cloud_auth, cloud_research, cloud_workspaces
from sigma.inference_adapter import Limits
from sigma.openai_connection import AuthContext
from sigma.projects import ProjectError
from sigma.provider_admission import FencedQuota
from sigma.provider_auxiliary_jobs import AuxiliaryJob, _budget_schema, _schema
from sigma.provider_lifecycle import BrowserAuthority, FencedRole
from sigma.provider_managed_legacy import NativeLegacySelection
from sigma.provider_native_claims import reserve_native_auxiliary_attempt
from sigma.provider_openai_authority import context_scope
from sigma.provider_project_fence import ExecutionIdentity, ProjectAdmission
from sigma.provider_registration import ExecutionBudget
from sigma.provider_router import SelectedProvider
from sigma.provider_routing import CatalogScope


def _fixture(tmp_path: Path, funding: str, scope_name: Literal["metered", "all_provider"]):
    database = tmp_path / "ledger.sqlite"
    workspace = cloud_workspaces.Workspace(
        "workspace", "hash", tmp_path, "owner@example.invalid", "owner"
    )
    quota = FencedQuota(workspace, False, False, 200_000_000, 200_000_000, 200_000, None, True)
    auth = __import__("sqlite3").connect(":memory:")
    auth.execute("BEGIN IMMEDIATE")
    live = FencedRole(cloud_auth.Principal("owner", "owner@example.invalid", "member"), auth)
    scope = CatalogScope("owner", "personal", "openai", "principal", None, None, "g", "v")
    selected = SelectedProvider(
        "personal",
        "chatgpt_sponsored" if funding == "sponsored" else "chatgpt",
        "openai",
        "gpt-6.1-sol",
        "high",
        scope,
        transport_mode="chatgpt",
    )
    job_id = "paper-job"
    operation_id = "paper-run"
    locator = "project/example"
    key = (
        __import__("hashlib")
        .sha256(repr(("workspace", "project", "paper", operation_id)).encode())
        .hexdigest()
    )
    job = AuxiliaryJob(
        job_id,
        "owner",
        "workspace",
        "project",
        locator,
        operation_id,
        "paper",
        "owner",
        key,
        "lifetime",
    )
    budget = ExecutionBudget(
        8,
        100_000,
        Decimal(10),
        scope_name,
        Limits(60, 20_000, 20_000, 12_000),
    )
    payload = {
        "model": selected.model,
        "reasoning": {"effort": selected.effort},
        "instructions": "fixture",
        "input": [{"role": "user", "content": "fixture"}],
        "store": False,
        "stream": True,
    }
    proof = ProjectAdmission(
        "owner",
        "workspace",
        "project",
        "/private/project",
        locator,
        ExecutionIdentity("paper", operation_id),
        (1, 1),
    )
    with (
        patch.object(cloud_research, "_database", return_value=database),
        patch.object(cloud_research, "standalone_call_reservation", return_value=(0.10, 100)),
    ):
        assert budget.cost_limit is not None
        with cloud_research._transaction() as db:
            _schema(db)
            _budget_schema(db)
            db.execute(
                "INSERT INTO jobs(session_id,workspace_id,project_id,idempotency_key,status,"
                "created_at,updated_at,project_relpath,process_epoch,session_slot,job_kind) "
                "VALUES(?,?,?,?, 'running',?,?,?,?,0,'auxiliary')",
                (
                    job_id,
                    "workspace",
                    "project",
                    key,
                    "now",
                    "now",
                    locator,
                    cloud_research._PROCESS_EPOCH,
                ),
            )
            db.execute(
                "INSERT INTO admitted_auxiliary_jobs_v1 VALUES(?,?,?,?,?,?,?,?)",
                (job_id, "owner", "workspace", "project", locator, operation_id, "paper", "owner"),
            )
            db.execute(
                "INSERT INTO admitted_auxiliary_budget_v1 VALUES(?,?,?,?,?,?)",
                (
                    job_id,
                    budget.call_limit,
                    budget.token_limit,
                    scope_name,
                    cloud_research._ceiling_units(budget.cost_limit),
                    "lifetime",
                ),
            )
        with (
            patch("sigma.provider_native_claims.current_project_admission", return_value=proof),
            patch("sigma.provider_native_claims.locked_job_quota", return_value=quota),
        ):
            attempt = reserve_native_auxiliary_attempt(live, selected, job, budget, payload, 12_000)
        with cloud_research._transaction() as db:
            call = db.execute(
                "SELECT session_id,status,amount_usd,token_reservation FROM calls WHERE call_id=?",
                (attempt.call_id,),
            ).fetchone()
            sidecar = db.execute(
                "SELECT job_id,funding,state,kind FROM native_auxiliary_claims_v1 WHERE call_id=?",
                (attempt.call_id,),
            ).fetchone()
            assert next(iter(call)) == job_id
            assert tuple(call)[1] == "reserved"
            assert tuple(sidecar) == (job_id, funding, "intent", "paper")
            assert call["token_reservation"] > 0
            assert call["amount_usd"] == (0.10 if funding == "sponsored" else 0.0)
        auth.close()
        return attempt, payload, selected, job, budget, quota, live, database


def test_sponsored_native_paper_claim_settles_and_conflict_is_held(tmp_path: Path) -> None:
    attempt, _payload, _selected, _job, _budget, _quota, _live, database = _fixture(
        tmp_path, "sponsored", "all_provider"
    )
    response = {
        "usage": {
            "input_tokens": 20,
            "output_tokens": 10,
            "input_tokens_details": {"cached_tokens": 0},
        }
    }
    attempt.dispatched = True
    with patch.object(cloud_research, "_database", return_value=database):
        cloud_research.settle_provider_attempt(attempt, response)
        with cloud_research._transaction() as db:
            assert (
                db.execute(
                    "SELECT state FROM native_auxiliary_claims_v1 WHERE call_id=?",
                    (attempt.call_id,),
                ).fetchone()[0]
                == "settled"
            )
        cloud_research.settle_provider_attempt(
            attempt, {**response, "usage": {**response["usage"], "input_tokens": 21}}
        )
        with cloud_research._transaction() as db:
            assert (
                db.execute(
                    "SELECT state FROM native_auxiliary_claims_v1 WHERE call_id=?",
                    (attempt.call_id,),
                ).fetchone()[0]
                == "conflict"
            )
            assert (
                db.execute(
                    "SELECT status FROM calls WHERE call_id=?", (attempt.call_id,)
                ).fetchone()[0]
                == "unknown"
            )


def test_personal_native_paper_claim_has_zero_usd_and_real_token_hold(tmp_path: Path) -> None:
    attempt, _payload, _selected, job, _budget, _quota, _live, database = _fixture(
        tmp_path, "personal", "metered"
    )
    with (
        patch.object(cloud_research, "_database", return_value=database),
        cloud_research._transaction() as db,
    ):
        call = db.execute(
            "SELECT session_id,amount_usd,token_reservation FROM calls WHERE call_id=?",
            (attempt.call_id,),
        ).fetchone()
        assert call["session_id"] == job.job_id
        assert call["amount_usd"] == 0.0
        assert call["token_reservation"] > 0


def test_personal_native_paper_rejects_all_provider_dollar_cap(tmp_path: Path) -> None:
    database = tmp_path / "ledger.sqlite"
    workspace = cloud_workspaces.Workspace(
        "workspace", "hash", tmp_path, "owner@example.invalid", "owner"
    )
    auth = __import__("sqlite3").connect(":memory:")
    auth.execute("BEGIN IMMEDIATE")
    live = FencedRole(cloud_auth.Principal("owner", "owner@example.invalid", "member"), auth)
    selected = SelectedProvider(
        "personal",
        "chatgpt",
        "openai",
        "gpt-6.1-sol",
        "high",
        CatalogScope("owner", "personal", "openai", "principal", None, None, "g", "v"),
        transport_mode="chatgpt",
    )
    job = AuxiliaryJob(
        "job",
        "owner",
        "workspace",
        "project",
        "locator",
        "run",
        "paper",
        "owner",
        "key",
        "lifetime",
    )
    budget = ExecutionBudget(2, 100, Decimal(1), "all_provider", Limits(60, 1000, 1000, 100))
    proof = ProjectAdmission(
        "owner",
        "workspace",
        "project",
        "/private/project",
        "locator",
        ExecutionIdentity("paper", "run"),
        (1, 1),
    )
    with (
        patch.object(cloud_research, "_database", return_value=database),
        patch("sigma.provider_native_claims.current_project_admission", return_value=proof),
        patch(
            "sigma.provider_native_claims.locked_job_quota", return_value=Mock(workspace=workspace)
        ),
        pytest.raises(ProjectError, match="subscription liability"),
    ):
        reserve_native_auxiliary_attempt(
            live,
            selected,
            job,
            budget,
            {
                "model": selected.model,
                "reasoning": {"effort": "high"},
                "instructions": "x",
                "input": "y",
                "stream": True,
            },
            100,
        )
    auth.close()


@pytest.mark.parametrize(
    ("tamper", "diagnostic"),
    [
        ("project", "Verified native paper auxiliary claim changed"),
        ("budget", "Original admitted paper job or budget changed"),
    ],
)
def test_native_paper_rejects_foreign_project_or_budget_drift_without_new_call(
    tmp_path: Path, tamper: str, diagnostic: str
) -> None:
    _attempt, payload, selected, job, budget, quota, _live, database = _fixture(
        tmp_path, "personal", "metered"
    )
    proof = ProjectAdmission(
        "owner",
        "workspace",
        "project",
        "/private/project",
        job.locator,
        ExecutionIdentity("paper", job.operation_id),
        (1, 1),
    )
    auth = __import__("sqlite3").connect(":memory:")
    auth.execute("BEGIN IMMEDIATE")
    live = FencedRole(cloud_auth.Principal("owner", "owner@example.invalid", "member"), auth)
    scoped_job = replace(job, project_id="foreign-project") if tamper == "project" else job
    scoped_budget = (
        replace(budget, call_limit=budget.call_limit - 1) if tamper == "budget" else budget
    )
    try:
        with (
            patch.object(cloud_research, "_database", return_value=database),
            patch("sigma.provider_native_claims.current_project_admission", return_value=proof),
            patch("sigma.provider_native_claims.locked_job_quota", return_value=quota),
        ):
            with cloud_research._transaction() as db:
                before = db.execute(
                    "SELECT COUNT(*) FROM calls WHERE session_id=?", (job.job_id,)
                ).fetchone()[0]
            with pytest.raises(ProjectError, match=diagnostic):
                reserve_native_auxiliary_attempt(
                    live, selected, scoped_job, scoped_budget, payload, 12_000
                )
            with cloud_research._transaction() as db:
                after = db.execute(
                    "SELECT COUNT(*) FROM calls WHERE session_id=?", (job.job_id,)
                ).fetchone()[0]
            assert before == after == 1
    finally:
        auth.close()


@pytest.mark.parametrize("tamper", ["secondary", "owner", "connection", "generation"])
def test_native_paper_rejects_unverified_selection_without_reservation(
    tmp_path: Path, tamper: str
) -> None:
    _attempt, payload, selected, job, budget, quota, _live, database = _fixture(
        tmp_path, "sponsored", "all_provider"
    )
    proof = ProjectAdmission(
        "owner",
        "workspace",
        "project",
        "/private/project",
        job.locator,
        ExecutionIdentity("paper", job.operation_id),
        (1, 1),
    )
    auth = __import__("sqlite3").connect(":memory:")
    auth.execute("BEGIN IMMEDIATE")
    live = FencedRole(cloud_auth.Principal("owner", "owner@example.invalid", "member"), auth)

    def snapshot():
        with cloud_research._transaction() as db:
            return tuple(
                [tuple(row) for row in db.execute(query)]
                for query in (
                    "SELECT * FROM calls ORDER BY call_id",
                    "SELECT * FROM native_auxiliary_claims_v1 ORDER BY call_id",
                    "SELECT * FROM provider_job_caps_v1 ORDER BY job_id",
                    "SELECT * FROM admitted_auxiliary_budget_v1 ORDER BY job_id",
                )
            )

    try:
        with (
            patch.object(cloud_research, "_database", return_value=database),
            patch("sigma.provider_native_claims.current_project_admission", return_value=proof),
            patch(
                "sigma.provider_native_claims.locked_job_quota", return_value=quota
            ) as quota_read,
            patch.object(cloud_research, "standalone_call_reservation") as reserve,
        ):
            before = snapshot()
            if tamper == "generation":
                # The typed catalog scope denies an empty generation before claim admission.
                with pytest.raises(ValueError, match="Invalid catalog scope"):
                    replace(selected.scope, authorization_generation="")
            else:
                if tamper == "secondary":
                    changed = replace(selected, slot="secondary")
                elif tamper == "owner":
                    changed = replace(selected, scope=replace(selected.scope, owner="foreign"))
                else:
                    changed = replace(selected, connection_id="foreign-connection")
                with pytest.raises(
                    ProjectError, match="Verified native paper auxiliary claim changed"
                ):
                    reserve_native_auxiliary_attempt(live, changed, job, budget, payload, 12_000)
            quota_read.assert_not_called()
            reserve.assert_not_called()
            assert snapshot() == before
            assert len(before[0]) == 1
    finally:
        auth.close()


def test_native_paper_rotated_credential_rejected_before_reservation(tmp_path: Path) -> None:
    _attempt, payload, selected, job, budget, _quota, _live, database = _fixture(
        tmp_path, "sponsored", "all_provider"
    )
    browser = BrowserAuthority(job.owner, "generation", "proof")
    original = AuthContext(
        mode="chatgpt",
        identity="cloud_sponsor:hash:fixture",
        token="original-fixture-token",
        status="connected",
    )
    rotated = AuthContext(
        mode="chatgpt",
        identity="cloud_sponsor:hash:fixture",
        token="rotated-fixture-token",
        status="connected",
    )
    scope = context_scope(browser, selected.kind, original)
    selected = replace(selected, connection_id=scope.connection_id, scope=scope)
    assert context_scope(browser, selected.kind, rotated) != scope
    reserve = Mock(side_effect=AssertionError("Unexpected physical reservation"))
    native = NativeLegacySelection(
        Mock(),
        browser,
        selected,
        job.project_id,
        "/private/project",
        execution=ExecutionIdentity("paper", job.operation_id),
        auxiliary_claim_port=reserve,
        auxiliary_job=job,
        execution_budget=budget,
    )

    @asynccontextmanager
    async def credential_writer(_browser):
        yield rotated

    def snapshot():
        with cloud_research._transaction() as db:
            return tuple(
                [tuple(row) for row in db.execute(query)]
                for query in (
                    "SELECT * FROM calls ORDER BY call_id",
                    "SELECT * FROM native_auxiliary_claims_v1 ORDER BY call_id",
                    "SELECT * FROM provider_job_caps_v1 ORDER BY job_id",
                    "SELECT * FROM admitted_auxiliary_budget_v1 ORDER BY job_id",
                )
            )

    with (
        patch.object(cloud_research, "_database", return_value=database),
        patch.object(NativeLegacySelection, "verify_context", return_value=original),
        patch("sigma.provider_project_fence.execution_locator", return_value=job.locator),
        patch(
            "sigma.provider_openai_authority.sponsored_plan_credential_fence",
            side_effect=credential_writer,
        ),
    ):
        before = snapshot()
        with pytest.raises(ProjectError, match="Managed native paper credential changed"):
            asyncio.run(native.claim_auxiliary_attempt(original, job, budget, payload, 12_000))
        reserve.assert_not_called()
        assert snapshot() == before
        assert len(before[0]) == 1
