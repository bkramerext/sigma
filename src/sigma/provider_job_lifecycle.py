"""Detached funded research job ownership; caller holds the domain worker lock."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, closing
from decimal import Decimal
from typing import Any, Literal, Protocol

from sigma import cloud_research, cloud_sponsor, cloud_workspaces, projects, research_role_ingress
from sigma.provider_admission import _schema as _admission_schema
from sigma.provider_lifecycle import BrowserAuthority, locked_job_quota, role_fence
from sigma.provider_project_fence import execution_locator
from sigma.provider_research_auxiliary import ResearchAuxiliaryIntent
from sigma.provider_settlement_proof import (
    ResearchSettlementProof,
    read_research_auxiliary_settlement,
)


class ResearchAuxiliaryRoute(Protocol):
    def __call__(
        self, intent: ResearchAuxiliaryIntent, *, verify_checkpoint: Callable[[], None]
    ) -> AbstractAsyncContextManager[research_role_ingress.ResearchRoleRoute]: ...


class FundedResearchJobs:
    """Only the server may construct this authority; no legacy job adoption."""

    def __init__(
        self,
        browser: BrowserAuthority,
        budget: tuple[int, int, Literal["all_provider", "metered"], Decimal | None],
        *,
        funding: Literal["sponsored", "personal", "google_project"] = "sponsored",
        auxiliary_lifecycle: ResearchAuxiliaryRoute | None = None,
    ) -> None:
        self.browser = browser
        self.funding = funding
        calls, tokens, scope, dollars = budget
        if (
            funding not in ("sponsored", "personal", "google_project")
            or (funding == "personal" and scope != "metered")
            or type(calls) is not int
            or calls < 1
            or type(tokens) is not int
            or tokens < 1
            or scope not in ("all_provider", "metered")
            or not isinstance(dollars, Decimal)
            or not dollars.is_finite()
            or dollars < 0
        ):
            raise projects.ProjectError("Funded research budget unavailable.")
        self._cap = (scope, cloud_research._ceiling_units(dollars), calls, tokens)
        self._original_budget = budget
        self._auxiliary_lifecycle = auxiliary_lifecycle

    def auxiliary_route(
        self, intent: ResearchAuxiliaryIntent, *, verify_checkpoint: Callable[[], None]
    ) -> AbstractAsyncContextManager[research_role_ingress.ResearchRoleRoute]:
        """Use the server-injected registered lifecycle, never a caller-supplied cap."""
        if self._auxiliary_lifecycle is None:
            raise projects.ProjectError("Registered research auxiliary lifecycle unavailable.")
        return self._auxiliary_lifecycle(intent, verify_checkpoint=verify_checkpoint)

    def auxiliary_settlement(
        self,
        intent: ResearchAuxiliaryIntent,
        *,
        claim_id: str,
        wire_sha256: str,
        family: str,
        model: str,
        effort: str,
    ) -> ResearchSettlementProof | None:
        """Re-read exact closed-task accounting under the original funded cap."""
        if self._auxiliary_lifecycle is None:
            return None
        with role_fence(self.browser) as live:
            workspace = cloud_workspaces.current()
            if workspace is None or workspace.verified_subject != live.principal.subject:
                return None
            return read_research_auxiliary_settlement(
                intent,
                claim_id=claim_id,
                wire_sha256=wire_sha256,
                family=family,
                model=model,
                effort=effort,
                budget=self._original_budget,
            )

    def _check_budget(self, db, workspace_id, run_id, *, creating=False):
        _admission_schema(db)
        existing = db.execute(
            "SELECT cost_scope,cost_limit_units,call_limit,token_limit FROM provider_job_caps_v1 "
            "WHERE workspace_id=? AND job_id=?",
            (workspace_id, run_id),
        ).fetchone()
        if creating:
            if (
                existing is not None
                or db.execute(
                    "SELECT 1 FROM calls WHERE session_id=? LIMIT 1", (run_id,)
                ).fetchone()
            ):
                raise projects.ProjectError("Historical research budget requires reconciliation.")
            db.execute(
                "INSERT INTO provider_job_caps_v1 "
                "(workspace_id,job_id,cost_scope,cost_limit_units,call_limit,token_limit) "
                "VALUES (?,?,?,?,?,?)",
                (workspace_id, run_id, *self._cap),
            )
        elif existing is None or tuple(existing) != self._cap:
            raise projects.ProjectError(
                "Existing research budget changed or requires reconciliation."
            )

    def verified_budget(
        self, path: str, record: dict[str, Any]
    ) -> tuple[int, int, Literal["all_provider", "metered"], Decimal | None]:
        """Return the trusted original cap only for the exact durable job.

        Historical evidence reads do not require current provider eligibility.
        No schema creation or ledger mutation, and no permission to send.
        """
        identity = self._identity(path, record)
        with role_fence(self.browser) as live:
            workspace = cloud_workspaces.current()
            if workspace is None or workspace.verified_subject != live.principal.subject:
                raise projects.ProjectError("Research budget workspace changed.")
            uri = cloud_research._database().resolve().as_uri() + "?mode=ro"
            try:
                with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
                    db.row_factory = sqlite3.Row
                    db.execute("BEGIN")
                    if (
                        self._check_job(db, identity, self.browser.owner, workspace.workspace_id)
                        is None
                    ):
                        raise projects.ProjectError("Research budget is not durably registered.")
                    cap = db.execute(
                        "SELECT cost_scope,cost_limit_units,call_limit,token_limit "
                        "FROM provider_job_caps_v1 WHERE workspace_id=? AND job_id=?",
                        (workspace.workspace_id, identity[0]),
                    ).fetchone()
                    if cap is None or tuple(cap) != self._cap:
                        raise projects.ProjectError("Existing research budget changed.")
                    return self._original_budget
            except (sqlite3.Error, OSError):
                raise projects.ProjectError("Research budget is not durably registered.") from None

    def validate_resume_budget(self, path: str, record: dict[str, Any]) -> None:
        """Synchronous preflight; rechecked atomically when the worker claims."""
        identity = self._identity(path, record)
        with role_fence(self.browser) as live:
            from sigma.provider_inventory import _live_policy

            eligible, _forced = _live_policy(live)
            if self.funding == "sponsored" and (
                not eligible or cloud_sponsor.inference_provider() != "api_key"
            ):
                raise projects.ProjectError("Funded research authorization unavailable.")
            quota = locked_job_quota(live, self.browser.owner, self.funding)
            workspace_id = quota.workspace.workspace_id
            with cloud_research._transaction() as db:
                self._schema(db)
                if self._check_job(db, identity, self.browser.owner, workspace_id) is None:
                    raise projects.ProjectError("Research budget is not durably registered.")
                self._check_budget(db, workspace_id, identity[0])

    def _identity(self, path: str, record: dict[str, Any]) -> tuple[str, str, str, str]:
        run_id = record.get("id")
        project_id = record.get("project_id")
        key = record.get("idempotency_key")
        if (
            record.get("inference_admission_version") != research_role_ingress.VERSION
            or not isinstance(run_id, str)
            or not run_id
            or not isinstance(project_id, str)
            or not project_id
            or not isinstance(key, str)
            or not key
            or record.get("project_path") != path
            or projects.inspect_project(path).project.id != project_id
        ):
            raise projects.ProjectError("Funded research identity changed.")
        return run_id, project_id, key, execution_locator(self.browser, path)

    @staticmethod
    def _schema(db) -> None:
        db.execute(
            """CREATE TABLE IF NOT EXISTS admitted_research_jobs_v1 (
                session_id TEXT PRIMARY KEY,
                owner TEXT NOT NULL,
                workspace_id TEXT NOT NULL,
                project_id TEXT NOT NULL,
                project_relpath TEXT NOT NULL,
                idempotency_key TEXT NOT NULL
            )"""
        )

    @staticmethod
    def _check_job(db, identity, owner, workspace_id):
        run_id, project_id, key, locator = identity
        marker = db.execute(
            "SELECT owner,workspace_id,project_id,project_relpath,idempotency_key "
            "FROM admitted_research_jobs_v1 WHERE session_id=?",
            (run_id,),
        ).fetchone()
        job = db.execute("SELECT * FROM jobs WHERE session_id=?", (run_id,)).fetchone()
        expected = (owner, workspace_id, project_id, locator, key)
        if marker is None and job is None:
            return None
        if (
            marker is None
            or tuple(marker) != expected
            or job is None
            or job["workspace_id"] != workspace_id
            or job["project_id"] != project_id
            or job["project_relpath"] != locator
            or job["idempotency_key"] != key
            or job["job_kind"] != "research"
            or job["session_slot"] != 1
        ):
            raise projects.ProjectError("Funded research job ownership changed.")
        return job

    def prepare_and_claim(self, path: str, record: dict[str, Any], project_limit: int) -> bool:
        identity = self._identity(path, record)
        run_id, project_id, key, locator = identity
        if type(project_limit) is not int or project_limit < 1:
            raise projects.ProjectError("Invalid project running limit.")
        with role_fence(self.browser) as live:
            from sigma.provider_inventory import _live_policy

            eligible, _forced = _live_policy(live)
            if self.funding == "sponsored" and (
                not eligible or cloud_sponsor.inference_provider() != "api_key"
            ):
                raise projects.ProjectError("Funded research authorization unavailable.")
            quota = locked_job_quota(live, self.browser.owner, self.funding)
            owner = quota.workspace.workspace_id
            with cloud_research._transaction() as db:
                self._schema(db)
                job = self._check_job(db, identity, self.browser.owner, owner)
                self._check_budget(db, owner, run_id, creating=job is None)
                now = cloud_research._now()
                if job is not None and job["status"] not in ("queued", "paused", "interrupted"):
                    raise projects.ProjectError("Funded research job is not claimable.")
                if db.execute(
                    "SELECT 1 FROM calls WHERE session_id=? AND status='reserved' LIMIT 1",
                    (run_id,),
                ).fetchone():
                    raise projects.ProjectError("Funded research has an unsettled reservation.")
                if (
                    self.funding == "sponsored"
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
                            and cloud_research._user_call_amount_units(db, owner)
                            >= quota.user_cap_units
                        )
                    )
                ) or (
                    not quota.unlimited_admin
                    and cloud_research._user_call_tokens(db, owner) >= quota.user_token_budget
                ):
                    raise projects.ProjectError("Funded research allowance exhausted.")
                if job is None or job["status"] != "queued":
                    cloud_research._require_research_queue_capacity(db, owner, run_id)
                if job is None:
                    db.execute(
                        "INSERT INTO jobs(session_id,workspace_id,project_id,idempotency_key,"
                        "status,created_at,updated_at,project_relpath,process_epoch,session_slot,"
                        "job_kind) VALUES(?,?,?,?,'queued',?,?,?,?,1,'research')",
                        (
                            run_id,
                            owner,
                            project_id,
                            key,
                            now,
                            now,
                            locator,
                            cloud_research._PROCESS_EPOCH,
                        ),
                    )
                    db.execute(
                        "INSERT INTO admitted_research_jobs_v1 VALUES (?,?,?,?,?,?)",
                        (run_id, self.browser.owner, owner, project_id, locator, key),
                    )
                else:
                    # The domain holds the exclusive worker lock. Transfer a clean
                    # deferred slot to this process before returning a capacity wait.
                    db.execute(
                        "UPDATE jobs SET status='queued',process_epoch=?,updated_at=? "
                        "WHERE session_id=?",
                        (cloud_research._PROCESS_EPOCH, now, run_id),
                    )
                user_limit, global_limit, _, _ = cloud_research._evaluation_queue_limits()
                active = "('running','stopping')"
                project_count = db.execute(
                    "SELECT COUNT(*) FROM jobs WHERE job_kind='research' AND session_slot=1 "
                    f"AND project_id=? AND status IN {active}",
                    (project_id,),
                ).fetchone()[0]
                user_count = db.execute(
                    "SELECT COUNT(*) FROM jobs WHERE job_kind='research' "
                    f"AND workspace_id=? AND status IN {active}",
                    (owner,),
                ).fetchone()[0]
                global_count = db.execute(
                    f"SELECT COUNT(*) FROM jobs WHERE job_kind='research' AND status IN {active}"
                ).fetchone()[0]
                if (
                    project_count >= project_limit
                    or user_count >= user_limit
                    or global_count >= global_limit
                ):
                    return False
                db.execute(
                    "UPDATE jobs SET status='running',process_epoch=?,updated_at=? "
                    "WHERE session_id=? AND status='queued'",
                    (cloud_research._PROCESS_EPOCH, now, run_id),
                )
                return True

    def finish(self, path: str, record: dict[str, Any]) -> None:
        identity = self._identity(path, record)
        run_id = identity[0]
        # Settlement must remain possible after logout; the worker's exact
        # durable ownership and process epoch are the authority here.
        owner = cloud_research._workspace_id()
        with cloud_research._transaction() as db:
            self._schema(db)
            job = self._check_job(db, identity, self.browser.owner, owner)
            if job is None:
                # Stop before admission did not consume a queue slot.
                return
            if job["process_epoch"] != cloud_research._PROCESS_EPOCH or job["status"] not in (
                "queued",
                "running",
                "stopping",
                "paused",
                "terminal",
                "interrupted",
            ):
                raise projects.ProjectError("Funded research worker ownership changed.")
            # The caller has left provider I/O and holds the worker lock.
            # An absent receipt is unknown, never a refund or a replay permit.
            db.execute(
                "UPDATE calls SET status='unknown',updated_at=? "
                "WHERE session_id=? AND workspace_id=? AND status='reserved'",
                (cloud_research._now(), run_id, owner),
            )
            cloud_research._reconcile_claimed_unknown(db)
            from sigma.provider_research_auxiliary import close_research_auxiliary_for_job

            close_research_auxiliary_for_job(
                db, run_id, self.browser.owner, owner, identity[1], identity[3]
            )
            state = record.get("status")
            if state in ("ended", "completed", "failed"):
                next_state = "terminal"
            elif state in ("paused", "stopped"):
                next_state = "paused"
            elif state == "interrupted":
                next_state = "interrupted"
            else:
                raise projects.ProjectError("Funded research completion state is invalid.")
            if job["status"] in ("paused", "terminal", "interrupted"):
                if job["status"] != next_state:
                    raise projects.ProjectError("Funded research completion state changed.")
                return
            db.execute(
                "UPDATE jobs SET status=?,updated_at=? WHERE session_id=?",
                (next_state, cloud_research._now(), run_id),
            )
