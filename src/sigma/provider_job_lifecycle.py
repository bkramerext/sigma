"""Detached funded research job ownership; caller holds the domain worker lock."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, closing
from decimal import Decimal
from typing import Any, Literal, Protocol

from sigma import (
    cloud_research,
    cloud_sponsor,
    cloud_workspaces,
    project_collaboration,
    projects,
    research_role_ingress,
)
from sigma.inference_adapter import InferenceBinding
from sigma.provider_accounting import covers_requested_cost
from sigma.provider_admission import (
    _binding_json,
    _digest,
    _freeze_input_cap,
    _read_frozen_input_policy,
    _units,
)
from sigma.provider_admission import _schema as _admission_schema
from sigma.provider_lifecycle import BrowserAuthority, locked_job_quota, role_fence
from sigma.provider_project_fence import (
    ExecutionIdentity,
    execution_locator,
    project_admission_fence,
)
from sigma.provider_research_auxiliary import ResearchAuxiliaryIntent
from sigma.provider_settlement_proof import (
    ResearchSettlementProof,
    read_research_auxiliary_settlement,
)


class ResearchAuxiliaryRoute(Protocol):
    def __call__(
        self, intent: ResearchAuxiliaryIntent, *, verify_checkpoint: Callable[[], None]
    ) -> AbstractAsyncContextManager[research_role_ingress.ResearchRoleRoute]: ...


def require_cumulative_input_limit(expected: int | None, requested: object) -> None:
    """Compare trusted budget to the exact effective or saved session setting."""
    if (
        (expected is not None and (type(expected) is not int or not 0 < expected <= 2**63 - 1))
        or (
            requested is not None and (type(requested) is not int or not 0 < requested <= 2**63 - 1)
        )
        or requested != expected
    ):
        raise projects.ProjectError("Registered research input cap changed.")


def _retired_research_attempts(
    db: sqlite3.Connection,
    workspace_id: str,
    owner: str,
    project_id: str,
    session_id: str,
    record: dict[str, Any],
    *,
    orphaned: bool = False,
) -> tuple[set[str], set[str]]:
    """Find unfinished role slots whose original physical attempt cannot be reused.

    Under the worker fence, an unknown (or settled but unpublished) ledger
    attempt is closed for execution. Its liability and call count survive.
    Fresh research may use a new ID and the original remaining budget; no
    receipt, output, or refund is manufactured. A pre-claim checkpoint has no
    physical call to replay. Never adopt conflicting or native allowance rows.
    """
    roles: set[str] = set()
    reviews: set[str] = set()
    closed = {"interrupted", "failed", "incomplete"}
    if orphaned:
        closed.add("running")
    native_table = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='native_session_attempts_v1'"
    ).fetchone()
    steps = record.get("steps", [])
    supervisor = record.get("supervisor_reviews", [])
    for step, destination in (
        [(step, roles) for step in steps] + [(review, reviews) for review in supervisor]
    ):
        attempt_id = step.get("id")
        observation = step.get("inference_observation")
        if (
            step.get("status") not in closed
            or not isinstance(attempt_id, str)
            or not attempt_id
            or sum(item.get("id") == attempt_id for item in steps + supervisor) != 1
            or step.get("inference_admission_version") != research_role_ingress.VERSION
            or (
                destination is roles
                and (
                    step.get("role") not in ("investigator", "skeptic")
                    or step.get("attempt_id") != attempt_id
                    or type(step.get("cycle")) is not int
                    or step["cycle"] < 1
                    or not any(
                        branch.get("strategy_id") == step.get("strategy_id")
                        for branch in record.get("strategy_runs", [])
                    )
                    or "output" in step
                )
            )
        ):
            continue
        if (
            native_table
            and db.execute(
                "SELECT 1 FROM native_session_attempts_v1 WHERE attempt_id=?", (attempt_id,)
            ).fetchone()
        ):
            continue
        row = db.execute(
            "SELECT * FROM provider_attempts_v1 WHERE attempt_id=?", (attempt_id,)
        ).fetchone()
        call = db.execute(
            "SELECT workspace_id,session_id,status,token_reservation FROM calls WHERE call_id=?",
            (attempt_id,),
        ).fetchone()
        if row is None and call is None:
            snapshot = db.execute(
                "SELECT 1 FROM provider_binding_evidence_v1 WHERE attempt_id=?", (attempt_id,)
            ).fetchone()
            if observation is None and snapshot is None:
                destination.add(attempt_id)
            continue
        if (
            row is None
            or call is None
            or row["workspace_id"] != workspace_id
            or row["job_id"] != session_id
            or row["operation_id"] != session_id
            or row["conflict"]
            or row["state"] not in ("unknown", "settled")
            or tuple(call)
            != (
                workspace_id,
                session_id,
                "unknown" if row["state"] == "unknown" else "usage_estimated",
                row["token_hold"],
            )
            or type(row["token_hold"]) is not int
            or not 0 <= row["token_hold"] <= row["input_bound"] + row["output_bound"]
            or (
                row["state"] == "unknown"
                and (
                    row["token_hold"] != row["input_bound"] + row["output_bound"]
                    or row["charged_units"] is not None
                )
            )
            or (
                row["funding"] != "personal"
                and (
                    type(row["held_units"]) is not int
                    or row["held_units"] < 0
                    or (
                        row["state"] == "settled"
                        and (
                            type(row["charged_units"]) is not int
                            or not 0 <= row["charged_units"] <= row["held_units"]
                        )
                    )
                )
            )
        ):
            continue
        snapshot = db.execute(
            "SELECT binding_json,session_generation FROM provider_binding_evidence_v1 "
            "WHERE attempt_id=?",
            (attempt_id,),
        ).fetchone()
        if snapshot is None or not snapshot["session_generation"]:
            continue
        try:
            binding = InferenceBinding(**json.loads(snapshot["binding_json"]))
        except (TypeError, ValueError, projects.ProjectError):
            continue
        if (
            _binding_json(binding) != snapshot["binding_json"]
            or _digest(binding) != row["binding_digest"]
            or (binding.owner, binding.project, binding.operation_id, binding.attempt_id)
            != (owner, project_id, session_id, attempt_id)
            or (binding.family, binding.kind, binding.funding, binding.model, binding.effort)
            != (row["family"], row["kind"], row["funding"], row["model"], row["effort"])
            or (
                observation is not None
                and (
                    not isinstance(observation, dict)
                    or observation.get("attempt_id") != attempt_id
                    or observation.get("claim_id") != row["claim_id"]
                    or observation.get("request_sha256") != row["wire_sha"]
                    or observation.get("request_bytes") != row["wire_bytes"]
                    or observation.get("connection_id") != binding.connection_id
                )
            )
        ):
            continue
        destination.add(attempt_id)
    return roles, reviews


def _has_unaccounted_research_calls(
    db: sqlite3.Connection,
    workspace_id: str,
    owner: str,
    project_id: str,
    session_id: str,
    locator: str,
    record: dict[str, Any],
    retired: set[str],
) -> bool:
    """An orphan flag may be cleared only when every unknown call is accounted for."""
    unknown = {
        row["call_id"]
        for row in db.execute(
            "SELECT call_id FROM calls WHERE session_id=? AND workspace_id=? AND status='unknown'",
            (session_id, workspace_id),
        )
    }
    curation = {
        row.get("admitted_attempt_id")
        for row in record.get("obligation_curation_attempts", [])
        if isinstance(row, dict)
        and row.get("attempt_status") in ("registered_pending", "registered_unknown")
    }
    if (
        curation & unknown
        and db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' "
            "AND name='admitted_research_auxiliary_intents_v1'"
        ).fetchone()
    ):
        proven_curation = {
            row["attempt_id"]
            for row in db.execute(
                "SELECT attempt_id FROM admitted_research_auxiliary_intents_v1 "
                "WHERE session_id=? AND owner=? AND workspace_id=? AND project_id=? "
                "AND locator=? AND purpose='obligation_curation' AND closed=1",
                (session_id, owner, workspace_id, project_id, locator),
            )
        }
        unknown -= curation & proven_curation
    return bool(unknown - retired)


class FundedResearchJobs:
    """Only the server may construct this authority; no legacy job adoption."""

    def __init__(
        self,
        browser: BrowserAuthority,
        budget: tuple[int, int, Literal["all_provider", "metered"], Decimal | None],
        *,
        funding: Literal["sponsored", "personal", "google_project", "api_key"] = "sponsored",
        cumulative_input_limit: int | None = None,
        auxiliary_lifecycle: ResearchAuxiliaryRoute | None = None,
        auxiliary_upper_bound: tuple[int, Decimal] | None = None,
    ) -> None:
        self.browser = browser
        self.funding = funding
        calls, tokens, scope, dollars = budget
        if (
            funding not in ("sponsored", "personal", "google_project", "api_key")
            or (funding == "personal" and scope != "metered")
            or type(calls) is not int
            or calls < 1
            or type(tokens) is not int
            or tokens < 1
            or scope not in ("all_provider", "metered")
            or not isinstance(dollars, Decimal)
            or not dollars.is_finite()
            or dollars < 0
            or (
                cumulative_input_limit is not None
                and (
                    type(cumulative_input_limit) is not int
                    or not 0 < cumulative_input_limit <= 2**63 - 1
                )
            )
        ):
            raise projects.ProjectError("Funded research budget unavailable.")
        self._cap = (scope, cloud_research._ceiling_units(dollars), calls, tokens)
        self._original_budget = budget
        self._cumulative_input_limit = cumulative_input_limit
        self._auxiliary_lifecycle = auxiliary_lifecycle
        self._auxiliary_upper_bound = auxiliary_upper_bound

    @property
    def all_provider_cost_ceiling(self) -> Decimal | None:
        _, _, scope, dollars = self._original_budget
        return dollars if scope == "all_provider" else None

    def validate_requested_cost(self, record: dict[str, Any]) -> None:
        if not covers_requested_cost(
            self.all_provider_cost_ceiling, record.get("maximum_estimated_cost_usd")
        ):
            raise projects.ProjectError(
                "Registered budget does not cover the requested dollar cap."
            )

    @property
    def cumulative_input_limit(self) -> int | None:
        """Trusted immutable input ceiling, not provider selection or dispatch authority."""
        return self._cumulative_input_limit

    def validate_requested_input(self, record: dict[str, Any]) -> None:
        require_cumulative_input_limit(
            self.cumulative_input_limit, record.get("maximum_input_tokens_per_session")
        )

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
        return read_research_auxiliary_settlement(
            intent,
            claim_id=claim_id,
            wire_sha256=wire_sha256,
            family=family,
            model=model,
            effort=effort,
            budget=self._original_budget,
            browser=self.browser,
        )

    def auxiliary_headroom(self, path: str, record: dict[str, Any], *, required_calls: int) -> bool:
        """Advisory original-job headroom for optional curation and next pairs.

        No reservation, provider selection, credential resolution or I/O to a
        provider. The exclusive domain worker still must perform normal
        admission for every physical claim; global quotas may change.
        """
        if (
            self._auxiliary_lifecycle is None
            or self._auxiliary_upper_bound is None
            or type(required_calls) is not int
            or required_calls < 1
            or project_collaboration._current_write_transaction() is not None
        ):
            return False
        try:
            run_id, project_id, key, locator = self._identity(path, record)
            token_bound, dollar_bound = self._auxiliary_upper_bound
            if type(token_bound) is not int or token_bound <= 0:
                return False
            units = _units(dollar_bound)
            scope, cap_units, call_limit, token_limit = self._cap
            if (
                required_calls > call_limit
                or required_calls * token_bound > token_limit
                or required_calls * units > cap_units
            ):
                return False
            with (
                project_admission_fence(
                    self.browser, project_id, path, ExecutionIdentity("session", run_id), locator
                ),
                role_fence(self.browser) as live,
            ):
                workspace = cloud_workspaces.current()
                if workspace is None or workspace.verified_subject != live.principal.subject:
                    return False
                uri = cloud_research._database().resolve().as_uri() + "?mode=ro"
                with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db:
                    db.row_factory = sqlite3.Row
                    db.execute("BEGIN")
                    job = self._check_job(
                        db,
                        (run_id, project_id, key, locator),
                        self.browser.owner,
                        workspace.workspace_id,
                    )
                    if (
                        job is None
                        or job["status"] != "running"
                        or job["process_epoch"] != cloud_research._PROCESS_EPOCH
                    ):
                        return False
                    cap = db.execute(
                        "SELECT cost_scope,cost_limit_units,call_limit,token_limit "
                        "FROM provider_job_caps_v1 WHERE workspace_id=? AND job_id=?",
                        (workspace.workspace_id, run_id),
                    ).fetchone()
                    if (
                        cap is None
                        or tuple(cap) != self._cap
                        or _read_frozen_input_policy(db, workspace.workspace_id, run_id)[1]
                        != self._cumulative_input_limit
                    ):
                        return False
                    return _has_auxiliary_headroom(
                        db,
                        workspace.workspace_id,
                        run_id,
                        scope=scope,
                        calls=call_limit - required_calls,
                        tokens=token_limit - required_calls * token_bound,
                        units=cap_units - required_calls * units,
                    )
        except (
            projects.ProjectError,
            cloud_research.CloudResearchUnavailable,
            sqlite3.Error,
            OSError,
            ValueError,
            TypeError,
            KeyError,
            OverflowError,
        ):
            return False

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
        try:
            _freeze_input_cap(
                db, workspace_id, run_id, self._cumulative_input_limit, creating=creating
            )
        except cloud_research.CloudResearchUnavailable as exc:
            raise projects.ProjectError(str(exc)) from exc

    def verified_budget(
        self, path: str, record: dict[str, Any]
    ) -> tuple[int, int, Literal["all_provider", "metered"], Decimal | None]:
        """Return the trusted original cap only for the exact durable job.

        Historical evidence reads do not require current provider eligibility.
        No schema creation or ledger mutation, and no permission to send.
        """
        self.validate_requested_cost(record)
        self.validate_requested_input(record)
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
                    if (
                        cap is None
                        or tuple(cap) != self._cap
                        or _read_frozen_input_policy(db, workspace.workspace_id, identity[0])[1]
                        != self._cumulative_input_limit
                    ):
                        raise projects.ProjectError("Existing research budget changed.")
                    return self._original_budget
            except (sqlite3.Error, OSError, cloud_research.CloudResearchUnavailable):
                raise projects.ProjectError("Research budget is not durably registered.") from None

    def validate_resume_budget(self, path: str, record: dict[str, Any]) -> None:
        """Synchronous preflight; rechecked atomically when the worker claims."""
        self.validate_requested_cost(record)
        self.validate_requested_input(record)
        identity = self._identity(path, record)
        with role_fence(self.browser) as live:
            from sigma.provider_inventory import _live_policy

            eligible, _forced = _live_policy(live)
            if self.funding == "sponsored" and (
                not eligible or cloud_sponsor.inference_provider() not in ("api_key", "chatgpt")
            ):
                raise projects.ProjectError("Funded research authorization unavailable.")
            quota = locked_job_quota(live, self.browser.owner, self.funding)
            workspace_id = quota.workspace.workspace_id
            with cloud_research._transaction() as db:
                self._schema(db)
                if self._check_job(db, identity, self.browser.owner, workspace_id) is None:
                    raise projects.ProjectError("Research budget is not durably registered.")
                self._check_budget(db, workspace_id, identity[0])

    def retired_research_attempts(
        self, path: str, record: dict[str, Any]
    ) -> tuple[set[str], bool]:
        """Read closed attempts and whether older orphaned work remains unaccounted."""
        identity = self._identity(path, record)
        with role_fence(self.browser) as live:
            workspace_id = locked_job_quota(
                live, self.browser.owner, self.funding
            ).workspace.workspace_id
            with cloud_research._transaction() as db:
                self._schema(db)
                if self._check_job(db, identity, self.browser.owner, workspace_id) is None:
                    return set(), True
                _admission_schema(db)
                self._check_budget(db, workspace_id, identity[0])
                roles, reviews = _retired_research_attempts(
                    db, workspace_id, self.browser.owner, identity[1], identity[0], record
                )
                blocked = _has_unaccounted_research_calls(
                    db,
                    workspace_id,
                    self.browser.owner,
                    identity[1],
                    identity[0],
                    identity[3],
                    record,
                    roles | reviews,
                )
                return roles, blocked

    def _identity(self, path: str, record: dict[str, Any]) -> tuple[str, str, str, str]:
        return self._identity_for(self.browser, path, record)

    @staticmethod
    def _identity_for(
        browser: BrowserAuthority, path: str, record: dict[str, Any]
    ) -> tuple[str, str, str, str]:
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
        return run_id, project_id, key, execution_locator(browser, path)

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
        self.validate_requested_cost(record)
        self.validate_requested_input(record)
        identity = self._identity(path, record)
        run_id, project_id, key, locator = identity
        if type(project_limit) is not int or project_limit < 1:
            raise projects.ProjectError("Invalid project running limit.")
        with role_fence(self.browser) as live:
            from sigma.provider_inventory import _live_policy

            eligible, _forced = _live_policy(live)
            if self.funding == "sponsored" and (
                not eligible or cloud_sponsor.inference_provider() not in ("api_key", "chatgpt")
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
            # An absent receipt is unknown; retain its full budget liability.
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


def recover_registered_orphan_job(
    browser: BrowserAuthority, path: str, record: dict[str, Any]
) -> bool | None:
    """Retire an old epoch under the caller's manager, idle worker and project locks.

    No new funding authority is created. A previous ledger-only maintenance
    pass may already have interrupted the job; repeat settlement idempotently.
    Return whether unresolved non-curation work prevents continuation, or
    None when no old registered job can be recovered.
    """
    identity = FundedResearchJobs._identity_for(browser, path, record)
    run_id, project_id, _, locator = identity
    transaction = project_collaboration._current_write_transaction()
    workspace = cloud_workspaces.current()
    if (
        transaction is None
        or transaction[0] != path
        or workspace is None
        or workspace.guest
        or workspace.verified_subject != browser.owner
    ):
        raise projects.ProjectError("Registered recovery requires the creator's project fence.")
    reservation = (
        transaction[1]
        .execute(
            "SELECT creator_hash,runner_hash,status,artifact_id FROM shared_run_reservations "
            "WHERE path=? AND kind='session' AND run_id=?",
            (path, run_id),
        )
        .fetchone()
    )
    if (
        reservation is None
        or reservation["creator_hash"] != workspace.subject_hash
        or (reservation["runner_hash"] or reservation["creator_hash"]) != workspace.subject_hash
        or reservation["status"] != "reserved"
        or reservation["artifact_id"] not in (None, run_id)
    ):
        raise projects.ProjectError(
            "Registered recovery requires the original execution reservation."
        )
    with role_fence(browser) as live:
        if live.principal.subject != workspace.verified_subject:
            raise projects.ProjectError("Registered recovery creator changed.")
        with cloud_research._transaction() as db:
            FundedResearchJobs._schema(db)
            job = FundedResearchJobs._check_job(db, identity, browser.owner, workspace.workspace_id)
            if (
                job is None
                or job["process_epoch"] == cloud_research._PROCESS_EPOCH
                or job["status"] not in ("queued", "running", "stopping", "interrupted")
            ):
                return None
            _admission_schema(db)
            if (
                db.execute(
                    "SELECT 1 FROM provider_job_caps_v1 WHERE workspace_id=? AND job_id=?",
                    (workspace.workspace_id, run_id),
                ).fetchone()
                is None
            ):
                raise projects.ProjectError("Registered recovery has no original funded cap.")
            # The old epoch is not adopted. An absent receipt retains its
            # full liability, even if a crash occurs before checkpoint publication.
            stamp = cloud_research._now()
            db.execute(
                "UPDATE calls SET status='unknown',updated_at=? "
                "WHERE session_id=? AND workspace_id=? AND status='reserved'",
                (stamp, run_id, workspace.workspace_id),
            )
            cloud_research._reconcile_claimed_unknown(db)
            from sigma.provider_research_auxiliary import close_research_auxiliary_for_job

            close_research_auxiliary_for_job(
                db,
                run_id,
                browser.owner,
                workspace.workspace_id,
                project_id,
                locator,
                expected_epoch=job["process_epoch"],
            )
            # Retire the old role attempts, not their financial liabilities.
            # A new worker uses fresh claims under the original session cap.
            roles, reviews = _retired_research_attempts(
                db,
                workspace.workspace_id,
                browser.owner,
                project_id,
                run_id,
                record,
                orphaned=True,
            )
            blocked = _has_unaccounted_research_calls(
                db,
                workspace.workspace_id,
                browser.owner,
                project_id,
                run_id,
                locator,
                record,
                roles | reviews,
            )
            if job["status"] != "interrupted":
                db.execute(
                    "UPDATE jobs SET status='interrupted',updated_at=? "
                    "WHERE session_id=? AND workspace_id=? AND process_epoch=?",
                    (stamp, run_id, workspace.workspace_id, job["process_epoch"]),
                )
            return blocked


def _has_auxiliary_headroom(
    db: sqlite3.Connection,
    workspace_id: str,
    run_id: str,
    *,
    scope: str,
    calls: int,
    tokens: int,
    units: int,
) -> bool:
    """Count physical calls, retaining all unresolved liability; reject drift."""
    native_table = (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='native_session_attempts_v1'"
        ).fetchone()
        is not None
    )
    native_join = (
        "LEFT JOIN native_session_attempts_v1 n ON n.attempt_id=c.call_id "
        "AND n.workspace_id=c.workspace_id AND n.job_id=c.session_id "
        if native_table
        else ""
    )
    native_columns = (
        "n.attempt_id AS native,n.state AS native_state "
        if native_table
        else "NULL AS native,NULL AS native_state "
    )
    rows = db.execute(
        "SELECT c.status,c.token_reservation,c.amount_usd,c.maximum_liability_usd,"
        "p.attempt_id AS registered,p.funding,p.state,p.token_hold,p.input_bound,p.output_bound,"
        "p.held_units,p.charged_units,p.conflict,"
        + native_columns
        + "FROM calls c LEFT JOIN provider_attempts_v1 p ON p.attempt_id=c.call_id "
        "AND p.workspace_id=c.workspace_id AND p.job_id=c.session_id "
        + native_join
        + "WHERE c.session_id=? AND c.workspace_id=?",
        (run_id, workspace_id),
    ).fetchall()
    registered_count = db.execute(
        "SELECT COUNT(*) FROM provider_attempts_v1 WHERE workspace_id=? AND job_id=?",
        (workspace_id, run_id),
    ).fetchone()[0]
    native_count = (
        db.execute(
            "SELECT COUNT(*) FROM native_session_attempts_v1 WHERE workspace_id=? AND job_id=?",
            (workspace_id, run_id),
        ).fetchone()[0]
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='native_session_attempts_v1'"
        ).fetchone()
        else 0
    )
    if len(rows) != registered_count + native_count or len(rows) > calls:
        return False
    used_tokens = used_units = 0
    for row in rows:
        if row["registered"] is not None and row["native"] is not None:
            return False
        if row["registered"] is not None:
            state, hold, held, charge = (
                row["state"],
                row["token_hold"],
                row["held_units"],
                row["charged_units"],
            )
            if (
                row["conflict"] != 0
                or state not in ("intent", "unknown", "settled")
                or row["status"]
                != {"intent": "reserved", "unknown": "unknown", "settled": "usage_estimated"}[state]
                or type(hold) is not int
                or hold < 0
                or row["token_reservation"] != hold
                or type(row["input_bound"]) is not int
                or type(row["output_bound"]) is not int
                or min(row["input_bound"], row["output_bound"]) <= 0
                or (
                    hold != row["input_bound"] + row["output_bound"]
                    if state != "settled"
                    else hold > row["input_bound"] + row["output_bound"]
                )
            ):
                return False
            if row["funding"] == "personal":
                if scope != "metered" or held is not None or charge is not None:
                    return False
            elif (
                row["funding"] not in ("sponsored", "google_project", "api_key")
                or type(held) is not int
                or held < 0
                or (state != "settled" and charge is not None)
                or (state == "settled" and (type(charge) is not int or not 0 <= charge <= held))
            ):
                return False
            else:
                used_units += held if charge is None else charge
            used_tokens += hold
        elif row["native"] is not None:
            if (
                scope != "metered"
                or row["native_state"] not in ("intent", "unknown", "settled")
                or row["status"]
                != {"intent": "reserved", "unknown": "unknown", "settled": "usage_estimated"}[
                    row["native_state"]
                ]
                or type(row["token_reservation"]) is not int
                or row["token_reservation"] <= 0
            ):
                return False
            # Native Personal has no asserted USD tariff; Sponsored native
            # reservations retain their original maximum liability on calls.
            used_tokens += row["token_reservation"]
            if row["native_state"] != "settled":
                used_units += cloud_research._usd_units(row["maximum_liability_usd"])
            else:
                used_units += cloud_research._usd_units(row["amount_usd"])
        else:
            return False
    return used_tokens <= tokens and used_units <= units
