"""Detached funded research job ownership; caller holds the domain worker lock."""

from __future__ import annotations

from typing import Any

from sigma import cloud_research, cloud_sponsor, projects, research_role_ingress
from sigma.provider_lifecycle import BrowserAuthority, locked_job_quota, role_fence
from sigma.provider_project_fence import execution_locator


class FundedResearchJobs:
    """Only the server may construct this authority; no legacy job adoption."""

    def __init__(self, browser: BrowserAuthority) -> None:
        self.browser = browser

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
            if not eligible or cloud_sponsor.inference_provider() != "api_key":
                raise projects.ProjectError("Funded research authorization unavailable.")
            quota = locked_job_quota(live, self.browser.owner, "sponsored")
            owner = quota.workspace.workspace_id
            with cloud_research._transaction() as db:
                self._schema(db)
                job = self._check_job(db, identity, self.browser.owner, owner)
                now = cloud_research._now()
                if job is not None and job["status"] not in ("queued", "paused", "interrupted"):
                    raise projects.ProjectError("Funded research job is not claimable.")
                if db.execute(
                    "SELECT 1 FROM calls WHERE session_id=? AND status='reserved' LIMIT 1",
                    (run_id,),
                ).fetchone():
                    raise projects.ProjectError("Funded research has an unsettled reservation.")
                if (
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
                        and (
                            cloud_research._user_call_amount_units(db, owner)
                            >= quota.user_cap_units
                            or cloud_research._user_call_tokens(db, owner)
                            >= quota.user_token_budget
                        )
                    )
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
