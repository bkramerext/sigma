"""Server-only admitted role execution through the real portfolio scheduler.

No HTTP route registers this entrypoint. A trusted caller must supply a fresh
per-attempt resolver and an originally admitted session. Neither persisted
history nor a browser parameter can manufacture an execution authority.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import sqlite3
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal, Protocol
from uuid import uuid4

from sigma import chat, session_supervisor
from sigma import research_admitted_evidence as admitted_evidence
from sigma import research_role_ingress as ingress
from sigma import research_sessions as rs
from sigma.inference_adapter import (
    AttemptAuthority,
    AttemptReceipt,
    CredentialLease,
    IncompleteInference,
    InferenceBinding,
    InferenceObservation,
    WireAdmission,
)
from sigma.projects import ProjectError, inspect_project, project_write_lock
from sigma.provider_accounting import covers_requested_cost
from sigma.provider_pmt import pmt_for_binding
from sigma.research_attempt_diagnostics import RoleAttemptDiagnostics
from sigma.research_debug_trace import emit as _trace
from sigma.research_iteration import CONTRACT_VERSION, LEGACY_VERSION, Scope
from sigma.research_iteration_checkpoints import dispatch_checkpoint

if TYPE_CHECKING:
    from sigma.provider_lifecycle import BrowserAuthority


TERMINAL = {"paused", "stopped", "ended", "completed", "failed"}
_LOG = logging.getLogger("sigma.lifecycle.research")


@dataclass(frozen=True)
class RoleIdentity:
    path: str
    project_id: str
    session_id: str
    strategy_id: str
    role: str
    cycle: int
    attempt_id: str


RouteResolver = Callable[[RoleIdentity], Awaitable[ingress.ResearchRoleRoute]]


@dataclass(frozen=True)
class AdmittedSelection:
    """Trusted selection metadata; never dispatch authority."""

    connection_id: str
    model: str
    effort: str
    all_provider_cost_ceiling: Decimal | None = None
    cumulative_input_limit: int | None = None

    def require_input_coverage(self, requested: object) -> None:
        from sigma.provider_job_lifecycle import require_cumulative_input_limit

        require_cumulative_input_limit(self.cumulative_input_limit, requested)

    def require_cost_coverage(self, requested: object) -> None:
        if not covers_requested_cost(self.all_provider_cost_ceiling, requested):
            raise ProjectError("Registered budget does not cover the requested dollar cap.")

    def __post_init__(self) -> None:
        if not all((self.connection_id, self.model, self.effort)):
            raise ValueError("Incomplete admitted research selection.")


class FundedLifecycle(Protocol):
    """Trusted ledger operations; implemented by server-side registration.

    Called with the current OS worker lock and project transaction held.
    No network I/O or await. A capacity deferral is not a provider attempt.
    """

    def verified_budget(
        self, path: str, record: dict[str, Any]
    ) -> tuple[int, int, Literal["all_provider", "metered"], Decimal | None]: ...

    def validate_resume_budget(self, path: str, record: dict[str, Any]) -> None: ...

    def prepare_and_claim(self, path: str, record: dict[str, Any], project_limit: int) -> bool: ...

    def finish(self, path: str, record: dict[str, Any]) -> None: ...


@dataclass(frozen=True)
class _Execution:
    path: str
    session_id: str
    resolver: RouteResolver
    lifecycle: FundedLifecycle | None = None
    compiler_checkpoint: str | None = None


_execution: ContextVar[_Execution | None] = ContextVar("admitted_research_execution", default=None)


def require_admitted_session(
    record: dict[str, Any], path: str, *, before_role: bool = False
) -> _Execution:
    execution = _execution.get()
    if (
        execution is None
        or execution.path != path
        or execution.session_id != record.get("id")
        or record.get("inference_admission_version") != ingress.VERSION
    ):
        raise ProjectError("Fresh admitted research execution authority is required.")
    validate_admitted_configuration(record, path)
    if record.get("maximum_estimated_cost_usd") is not None:
        from sigma.provider_job_lifecycle import FundedResearchJobs

        if not isinstance(execution.lifecycle, FundedResearchJobs):
            raise ProjectError("A dollar-capped session requires a registered funded lifecycle.")
        execution.lifecycle.validate_requested_cost(record)
    if (
        record.get("iteration_policy_version") == rs.ADAPTIVE_POLICY_VERSION
        and execution.lifecycle is None
    ):
        raise ProjectError("Adaptive research requires a trusted funded lifecycle.")
    if (record.get("obligation_attention") or {}).get("model_curation_enabled") is True:
        from sigma.research_admitted_curation import RegisteredCurationJobs

        if not isinstance(execution.lifecycle, RegisteredCurationJobs):
            raise ProjectError("Registered curation budget authority is unavailable.")
    if before_role:
        _require_compiler_checkpoint(record, execution)
    return execution


def _require_compiler_checkpoint(record: dict[str, Any], execution: _Execution) -> None:
    # Pure saved-state comparison: also called inside the physical claim fence.
    stage = record.get("reference_compilation") or {}
    if (stage.get("status") in {"pending", "completed"} or execution.compiler_checkpoint) and (
        stage.get("status") != "completed"
        or execution.compiler_checkpoint != _compiler_checkpoint_digest(stage)
    ):
        raise ProjectError("Registered reference compilation proof is required.")


def _compiler_checkpoint_digest(stage: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(stage, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


async def prepare_funded_compilation(path: str, session_id: str) -> bool:
    """Called by the OS-lock-owning worker after its registered job claim."""
    from sigma.research_admitted_compiler import (
        RegisteredAuxiliaryJobs,
        ensure_registered_compilation,
    )

    async with rs._session_state_lock(session_id):
        record = rs._read(path, session_id)
        execution = require_admitted_session(record, path)
        if record["status"] in TERMINAL:
            return False
        stage = record.get("reference_compilation") or {}
        if stage.get("status") in {None, "disabled", "not_needed"}:
            return True
        jobs = execution.lifecycle
        if not isinstance(jobs, RegisteredAuxiliaryJobs):
            raise ProjectError("Registered reference compilation authority is unavailable.")
    checkpoint = await ensure_registered_compilation(path, session_id, jobs=jobs)
    if checkpoint is None:
        return False
    async with rs._session_state_lock(session_id):
        latest = rs._read(path, session_id)
        require_admitted_session(latest, path)
        if latest["status"] in TERMINAL:
            return False
        stage = latest.get("reference_compilation") or {}
        if stage.get("status") != "completed" or _compiler_checkpoint_digest(stage) != checkpoint:
            raise ProjectError("Registered reference compilation did not settle.")
        _execution.set(replace(execution, compiler_checkpoint=checkpoint))
    return True


def adaptive_settlement_reader(
    path: str, record: dict[str, Any]
) -> Callable[[Mapping[str, Any]], dict[str, Any] | None]:
    """Bind policy reads to the current worker's immutable registered job cap."""
    execution = _execution.get()
    if (
        execution is None
        or execution.path != path
        or execution.session_id != record.get("id")
        or record.get("inference_admission_version") != ingress.VERSION
        or execution.lifecycle is None
    ):
        raise ProjectError("Adaptive history requires trusted funded research authority.")
    budget = execution.lifecycle.verified_budget(path, record)
    project_id = record["project_id"]
    session_id = record["id"]

    def read(step: Mapping[str, Any]) -> dict[str, Any] | None:
        identifier = step.get("id")
        matches = [item for item in record.get("steps", []) if item.get("id") == identifier]
        if (
            len(matches) != 1
            or matches[0] != step
            or step.get("inference_admission_version") != ingress.VERSION
            or "provider_input_audit" in step
            or not _valid_iteration_dispatch(record, matches[0], step.get("iteration_dispatch"))
        ):
            return None
        return admitted_evidence.settled_evidence(
            step, path=path, project_id=project_id, session_id=session_id, budget=budget
        )

    return read


def _unreconciled_supervisor(record: dict[str, Any]) -> bool:
    return any(review.get("status") == "running" for review in record.get("supervisor_reviews", []))


def _retired_role_ids(
    record: dict[str, Any], path: str, lifecycle: FundedLifecycle | None
) -> tuple[set[str], bool]:
    from sigma.provider_job_lifecycle import FundedResearchJobs

    if not isinstance(lifecycle, FundedResearchJobs):
        return set(), True
    if not record.get("admitted_orphan_recovery_blocked") and not any(
        step.get("status") != "completed" for step in record["steps"]
    ):
        return set(), False
    return lifecycle.retired_research_attempts(path, record)


def _unresolved_roles(record: dict[str, Any], retired: set[str]) -> bool:
    return any(
        step.get("status") != "completed" and step.get("id") not in retired
        for step in record["steps"]
    )


def _restore_retired_role_frontier(record: dict[str, Any], retired: set[str]) -> None:
    """Return only the unaccepted role slot to the frontier; keep attempt history.

    The Investigator advances the lane's cycle when it starts, so an abandoned
    Investigator must restore that counter. An abandoned Skeptic retains the
    accepted Investigator and its pending evidence unchanged.
    """
    for step in record["steps"]:
        if step.get("id") not in retired:
            continue
        strategy_id, role, cycle = step["strategy_id"], step["role"], step["cycle"]
        if rs._accepted_role_slot(record, strategy_id, role, cycle):
            continue
        branch = _branch(record, strategy_id)
        if role == "investigator":
            if (
                branch["cycle"] not in (cycle - 1, cycle)
                or branch.get("pending_investigation") is not None
                or branch.get("pending_skeptic") is not None
            ):
                raise ProjectError("Saved research cannot safely resume the unfinished step.")
            branch["cycle"] = cycle - 1
        elif (
            branch["cycle"] != cycle
            or branch.get("pending_investigation") is None
            or branch.get("pending_skeptic") is not None
        ):
            raise ProjectError("Saved research cannot safely resume the unfinished step.")


def validate_admitted_configuration(record: dict[str, Any], path: str) -> None:
    # Unsupported auxiliary/provider paths must not silently spend using a
    # historical connection. Preserve frozen policies; fail before any I/O.
    if record.get("admitted_orphan_recovery_blocked"):
        raise ProjectError(
            "Research is paused because an earlier provider request has an unknown "
            "outcome. Saved findings are intact."
        )
    settings = record.get("session_settings") or {}
    compiler = record.get("reference_compilation") or {}
    attention = record.get("obligation_attention") or {}
    context_version = record.get("research_context_version")
    contract = record.get("iteration_contract_version")
    if (
        not record.get("strategy_runs")
        or context_version not in {None, 1, 2, 3}
        or (context_version != 3 and contract is not None)
        or (context_version == 3 and contract not in {CONTRACT_VERSION, LEGACY_VERSION})
        or record.get("iteration_policy_version", LEGACY_VERSION)
        not in {LEGACY_VERSION, rs.ADAPTIVE_POLICY_VERSION}
        or record.get("adaptive_schedule_version") not in {None, rs.ADAPTIVE_SCHEDULE_VERSION}
        or record.get("verification_dependency_version") is not None
        or record.get("hard_budget_ledger") is not None
        or record.get("cloud_sponsored") is True
        or record.get("maximum_input_tokens_per_session") is not None
        or record.get("pending_source_material")
        or settings.get("unlimited_turns")
        or attention.get("model_curation_enabled") not in {None, False, True}
        or compiler.get("status") not in {None, "disabled", "not_needed", "pending", "completed"}
        or rs.rq_bounded_admission.KEY in record
    ):
        raise ProjectError("This research configuration requires its existing execution path.")
    if attention.get("model_curation_enabled") is True:
        from sigma.research_admitted_curation import validate_registered_curation

        validate_registered_curation(record)
    ingress.frozen_optimization_config(record)
    adaptive = record.get("iteration_policy_version") == rs.ADAPTIVE_POLICY_VERSION
    if adaptive:
        from sigma.research_adaptive_iteration import AdaptivePolicy

        config = record.get("iteration_policy_config")
        if (
            context_version != 3
            or contract != CONTRACT_VERSION
            or not isinstance(config, dict)
            or set(config) != {"candidate_limit", "repeat_limit", "repeat_matching"}
        ):
            raise ProjectError("Invalid registered adaptive research policy.")
        try:
            AdaptivePolicy(**config)
        except (TypeError, ValueError) as exc:
            raise ProjectError("Invalid registered adaptive research policy.") from exc
    elif record.get("adaptive_schedule_version") is not None:
        raise ProjectError("Adaptive scheduling requires the registered adaptive policy.")
    if compiler.get("status") == "pending":
        from sigma.research_reference_compiler import VERSION as COMPILER_VERSION

        if (
            compiler.get("version") != COMPILER_VERSION
            or compiler.get("attempts")
            or compiler.get("admitted_attempt_id")
            or compiler.get("admitted_task_id")
            or record.get("steps")
            or record.get("supervisor_reviews")
        ):
            raise ProjectError("Reference compilation requires a fresh pending checkpoint.")
    if context_version == 3:
        if record.get("scheduler_version") != 2 or (
            record.get("uploaded_project_evidence")
            and rs.research_source_versions.FIELD not in record
        ):
            raise ProjectError("Paired research requires settled source and scheduler checkpoints.")
        reason = rs._strict_compilation_block_reason(record)
        if reason and compiler.get("status") != "pending":
            raise ProjectError(reason)
        frozen = record.get("research_method_sources")
        if (
            not isinstance(frozen, dict)
            or compiler.get("source_sha256") != frozen.get("sha256")
            or rs.methodology_digest(frozen) != frozen.get("sha256")
            or rs.retrieval_readiness_errors(frozen)
        ):
            raise ProjectError("Paired research reference checkpoint failed integrity checks.")
        if contract == CONTRACT_VERSION:
            for step in record.get("steps", []):
                if step.get("role") in {"investigator", "skeptic"}:
                    saved = step.get("iteration_dispatch")
                    if not _valid_iteration_dispatch(record, step, saved):
                        raise ProjectError("Paired research dispatch checkpoint changed.")
    for step in record.get("steps", []):
        if step.get("role") in {"investigator", "skeptic"} and (
            step.get("inference_admission_version") != ingress.VERSION
            or "provider_input_audit" in step
        ):
            raise ProjectError("Admitted research role marker or evidence changed.")
    rs._verify_active_source_material(path, record)
    if compiler.get("status") == "completed" and not record.get("research_method_sources"):
        raise ProjectError("Research reference checkpoint is unavailable.")


def _valid_iteration_dispatch(record: dict[str, Any], step: dict[str, Any], saved: Any) -> bool:
    """Validate durable role/action identity without reconstructing historical context."""
    if not isinstance(saved, dict):
        return False
    try:
        if step["iteration_question_sha256"] != _iteration_question_digest(saved["question"]):
            return False
        return saved == dispatch_checkpoint(
            Scope(record["id"], step["strategy_id"], step["cycle"]),
            step["role"],
            saved["question"],
            step["context_artifact_ids"],
            policy_version=record.get("iteration_policy_version", LEGACY_VERSION),
        )
    except (KeyError, TypeError, ValueError):
        return False


def _iteration_question_digest(question: str) -> str:
    if not isinstance(question, str) or not question.strip():
        raise ValueError("Invalid paired dispatch question")
    return hashlib.sha256(question.encode("utf-8")).hexdigest()


async def run_admitted_portfolio(
    path: str,
    session_id: str,
    resolver: RouteResolver,
    *,
    lifecycle: FundedLifecycle | None = None,
) -> None:
    """Explicit worker entrypoint; existing OS worker lock remains authoritative."""
    if rs.cloud_research.billing_enabled() and lifecycle is None:
        raise ProjectError("Funded research requires a trusted job lifecycle.")
    token = _execution.set(_Execution(path, session_id, resolver, lifecycle))
    task = asyncio.current_task()
    if task is None:
        _execution.reset(token)
        raise ProjectError("Research execution requires a worker task.")
    try:
        async with rs._session_state_lock(session_id):
            record = rs._read(path, session_id)
            require_admitted_session(record, path)
            existing = rs._tasks.get(session_id)
            if existing is not None and existing is not task and not existing.done():
                raise ProjectError("Research worker already owns this session.")
            if existing is task and record["status"] in TERMINAL:
                # Stop may win between public task registration and execution.
                return
            if (
                record["status"] not in {"queued", "running"}
                or _unreconciled_supervisor(record)
                or _unresolved_roles(record, _retired_role_ids(record, path, lifecycle)[0])
            ):
                raise ProjectError(
                    "Research is paused because an earlier provider request has an unknown "
                    "outcome. Saved findings are intact."
                )
            rs._tasks[session_id] = task
        _trace(path, session_id, "worker_entered", status="running")
        try:
            await rs._worker(session_id, path)
        except BaseException as exc:
            _trace(path, session_id, "worker_failed", error=exc, status="failed")
            raise
        else:
            _trace(path, session_id, "worker_returned")
    finally:
        if rs._tasks.get(session_id) is task:
            rs._tasks.pop(session_id, None)
            rs._control.pop(session_id, None)
        _execution.reset(token)


async def _launch_owned_worker(
    path: str, session_id: str, resolver: RouteResolver, lifecycle: FundedLifecycle
) -> dict[str, Any]:
    """Register the worker before yielding; a viewer never owns execution."""
    from sigma import project_collaboration

    async with rs._session_state_lock(session_id):
        record = rs._read(path, session_id)
        project_collaboration.require_execution_operator(
            path, "session", session_id, "Research session"
        )
        if record.get("inference_admission_version") != ingress.VERSION:
            raise ProjectError("Admitted research checkpoint is required.")
        existing = rs._tasks.get(session_id)
        if existing is not None and not existing.done():
            return rs._public(record)
        if record["status"] in TERMINAL:
            return rs._public(record)
        if (
            record["status"] != "queued"
            or _unreconciled_supervisor(record)
            or _unresolved_roles(record, _retired_role_ids(record, path, lifecycle)[0])
        ):
            raise ProjectError(
                "Research is paused because an earlier provider request has an unknown "
                "outcome. Saved findings are intact."
            )
        from sigma.provider_job_lifecycle import (
            FundedResearchJobs,
            require_cumulative_input_limit,
        )

        require_cumulative_input_limit(
            lifecycle.cumulative_input_limit if isinstance(lifecycle, FundedResearchJobs) else None,
            record.get("maximum_input_tokens_per_session"),
        )
        validate_admitted_configuration(record, path)
        # Shared research uses its existing renewable, project-scoped lease.
        # Capture the token in the actual worker context, never in a viewer.
        lease = project_collaboration.acquire_lease(path, "Research session")
        try:
            with project_collaboration.bind_lease(path, lease):
                task = asyncio.create_task(
                    run_admitted_portfolio(path, session_id, resolver, lifecycle=lifecycle)
                )
        except BaseException:
            project_collaboration.release_lease(path, lease)
            raise
        rs._tasks[session_id] = task
        rs._control[session_id] = asyncio.Event()
        project_collaboration.watch_lease(path, lease, task)

        def finished(done: asyncio.Task[None]) -> None:
            # Also handles cancellation before the coroutine's first instruction.
            # Release the exact token before another local Resume can acquire
            # a fresh lease. The renewal monitor may also release it; token-
            # scoped deletion is idempotent and cannot remove a new lease.
            try:
                project_collaboration.release_lease(path, lease)
            finally:
                if rs._tasks.get(session_id) is done:
                    rs._tasks.pop(session_id, None)
                    rs._control.pop(session_id, None)
            if not done.cancelled() and done.exception() is not None:
                rs.logging.getLogger("sigma.lifecycle").warning(
                    "session.admitted_worker_failed session_id=%s error_type=%s",
                    session_id,
                    type(done.exception()).__name__,
                )

        task.add_done_callback(finished)
        return rs._public(record)


def replay_admitted_terminal_start(
    path: str,
    strategy_id: str,
    idempotency_key: str,
    expected_project_id: str,
    *,
    browser: BrowserAuthority,
    strategy_ids: list[str] | None = None,
    browser_presence_required: bool = False,
    session_settings: dict[str, Any] | None = None,
    continuation_source_session_id: str | None = None,
) -> dict[str, Any] | None:
    """Read a terminal Start receipt before current selection/funding preflight.

    The caller runs this synchronous read in a thread. Never launch a worker,
    recover a job, register a project, or substitute a current payer here.
    """
    from sigma import project_collaboration
    from sigma.projects import project_read_lock
    from sigma.provider_lifecycle import role_fence
    from sigma.provider_workspace_operations import verified_workspace

    workspace = verified_workspace(browser)
    with project_read_lock(path) as canonical:
        view = inspect_project(canonical)
        if view.project.id != expected_project_id:
            raise ProjectError("Project identity changed during research replay.")
        records = [
            row for row in rs._all(view.path) if row.get("idempotency_key") == idempotency_key
        ]
        if not records:
            return None
        if len(records) != 1:
            raise ProjectError("Research admission identity is ambiguous.")
        record = records[0]
        if record.get("status") not in TERMINAL:
            return None
        if (
            record.get("project_id") != expected_project_id
            or record.get("continuation_source_session_id") != continuation_source_session_id
            or record.get("strategy_id") != strategy_id
            or record.get("strategy_ids", [record.get("strategy_id")])
            != list(dict.fromkeys(strategy_ids or [strategy_id]))
            or record.get("browser_presence_required", False) != browser_presence_required
            or not rs._same_admission_settings(
                record, rs._requested_session_configuration(session_settings)
            )
            or record.get("inference_admission_version") != ingress.VERSION
        ):
            raise ProjectError("Idempotency key is already bound to a different research request.")
        # Membership can change independently of the file mutex. Hold the
        # collaboration transaction across the live role check, without
        # modifying project revision or the original reservation.
        with project_collaboration._db() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                shared = db.execute(
                    "SELECT 1 FROM shared_projects WHERE path=?", (view.path,)
                ).fetchone()
                if shared is not None:
                    row, _actor = project_collaboration._membership(db, view.path)
                    reservation = db.execute(
                        "SELECT creator_hash FROM shared_run_reservations "
                        "WHERE path=? AND kind='session' AND run_id=?",
                        (view.path, record["id"]),
                    ).fetchone()
                    if (
                        row["project_id"] != expected_project_id
                        or reservation is None
                        or reservation["creator_hash"] != workspace.subject_hash
                    ):
                        raise ProjectError("Only the original execution creator can replay Start.")
                else:
                    # The existing path authorization is mandatory even for
                    # an unregistered private project.
                    inspect_project(view.path)
                with role_fence(browser):
                    pass
            finally:
                db.rollback()
    return rs._public(record)


async def start_admitted_session(
    path: str,
    strategy_id: str,
    idempotency_key: str,
    expected_project_id: str,
    expected_binding: str,
    *,
    selection: AdmittedSelection,
    resolver: RouteResolver,
    lifecycle: FundedLifecycle,
    expected_limits: dict[str, Any] | None = None,
    strategy_ids: list[str] | None = None,
    continue_using_saved_type_settings: bool = False,
    browser_presence_required: bool = False,
    session_settings: dict[str, Any] | None = None,
    continuation_source_session_id: str | None = None,
) -> dict[str, Any]:
    """Trusted server admission plus exactly one owned asynchronous worker.

    Selection, resolver and funded lifecycle are supplied by registration, never
    by a browser DTO. The durable queued record is returned without waiting for
    research completion; retrying the same idempotency key cannot duplicate it.
    """
    if lifecycle is None:
        raise ProjectError("Admitted research requires a trusted job lifecycle.")
    if selection.connection_id != expected_binding:
        raise ProjectError("AI account or billing mode changed before admission.")
    from sigma.provider_job_lifecycle import FundedResearchJobs

    if continuation_source_session_id is not None and not isinstance(lifecycle, FundedResearchJobs):
        raise ProjectError("Continuation requires a verified funded research lifecycle.")

    # Never accept a ceiling supplied as selection metadata. Bind the actual
    # registered lifecycle's cap, then check against the frozen user limits
    # within start_session before a new checkpoint can be published.
    selection = replace(
        selection,
        all_provider_cost_ceiling=(
            lifecycle.all_provider_cost_ceiling
            if isinstance(lifecycle, FundedResearchJobs)
            else None
        ),
        cumulative_input_limit=(
            lifecycle.cumulative_input_limit if isinstance(lifecycle, FundedResearchJobs) else None
        ),
    )
    _trace(path, None, "start_requested")
    try:
        started = await rs.start_session(
            path,
            strategy_id,
            idempotency_key,
            expected_project_id,
            expected_binding,
            expected_limits,
            strategy_ids,
            continue_using_saved_type_settings,
            browser_presence_required,
            session_settings,
            _admitted_selection=selection,
            _continuation_source_id=continuation_source_session_id,
            _continuation_browser=(
                lifecycle.browser if isinstance(lifecycle, FundedResearchJobs) else None
            ),
        )
    except Exception as exc:
        _trace(path, None, "start_rejected", status="rejected", error=exc)
        raise
    canonical = inspect_project(path).path
    _trace(canonical, started["id"], "start_persisted", status="queued")
    try:
        result = await _launch_owned_worker(canonical, started["id"], resolver, lifecycle)
    except Exception as exc:
        _trace(canonical, started["id"], "launch_failed", status="failed", error=exc)
        raise
    _trace(canonical, started["id"], "worker_queued", status="queued")
    return result


async def control_admitted_session(
    path: str,
    session_id: str,
    action: str,
    *,
    resolver: RouteResolver | None = None,
    lifecycle: FundedLifecycle | None = None,
    additional_calls: int = 0,
    browser_presence_required: bool = False,
    acknowledge_only: bool = False,
) -> dict[str, Any]:
    """Control the actual owned worker; never resume with archived authority."""
    from sigma import project_collaboration

    path = inspect_project(path).path
    project_collaboration.require_execution_operator(
        path, "session", session_id, "Research session"
    )
    _trace(path, session_id, "control_requested", status=action)
    if rs._read(path, session_id).get("inference_admission_version") != ingress.VERSION:
        raise ProjectError("Admitted research checkpoint is required.")
    if type(additional_calls) is not int or additional_calls:
        raise ProjectError("Admitted research cannot extend an unreconciled call budget.")
    if type(browser_presence_required) is not bool or type(acknowledge_only) is not bool:
        raise ProjectError("Research control flags must be boolean.")
    if action in {"stop", "pause"}:
        # A separately authenticated control request may borrow only its own
        # active execution lease; creator authorization was checked above.
        with project_collaboration.bind_session_control_lease(path, "Research session"):
            result = await rs.control_session(
                path, session_id, action, acknowledge_only=acknowledge_only
            )
        _trace(path, session_id, "control_completed", status=action)
        return result
    if action != "resume" or resolver is None or lifecycle is None:
        raise ProjectError("Resume requires fresh admitted research execution authority.")
    # A closed compiler can only receive a read-only diagnostic. Keep the
    # ordinary execution configuration gate and mandatory guidance unchanged.
    from sigma.research_admitted_compiler import (
        RegisteredAuxiliaryJobs,
        closed_compiler_resume_blocker,
    )

    if isinstance(lifecycle, RegisteredAuxiliaryJobs):
        blocker = await closed_compiler_resume_blocker(path, session_id, jobs=lifecycle)
        if blocker is not None:
            _trace(path, session_id, "resume_blocked", status="paused")
            raise ProjectError(blocker)
    try:
        await prepare_admitted_resume(
            path,
            session_id,
            browser_presence_required=browser_presence_required,
            lifecycle=lifecycle,
        )
        result = await _launch_owned_worker(path, session_id, resolver, lifecycle)
    except Exception as exc:
        _trace(path, session_id, "resume_rejected", status="rejected", error=exc)
        raise
    _trace(path, session_id, "resume_queued", status="queued")
    return result


async def claim_funded_execution(path: str, session_id: str) -> bool:
    """Only the actual OS-lock-owning worker may enter the funded queue."""
    from sigma import project_collaboration

    while True:
        async with rs._session_state_lock(session_id), rs._manager_lock:
            with rs._project_manager_lock(path), project_write_lock(path, advance_revision=False):
                record = rs._read(path, session_id)
                execution = require_admitted_session(record, path)
                if record["status"] in TERMINAL:
                    return False
                if execution.lifecycle is None:
                    return True
                if record["status"] != "queued":
                    raise ProjectError("Funded research requires a clean queued checkpoint.")
                if rs._pause_for_stop_advisory(record, path):
                    rs._save(path, record)
                    project_collaboration.advance_checkpoint_revision(path)
                    return False
                if rs._call_timeout_seconds(record) <= 0:
                    record.update(
                        status="paused",
                        stopped_at=rs._now(),
                        current_action="Paused · waiting deadline",
                        message="Session deadline expired before funded dispatch.",
                    )
                    for branch in record["strategy_runs"]:
                        if branch["status"] == "queued":
                            branch.update(status="paused", current_action="Paused")
                    rs._save(path, record)
                    project_collaboration.advance_checkpoint_revision(path)
                    return False
                limit = rs.get_limits(path)["max_concurrent_sessions"]
                if execution.lifecycle.prepare_and_claim(path, record, limit):
                    record.update(
                        status="running",
                        current_action="Preparing research",
                        message="Research is starting.",
                        updated_at=rs._now(),
                    )
                    rs._save(path, record)
                    project_collaboration.advance_checkpoint_revision(path)
                    return True
        await asyncio.sleep(0.5)


def finish_funded_execution(path: str, session_id: str) -> None:
    """Settle the owned job before releasing the OS worker lock.

    A failed ledger transition retains its durable reservation. This does
    not manufacture a terminal receipt or permit replay of an uncertain call.
    """
    execution = _execution.get()
    if (
        execution is None
        or execution.path != path
        or execution.session_id != session_id
        or execution.lifecycle is None
    ):
        return
    # No await: a cancelled worker must still release its OS lock. The
    # project lock serializes the read with Stop/Pause in other processes.
    with project_write_lock(path, advance_revision=False):
        record = rs._read(path, session_id)
        execution.lifecycle.finish(path, record)


def _recover_registered_checkpoint_locked(
    path: str, record: dict[str, Any], browser: BrowserAuthority
) -> None:
    """Caller holds manager, exclusive idle worker and project writer fences."""
    from sigma import project_collaboration
    from sigma.provider_job_lifecycle import recover_registered_orphan_job
    from sigma.research_admitted_curation import recover_registered_curation

    if record.get("inference_admission_version") != ingress.VERSION or record.get("status") not in (
        "queued",
        "running",
        "paused",
        "stopped",
    ):
        return
    task = rs._tasks.get(record["id"])
    if task is not None and not task.done():
        return
    result = recover_registered_orphan_job(browser, path, record)
    if result is None:
        return
    blocked = result
    changed = False
    stamp = rs._now()
    for step in record.get("steps", []):
        if step.get("status") == "running":
            step.update(
                status="interrupted",
                attempt_status="unknown",
                token_usage_status="unavailable",
                failure_kind="interrupted",
                interruption_reason="backend_restart",
                finished_at=stamp,
            )
            rs._record_guidance_interruption(record, step, "interrupted")
            changed = True
    for review in record.get("supervisor_reviews", []):
        if review.get("status") == "running":
            review.update(
                status="interrupted",
                attempt_status="unknown",
                token_usage_status="unavailable",
                finished_at=stamp,
            )
            changed = True
    compiler = record.get("reference_compilation") or {}
    if compiler.get("status") == "running":
        compiler.update(status="interrupted", usage_status="unknown")
        blocked = changed = True
    if recover_registered_curation(record):
        changed = True
    if blocked and not record.get("admitted_orphan_recovery_blocked"):
        record["admitted_orphan_recovery_blocked"] = True
        changed = True
    if record["status"] in ("queued", "running"):
        # Death time is unknown. Do not credit the unobserved interval back to
        # the active-time budget. Explicit Resume retains the original cap.
        rs.session_observability.invalidate_open_clock(record)
        record.update(
            status="paused",
            stopped_at=stamp,
            current_step=None,
            current_steps=[],
            current_action="Paused after backend restart",
            updated_at=stamp,
        )
        for lane in record["strategy_runs"]:
            if lane["status"] in ("queued", "running"):
                lane.update(status="paused", current_action="Paused after backend restart")
        changed = True
    if not changed:
        return
    record["message"] = (
        "Backend restarted with unfinished provider work. Saved research is intact."
        if blocked
        else "Backend restarted. Saved research is paused for explicit Resume."
    )
    rs._refresh_token_accounting(record)
    if record.get("strategy_runs"):
        record["outcome"] = rs._outcome(record)
        record["strategy_assessments"] = rs._strategy_assessments(record)
        record["portfolio_decision"] = rs._portfolio_decision(record)
    rs._event(record, "interrupted", record["message"])
    rs._save(path, record)
    project_collaboration.advance_checkpoint_revision(path)


async def recover_admitted_orphans(
    path: str, browser: BrowserAuthority, *, session_id: str | None = None
) -> None:
    """On authenticated reconnect, recover only the creator's dead checkpoint.

    Viewing history never starts a worker. A live OS lock, a foreign execution,
    an occupied project lease or uncertain identity leaves the record alone.
    """
    from sigma import project_collaboration

    path = inspect_project(path).path
    records = [rs._read(path, session_id)] if session_id is not None else rs._all(path)
    for candidate in records:
        if candidate.get("inference_admission_version") != ingress.VERSION or candidate.get(
            "status"
        ) not in ("queued", "running"):
            continue
        run_id = candidate["id"]
        try:
            async with rs._session_state_lock(run_id), rs._manager_lock:
                with (
                    rs._project_manager_lock(path),
                    rs._idle_worker_lock(path, run_id),
                    project_write_lock(path, advance_revision=False),
                ):
                    project_collaboration.require_execution_operator(
                        path, "session", run_id, "Research session"
                    )
                    _recover_registered_checkpoint_locked(path, rs._read(path, run_id), browser)
        except (ProjectError, OSError, sqlite3.Error, rs.cloud_research.CloudResearchUnavailable):
            # Read-only history remains available to other collaborators.
            continue


async def prepare_admitted_resume(
    path: str,
    session_id: str,
    *,
    browser_presence_required: bool = False,
    lifecycle: FundedLifecycle | None = None,
) -> dict[str, Any]:
    """Queue a clean stopped checkpoint, or recover an unowned clean queue.

    A lease or task launch may fail after the durable Resume transition. A
    later explicit Resume may launch that queue using fresh authority, without
    extending its already-adjusted deadline or replaying any physical attempt.
    """
    from sigma import project_collaboration
    from sigma.memory_guard import require_capacity

    require_capacity()
    async with rs._session_state_lock(session_id), rs._manager_lock:
        with (
            rs._project_manager_lock(path),
            rs._idle_worker_lock(path, session_id),
            project_write_lock(path, advance_revision=False),
        ):
            record = rs._read(path, session_id)
            if record.get("inference_admission_version") != ingress.VERSION:
                raise ProjectError("Admitted research checkpoint is required.")
            project_collaboration.require_execution_operator(
                path, "session", session_id, "Research session"
            )
            # Reconcile a dead registered worker before interpreting its saved
            # status. Never mutate on a changed-cap Resume request.
            from sigma.provider_job_lifecycle import FundedResearchJobs

            if isinstance(lifecycle, FundedResearchJobs) and record["status"] in {
                "running",
                "queued",
                "paused",
                "stopped",
            }:
                lifecycle.validate_resume_budget(path, record)
                _recover_registered_checkpoint_locked(path, record, lifecycle.browser)
            retired, unaccounted = _retired_role_ids(record, path, lifecycle)
            recovered_flag = bool(
                record.get("admitted_orphan_recovery_blocked") and not unaccounted
            )
            if recovered_flag:
                record.pop("admitted_orphan_recovery_blocked")
            validate_admitted_configuration(record, path)
            queued = record["status"] == "queued"
            if record["status"] not in {"paused", "stopped", "queued"}:
                raise ProjectError(
                    "Only a clean stopped, paused or unowned queued session can be resumed."
                )
            task = rs._tasks.get(session_id)
            if task is not None and not task.done():
                raise ProjectError("Research worker is still releasing resources.")
            if _unreconciled_supervisor(record) or _unresolved_roles(record, retired):
                raise ProjectError(
                    "Research is paused because an earlier provider request has an unknown "
                    "outcome. Saved findings are intact."
                )
            if record["calls_used"] >= record["call_limit"]:
                raise ProjectError("No remaining research call budget.")
            if not any(
                branch["status"] in {"paused", "stopped", "queued"}
                for branch in record["strategy_runs"]
            ):
                raise ProjectError("No resumable research strategy remains.")
            # Recheck the same trusted ledger under the worker/project locks before
            # any checkpoint mutation, including presence and deadline adjustments.
            if lifecycle is not None:
                lifecycle.validate_resume_budget(path, record)
            elif (
                rs.cloud_research.billing_enabled()
                or record.get("iteration_policy_version") == rs.ADAPTIVE_POLICY_VERSION
            ):
                raise ProjectError("Funded research requires fresh budget validation.")
            presence_changed = browser_presence_required and not record.get(
                "browser_presence_required"
            )
            if browser_presence_required:
                record["browser_presence_required"] = True
            if record.get("browser_presence_required") and (
                not rs.research_preferences.allow_unattended_background_execution()
                and not rs.research_presence.has_live_viewer(path)
            ):
                raise ProjectError("Browser presence could not be confirmed.")
            if queued:
                if (
                    record.get("stopped_at") is not None
                    or record.get("stop_advisory")
                    or any(
                        branch["status"] in {"running", "paused", "stopped"}
                        for branch in record["strategy_runs"]
                    )
                    or not any(branch["status"] == "queued" for branch in record["strategy_runs"])
                    or rs._call_timeout_seconds(record) <= 0
                ):
                    raise ProjectError("Saved research is not ready to resume safely.")
                if presence_changed or recovered_flag:
                    rs._save(path, record)
                    project_collaboration.advance_checkpoint_revision(path)
                return rs._public(record)
            _restore_retired_role_frontier(record, retired)
            # Preserve the original remaining active-time window; do not grant
            # more time or calls automatically. Older paused records use their
            # last durable update when no explicit pause timestamp was written.
            now = datetime.now(UTC)
            if isinstance(record.get("deadline_at"), str):
                stopped_at = record.get("stopped_at") or record.get("updated_at")
                if not isinstance(stopped_at, str):
                    raise ProjectError("Research pause time is unavailable.")
                stopped_for = now - datetime.fromisoformat(stopped_at)
                deadline = datetime.fromisoformat(record["deadline_at"]) + stopped_for
                if stopped_for.total_seconds() < 0 or deadline <= now:
                    raise ProjectError("Research time budget cannot be resumed.")
                record["deadline_at"] = deadline.isoformat()
                record["stopped_duration_seconds"] = (
                    float(record.get("stopped_duration_seconds", 0)) + stopped_for.total_seconds()
                )
            record.pop("stopped_at", None)
            record.pop("stop_advisory", None)
            for branch in record["strategy_runs"]:
                if branch["status"] in {"paused", "stopped"}:
                    branch.update(status="queued", current_action="Resuming", reason=None)
            record.update(
                status="queued",
                current_action="Resuming",
                message="Research resuming from the last saved findings.",
                updated_at=rs._now(),
            )
            rs._event(record, "resumed", record["message"])
            rs._save(path, record)
            project_collaboration.advance_checkpoint_revision(path)
            return rs._public(record)


def _branch(record: dict[str, Any], strategy_id: str) -> dict[str, Any]:
    return next(item for item in record["strategy_runs"] if item["strategy_id"] == strategy_id)


def _slot_ready(record: dict[str, Any], branch: dict[str, Any], role: str, cycle: int) -> bool:
    strategy_id = branch["strategy_id"]
    if (
        record["status"] in TERMINAL
        or branch["status"] not in {"queued", "running"}
        or branch.get("protocol_repair_isolation")
        or rs._accepted_role_slot(record, strategy_id, role, cycle)
        or record["calls_used"] >= record["call_limit"]
        or rs._call_timeout_seconds(record) <= 0
        or any(
            step.get("strategy_id") == strategy_id and step.get("status") == "running"
            for step in record["steps"]
        )
    ):
        return False
    if role == "investigator":
        return (
            cycle == branch["cycle"] + 1
            and cycle <= record["cycle_limit"]
            and not record.get("turn_limit_stop_requested")
            and branch.get("pending_investigation") is None
            and branch.get("pending_skeptic") is None
        )
    return (
        role == "skeptic"
        and cycle == branch["cycle"]
        and branch.get("pending_investigation") is not None
        and branch.get("pending_skeptic") is None
    )


@dataclass(frozen=True)
class _SupervisorInput:
    messages: list[dict[str, str]]
    observation: dict[str, Any]
    objective: str
    repeated_text: str
    mode: str
    safe_policy: bool
    checkpoint: dict[str, Any]


def _supervisor_input(
    record: dict[str, Any], strategy_id: str, cycle: int
) -> _SupervisorInput | None:
    observation: dict[str, Any] = {}
    messages = rs._supervisor_pair_input(record, strategy_id, cycle, observation=observation)
    if messages is None:
        return None
    mode = record["session_settings"]["supervisor_mode"]
    versioned = rs._effective_steering_v2(record)
    safe_policy = record.get("agent_role_policy_version") == 2 or versioned
    objective = session_supervisor.research_objective(record)
    repeated = session_supervisor.steering_prompt(mode, versioned)
    identities = {
        step["role"]: step["id"]
        for step in record["steps"]
        if step.get("strategy_id") == strategy_id
        and step.get("cycle") == cycle
        and step.get("role") in {"investigator", "skeptic"}
        and step.get("status") == "completed"
    }
    semantic = {
        "messages": messages,
        "objective": objective,
        "repeated": repeated,
        "mode": mode,
        "safe_policy": safe_policy,
        "accepted_steps": identities,
    }
    checkpoint = {
        "version": ingress.VERSION,
        "role": "supervisor",
        "sha256": hashlib.sha256(
            json.dumps(semantic, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest(),
        "accepted_steps": identities,
    }
    return _SupervisorInput(
        messages, observation, objective, repeated, mode, safe_policy, checkpoint
    )


def _matching_supervisor(
    record: dict[str, Any], identity: RoleIdentity, checkpoint: dict[str, Any]
) -> dict[str, Any] | None:
    if record.get("project_id") != identity.project_id or record.get("id") != identity.session_id:
        return None
    matches = [
        review
        for review in record.get("supervisor_reviews", [])
        if review.get("id") == identity.attempt_id
        and review.get("pair_key") == f"{identity.strategy_id}:{identity.cycle}"
        and review.get("strategy_id") == identity.strategy_id
        and review.get("cycle") == identity.cycle
        and review.get("semantic_checkpoint") == checkpoint
    ]
    return matches[0] if len(matches) == 1 else None


def _running_supervisor(
    record: dict[str, Any], identity: RoleIdentity, checkpoint: dict[str, Any]
) -> dict[str, Any] | None:
    review = _matching_supervisor(record, identity, checkpoint)
    if (
        review is None
        or review.get("status") != "running"
        or review.get("inference_admission_version") != ingress.VERSION
        or record["status"] != "running"
    ):
        return None
    try:
        frozen = _supervisor_input(record, identity.strategy_id, identity.cycle)
    except ProjectError:
        return None
    return review if frozen is not None and frozen.checkpoint == checkpoint else None


def _running_step(
    record: dict[str, Any],
    identity: RoleIdentity,
    checkpoint: dict[str, Any],
    iteration: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if (
        record.get("project_id") != identity.project_id
        or record.get("id") != identity.session_id
        or record.get("status") in TERMINAL
        or rs._accepted_role_slot(record, identity.strategy_id, identity.role, identity.cycle)
    ):
        return None
    matches = [
        step
        for step in record.get("steps", [])
        if step.get("id") == identity.attempt_id
        and step.get("status") == "running"
        and step.get("strategy_id") == identity.strategy_id
        and step.get("role") == identity.role
        and step.get("cycle") == identity.cycle
        and step.get("semantic_checkpoint") == checkpoint
        and step.get("iteration_dispatch") == iteration
        and (iteration is None or _valid_iteration_dispatch(record, step, iteration))
    ]
    branch = _branch(record, identity.strategy_id)
    if len(matches) != 1 or branch["status"] != "running" or branch["cycle"] != identity.cycle:
        return None
    return matches[0]


# This expectation belongs to the task performing the physical claim. The
# registered B4 fence must execute synchronously within that same claim.
_expected_intent: ContextVar[tuple[RoleIdentity, dict[str, Any], dict[str, Any] | None] | None] = (
    ContextVar("research_expected_intent", default=None)
)


def require_saved_role_intent(identity: RoleIdentity, binding: InferenceBinding) -> None:
    """Revalidate the current running role inside B4's project admission fence.

    The caller holds the canonical project read lock through durable intent
    creation. Do not acquire another write lock or await from this callback.
    This is a domain-state check, not a credential or billing authorization.
    """
    expected = _expected_intent.get()
    if expected is None or expected[0] != identity:
        raise ProjectError("Research attempt has no current semantic intent.")
    record = rs._read(identity.path, identity.session_id)
    execution = _execution.get()
    if execution is None or (execution.path, execution.session_id) != (
        identity.path,
        identity.session_id,
    ):
        raise ProjectError("Research attempt has no current execution authority.")
    _require_compiler_checkpoint(record, execution)
    from sigma.research_admitted_curation import require_current_curation_proof

    require_current_curation_proof(record)
    if (
        binding.project != identity.project_id
        or binding.operation_id != identity.session_id
        or binding.attempt_id != identity.attempt_id
        or record.get("inference_admission_version") != ingress.VERSION
        or record.get("status") != "running"
    ):
        raise ProjectError("Research attempt changed before durable intent.")
    if identity.role == "supervisor":
        review = _running_supervisor(record, identity, expected[1])
        if (
            review is None
            or review.get("model") != binding.model
            or review.get("reasoning_effort") != binding.effort
            or rs._stop_advisory_requested(record, identity.path)
            or rs._call_timeout_seconds(record) <= 0
        ):
            raise ProjectError("Supervisor attempt changed before durable intent.")
        return
    matches = [step for step in record.get("steps", []) if step.get("id") == identity.attempt_id]
    if len(matches) != 1:
        raise ProjectError("Research attempt checkpoint missing or ambiguous.")
    step = matches[0]
    checkpoint = step.get("semantic_checkpoint")
    if (
        not isinstance(checkpoint, dict)
        or checkpoint != expected[1]
        or checkpoint.get("version") != ingress.VERSION
        or checkpoint.get("role") != identity.role
        or not isinstance(checkpoint.get("sha256"), str)
        or step.get("inference_admission_version") != ingress.VERSION
        or step.get("attempt_id") != identity.attempt_id
        or step.get("model") != binding.model
        or step.get("reasoning_effort") != binding.effort
        or not any(
            branch.get("strategy_id") == identity.strategy_id
            for branch in record.get("strategy_runs", [])
        )
        or _running_step(record, identity, checkpoint, expected[2]) is None
        or rs._stop_advisory_requested(record, identity.path)
        or rs._call_timeout_seconds(record) <= 0
    ):
        raise ProjectError("Research attempt changed before durable intent.")


@dataclass(frozen=True)
class _SchedulerAuthority:
    inner: AttemptAuthority
    identity: RoleIdentity
    checkpoint: dict[str, Any]
    state_lock: asyncio.Lock
    iteration: dict[str, Any] | None = None

    async def resolve(self, binding: InferenceBinding) -> CredentialLease:
        return await self.inner.resolve(binding)

    async def before_dispatch(
        self, wire: WireAdmission, lease: CredentialLease, claim_id: str
    ) -> None:
        # Session state -> provider authority (vault -> auth DB -> ledger).
        # Never hold this lock across provider I/O or credential resolution.
        async with self.state_lock:
            record = rs._read(self.identity.path, self.identity.session_id)
            require_admitted_session(record, self.identity.path, before_role=True)
            running = (
                _running_supervisor(record, self.identity, self.checkpoint)
                if self.identity.role == "supervisor"
                else _running_step(record, self.identity, self.checkpoint, self.iteration)
            )
            if (
                running is None
                or rs._stop_advisory_requested(record, self.identity.path)
                or rs._call_timeout_seconds(record) <= 0
                or inspect_project(self.identity.path).project.id != self.identity.project_id
            ):
                raise ProjectError("Research attempt changed before dispatch.")
            token = _expected_intent.set((self.identity, dict(self.checkpoint), self.iteration))
            try:
                await self.inner.before_dispatch(wire, lease, claim_id)
            finally:
                _expected_intent.reset(token)

    async def finish(
        self, binding: InferenceBinding, receipt: AttemptReceipt, claim_id: str
    ) -> None:
        await self.inner.finish(binding, receipt, claim_id)


def _observation(event: InferenceObservation) -> dict[str, Any]:
    # Never persist the full binding, credential, native payload or raw response.
    return {
        "claim_id": event.claim_id,
        "attempt_id": event.binding.attempt_id,
        "provider": event.binding.family,
        "model": event.binding.model,
        "funding": event.binding.funding,
        "connection_id": event.binding.connection_id,
        "reasoning_effort": event.binding.effort,
        "request_sha256": event.request_sha256,
        "request_bytes": event.request_bytes,
        "receipt_state": event.receipt.state,
        "usage": asdict(event.receipt.usage),
        "terminal_reason": event.terminal_reason,
    }


def _retain_unaccepted_observation(
    record: dict[str, Any],
    identity: RoleIdentity,
    checkpoint: dict[str, Any],
    binding: InferenceBinding,
    observations: list[InferenceObservation],
) -> bool:
    """Attach receipt metadata to the original step, never to a replacement."""
    if (
        record.get("project_id") != identity.project_id
        or len(observations) != 1
        or observations[0].binding != binding
    ):
        return False
    matches = [
        step
        for step in record["steps"]
        if step.get("id") == identity.attempt_id
        and step.get("semantic_checkpoint") == checkpoint
        and step.get("role") == identity.role
        and step.get("cycle") == identity.cycle
        and step.get("strategy_id") == identity.strategy_id
        and step.get("status") in {"running", "interrupted", "incomplete", "failed"}
    ]
    if len(matches) != 1 or "inference_observation" in matches[0]:
        return False
    matches[0]["inference_observation"] = _observation(observations[0])
    return True


def _finish_step(record: dict[str, Any]) -> None:
    record["current_steps"] = [
        step["id"] for step in record["steps"] if step.get("status") == "running"
    ]
    record["current_step"] = record["current_steps"][-1] if record["current_steps"] else None
    record["updated_at"] = rs._now()
    rs._refresh_token_accounting(record)


def _supervisor_slot_ready(record: dict[str, Any], strategy_id: str, cycle: int) -> bool:
    settings = record.get("session_settings") or {}
    reviews = record.get("supervisor_reviews", [])
    return (
        record["status"] == "running"
        and settings.get("supervisor_mode") in {"none", "light", "medium", "heavy"}
        and record.get("supervisor_ceiling_calls", 0) > len(reviews)
        and record["calls_used"] < record["call_limit"]
        and rs._call_timeout_seconds(record) > 0
        and not any(row.get("pair_key") == f"{strategy_id}:{cycle}" for row in reviews)
    )


async def admitted_supervisor_call(
    session_id: str, path: str, strategy_id: str, cycle: int, state_lock: asyncio.Lock
) -> None:
    """Reserve one optional review in the same job, never replay an uncertain attempt."""
    async with rs._portfolio_global_gate(session_id):
        async with state_lock:
            with project_write_lock(path):
                record = rs._read(path, session_id)
                execution = require_admitted_session(record, path, before_role=True)
                if not _supervisor_slot_ready(record, strategy_id, cycle):
                    return
                if rs._stop_advisory_requested(record, path):
                    return
                if _supervisor_input(record, strategy_id, cycle) is None:
                    return
                identity = RoleIdentity(
                    path,
                    record["project_id"],
                    session_id,
                    strategy_id,
                    "supervisor",
                    cycle,
                    str(uuid4()),
                )
        route = await execution.resolver(identity)
        binding = route.binding
        if (
            binding.project != identity.project_id
            or binding.operation_id != session_id
            or binding.attempt_id != identity.attempt_id
        ):
            raise ProjectError("Supervisor route does not match its execution identity.")
        async with state_lock:
            with project_write_lock(path):
                record = rs._read(path, session_id)
                require_admitted_session(record, path, before_role=True)
                if (
                    not _supervisor_slot_ready(record, strategy_id, cycle)
                    or rs._stop_advisory_requested(record, path)
                    or inspect_project(path).project.id != identity.project_id
                ):
                    return
                frozen = _supervisor_input(record, strategy_id, cycle)
                if frozen is None:
                    return
                review = {
                    "id": identity.attempt_id,
                    "pair_key": f"{strategy_id}:{cycle}",
                    "strategy_id": strategy_id,
                    "cycle": cycle,
                    "inference_admission_version": ingress.VERSION,
                    "semantic_checkpoint": frozen.checkpoint,
                    "status": "running",
                    "attempt_status": "preparing",
                    "started_at": rs._now(),
                    "model": binding.model,
                    "reasoning_effort": binding.effort,
                    "pmt": asdict(pmt_for_binding(binding)),
                    "backend_build_commit": rs.build_commit(),
                    "execution_settings": rs._steering_execution_settings(record),
                    "input_observation": frozen.observation,
                }
                record.setdefault("supervisor_reviews", []).append(review)
                record["calls_used"] += 1
                rs._event(
                    record,
                    "supervisor.started",
                    "Independent process review reserved.",
                    "supervisor",
                )
                rs._save(path, record)
                timeout = rs._call_timeout_seconds(record)

        _trace(
            path,
            session_id,
            "supervisor_reserved",
            attempt_id=identity.attempt_id,
            role="supervisor",
            cycle=cycle,
            family=binding.family,
            model=binding.model,
            status="running",
        )
        observations: list[InferenceObservation] = []
        result: chat.AdmittedSupervisorResult | None = None
        cancelled = False
        try:
            async with asyncio.timeout(timeout):
                result = await chat.respond_admitted_supervisor(
                    route=chat.AdmittedChatRoute(
                        binding,
                        _SchedulerAuthority(
                            route.authority, identity, frozen.checkpoint, state_lock
                        ),
                        route.limits,
                        capability=route.vertex_capability,
                        personal_worker=route.personal_worker,
                        native_allowance=route.native_allowance,
                    ),
                    project_id=identity.project_id,
                    session_id=session_id,
                    attempt_id=identity.attempt_id,
                    messages=[dict(message) for message in frozen.messages],
                    research_objective=frozen.objective,
                    repeated_text=frozen.repeated_text,
                    process_guidance_codes=frozen.safe_policy,
                    on_observation=observations.append,
                )
        except asyncio.CancelledError:
            cancelled = True
        except Exception as exc:  # noqa: BLE001 — optional review cannot fail accepted research
            _trace(
                path,
                session_id,
                "supervisor_failed",
                attempt_id=identity.attempt_id,
                role="supervisor",
                cycle=cycle,
                family=binding.family,
                model=binding.model,
                error=exc,
                status="failed",
            )
            rs.logging.getLogger("sigma.lifecycle").warning(
                "session.admitted_supervisor_failed session_id=%s error_type=%s",
                session_id,
                type(exc).__name__,
            )
        async with state_lock:
            with project_write_lock(path):
                record = rs._read(path, session_id)
                review = _matching_supervisor(record, identity, frozen.checkpoint)
                if review is not None and "inference_observation" not in review:
                    observation = (
                        observations[0]
                        if len(observations) == 1 and observations[0].binding == binding
                        else None
                    )
                    usage_known = False
                    if observation is not None:
                        review["inference_observation"] = _observation(observation)
                        usage = observation.receipt.usage
                        usage_known = (
                            observation.receipt.state == "terminal"
                            and not usage.invalid
                            and usage.input_tokens is not None
                            and usage.output_tokens is not None
                        )
                        if usage_known:
                            review["token_usage"] = {
                                "input_tokens": usage.input_tokens,
                                "output_tokens": usage.output_tokens,
                                "cached_input_tokens": usage.cached_input_tokens,
                                "reasoning_tokens": usage.reasoning_output_tokens,
                            }
                    review["attempt_status"] = "settled" if usage_known else "unknown"
                    review["token_usage_status"] = "reported" if usage_known else "unavailable"
                    accepted = (
                        not cancelled
                        and result is not None
                        and observation is not None
                        and observation == result.observation
                        and usage_known
                        and _running_supervisor(record, identity, frozen.checkpoint) is not None
                        and not rs._stop_advisory_requested(record, path)
                        and rs._call_timeout_seconds(record) > 0
                        and inspect_project(path).project.id == identity.project_id
                    )
                    if accepted and result is not None:
                        assessment = result.assessment
                        original = (
                            session_supervisor.constrain_guidance(assessment)
                            if frozen.safe_policy
                            else None
                        )
                        if frozen.mode == "none":
                            assessment.update(action="continue", recipient=None, guidance="")
                        previous = next(
                            (
                                row
                                for row in record["supervisor_reviews"]
                                if row.get("strategy_id") == strategy_id
                                and row.get("cycle") == cycle - 1
                                and row.get("status") == "completed"
                            ),
                            None,
                        )
                        suppressed = (
                            session_supervisor.suppress_recent_recurrence(
                                assessment,
                                record["supervisor_reviews"],
                                strategy_id,
                                cycle,
                                frozen.observation,
                            )
                            if frozen.safe_policy
                            else session_supervisor.suppress_repeated_guidance(
                                assessment,
                                previous,
                                frozen.observation.get("participant_access", {}),
                                observation=frozen.observation,
                            )
                        )
                        if original is not None:
                            review["original_process_proposal"] = original
                        if suppressed is not None:
                            review["suppressed_intervention"] = suppressed
                        if frozen.safe_policy and assessment["action"] in {"nudge", "redirect"}:
                            review["recurrence_status"] = (
                                "comparison_unavailable_or_changed"
                                if previous is not None
                                else "no_adjacent_completed_review"
                            )
                        elif suppressed is not None:
                            review["recurrence_status"] = "exact_observed_recurrence_suppressed"
                        review.update(status="completed", assessment=assessment)
                    elif review["status"] == "running":
                        review.update(
                            status="interrupted" if cancelled else "failed",
                            reason="Independent process review unavailable; research is retained.",
                        )
                    review["finished_at"] = rs._now()
                    rs._refresh_token_accounting(record)
                    rs._event(
                        record,
                        "supervisor.completed" if accepted else "supervisor.failed",
                        "Independent process review saved."
                        if accepted
                        else "Independent process review unavailable; research is retained.",
                        "supervisor",
                    )
                    rs._save(path, record)
        _trace(
            path,
            session_id,
            "supervisor_finished",
            attempt_id=identity.attempt_id,
            role="supervisor",
            cycle=cycle,
            family=binding.family,
            model=binding.model,
            status="completed"
            if review is not None and review.get("status") == "completed"
            else "failed",
        )
        if cancelled:
            raise asyncio.CancelledError


async def admitted_role_call(
    session_id: str,
    path: str,
    strategy_id: str,
    role: str,
    cycle: int,
    state_lock: asyncio.Lock,
) -> bool:
    tools = await asyncio.to_thread(rs.execution_capabilities)
    if role == "skeptic":
        await rs._complete_pending_python(session_id, path, strategy_id, cycle, state_lock)
    async with rs._portfolio_global_gate(session_id):
        record = rs._read(path, session_id)
        execution = require_admitted_session(record, path, before_role=True)
        if (record.get("obligation_attention") or {}).get("model_curation_enabled") is True:
            from sigma.research_admitted_curation import (
                RegisteredCurationJobs,
                registered_curation_scope,
            )

            jobs = execution.lifecycle
            if not isinstance(jobs, RegisteredCurationJobs):
                raise ProjectError("Registered curation budget authority is unavailable.")
            async with registered_curation_scope(
                path,
                session_id,
                strategy_id,
                role,
                cycle,
                state_lock,
                jobs=jobs,
            ):
                accepted = await _admitted_role_with_capacity(
                    session_id, path, strategy_id, role, cycle, state_lock, tools
                )
        else:
            accepted = await _admitted_role_with_capacity(
                session_id, path, strategy_id, role, cycle, state_lock, tools
            )
    if accepted and role == "investigator":
        await rs._complete_pending_python(session_id, path, strategy_id, cycle, state_lock)
    return accepted


async def _admitted_role_with_capacity(
    session_id: str,
    path: str,
    strategy_id: str,
    role: str,
    cycle: int,
    state_lock: asyncio.Lock,
    tools: list[dict[str, Any]],
) -> bool:
    # The fair capacity wait precedes fresh routing and any durable attempt.
    async with state_lock:
        with project_write_lock(path):
            record = rs._read(path, session_id)
            execution = require_admitted_session(record, path, before_role=True)
            branch = _branch(record, strategy_id)
            if rs._call_timeout_seconds(record) <= 0 and record["status"] not in TERMINAL:
                branch.update(
                    status="ended", current_action="Time limit", reason="Session deadline reached."
                )
                rs._save(path, record)
                return False
            if not _slot_ready(record, branch, role, cycle):
                return False
            if rs._stop_advisory_requested(record, path):
                rs._save(path, record)
                return False
            identity = RoleIdentity(
                path, record["project_id"], session_id, strategy_id, role, cycle, str(uuid4())
            )
    # Resolve fresh provider/model and explicit limits for each physical role.
    _trace(
        path,
        session_id,
        "role_route_requested",
        attempt_id=identity.attempt_id,
        role=role,
        cycle=cycle,
    )
    try:
        route = await execution.resolver(identity)
    except Exception as exc:
        _trace(
            path,
            session_id,
            "role_route_failed",
            attempt_id=identity.attempt_id,
            role=role,
            cycle=cycle,
            error=exc,
            status="rejected",
        )
        raise
    binding = route.binding
    _trace(
        path,
        session_id,
        "role_route_ready",
        attempt_id=identity.attempt_id,
        role=role,
        cycle=cycle,
        family=binding.family,
        model=binding.model,
    )
    if (
        binding.project != identity.project_id
        or binding.operation_id != session_id
        or binding.attempt_id != identity.attempt_id
    ):
        raise ProjectError("Research route does not match its requested execution identity.")
    async with state_lock:
        # Read and publish the running checkpoint under the same cross-process
        # project lock used by Stop/Pause; no await inside the transaction.
        with project_write_lock(path):
            record = rs._read(path, session_id)
            require_admitted_session(record, path, before_role=True)
            branch = _branch(record, strategy_id)
            if not _slot_ready(record, branch, role, cycle):
                return False
            if rs._stop_advisory_requested(record, path):
                rs._save(path, record)
                return False
            if inspect_project(path).project.id != identity.project_id:
                raise ProjectError("Project identity changed before research preparation.")
            context, _, guidance, _, _ = rs._portfolio_dispatch_context(
                record, branch, role, cycle, strategy_id, None, tools
            )
            # A preview that reopened a parked strategy is not delivery.
            # Recheck against the final native semantic context before making
            # any attempt, recording guidance or charging the domain quota.
            if role == "investigator" and rs.adaptive_schedule_enabled(record):
                wire_facts = rs.adaptive_reopening_wire_facts(branch, context)
                repark = rs.adaptive_propose_repark(wire_facts) if wire_facts is not None else None
                if repark is not None:
                    branch["adaptive_schedule"] = rs.adaptive_apply_repark(
                        branch["adaptive_schedule"], repark
                    )
                    branch.update(
                        status="ended",
                        current_question="",
                        current_action="Deferred · reopening basis unavailable",
                        reason="The reopening basis did not survive final context selection.",
                    )
                    rs._event(record, "iteration.reparked", branch["reason"])
                    rs._save(path, record)
                    return False
            checkpoint = ingress.semantic_checkpoint(record, role, context)
            iteration = (
                dispatch_checkpoint(
                    Scope(session_id, strategy_id, cycle),
                    role,
                    context["question"],
                    context["context_artifact_ids"],
                    policy_version=record.get("iteration_policy_version", LEGACY_VERSION),
                )
                if record.get("iteration_contract_version") == CONTRACT_VERSION
                else None
            )
            record["calls_used"] += 1
            branch["calls_used"] += 1
            branch.update(status="running", current_action=role.title(), cycle=cycle)
            record.update(
                status="running",
                cycle=max(item["cycle"] for item in record["strategy_runs"]),
                current_action=f"{role.title()} · {branch['strategy_title']}",
                current_question=branch["current_question"],
                message=f"{role.title()} agent call in progress.",
            )
            step = {
                "id": identity.attempt_id,
                "attempt_id": identity.attempt_id,
                "inference_admission_version": ingress.VERSION,
                "semantic_checkpoint": checkpoint,
                **(
                    {
                        "iteration_dispatch": iteration,
                        "iteration_question_sha256": _iteration_question_digest(
                            context["question"]
                        ),
                    }
                    if iteration is not None
                    else {}
                ),
                "backend_build_commit": rs.build_commit(),
                "execution_settings": rs._steering_execution_settings(record),
                "resume_sequence": rs.session_observability.resume_sequence(record),
                "cycle": cycle,
                "role": role,
                "strategy_id": strategy_id,
                "strategy_title": branch["strategy_title"],
                "model": binding.model,
                "reasoning_effort": binding.effort,
                "pmt": asdict(pmt_for_binding(binding)),
                "status": "running",
                "started_at": rs._now(),
                "call_number": record["calls_used"],
                "context_artifact_ids": context["context_artifact_ids"],
                "context_manifest": context["context_manifest"],
                "prior_session_artifact_ids": context["prior_session_artifact_ids"],
                "context_obligation_count": rs._context_obligation_count(context),
                "computation_inspections": rs._context_computation_inspections(context),
                "peer_strategy_artifact_ids": [
                    item["artifact_id"] for item in context.get("other_strategy_evidence", [])
                ],
                "execution_tools": context.get("execution_tools", []),
                "human_intervention_ids": [item["intervention_id"] for item in guidance],
            }
            rs._record_guidance_delivery(
                record,
                strategy_id=strategy_id,
                role=role,
                cycle=cycle,
                step_id=identity.attempt_id,
                guidance=guidance,
            )
            record["steps"].append(step)
            record["estimated_cost_usd"] = None
            record["cost_status"] = "unavailable"
            _finish_step(record)
            rs._event(record, "call.started", record["message"], role)
            rs._save(path, record)

    _trace(
        path,
        session_id,
        "role_reserved",
        attempt_id=identity.attempt_id,
        role=role,
        cycle=cycle,
        family=binding.family,
        model=binding.model,
        status="running",
    )
    observations: list[InferenceObservation] = []
    diagnostics = RoleAttemptDiagnostics(
        on_phase=lambda phase: _trace(
            path,
            session_id,
            "role_phase",
            attempt_id=identity.attempt_id,
            role=role,
            cycle=cycle,
            family=binding.family,
            model=binding.model,
            phase=phase,
        ),
    )
    diagnostics.mark("preparation")
    try:
        result = await ingress.dispatch_saved_role(
            path,
            role,
            context,
            replace(
                route,
                authority=_SchedulerAuthority(
                    route.authority, identity, checkpoint, state_lock, iteration
                ),
            ),
            on_observation=observations.append,
            diagnostics=diagnostics,
        )
    except (Exception, asyncio.CancelledError) as exc:
        # Only the exact original observation may describe HTTP/receipt facts.
        receipt = (
            observations[0].receipt
            if len(observations) == 1 and observations[0].binding == binding
            else None
        )
        http_status = receipt.http_status if receipt is not None else None
        receipt_state = receipt.state if receipt is not None else None
        cancelled = isinstance(exc, asyncio.CancelledError)
        failure_summary = diagnostics.summary(http_status, receipt_state)
        _trace(
            path,
            session_id,
            "role_failed",
            attempt_id=identity.attempt_id,
            role=role,
            cycle=cycle,
            phase=diagnostics.phase,
            family=binding.family,
            model=binding.model,
            receipt_state=receipt_state,
            http_status=http_status,
            failure=diagnostics.adapter_failure,
            error=exc,
            status="cancelled" if cancelled else "interrupted",
        )
        if not cancelled:
            _LOG.warning(
                "research role not accepted: session_id=%s attempt_id=%s role=%s model=%s "
                "effort=%s phase=%s http_status=%s receipt_state=%s exception_class=%s schema_issues=%s",
                session_id,
                identity.attempt_id,
                role,
                binding.model,
                binding.effort,
                diagnostics.phase,
                http_status,
                receipt_state,
                type(exc).__name__,
                ",".join(diagnostics.validation_issues) or "none",
            )
        async with state_lock:
            with project_write_lock(path):
                record = rs._read(path, session_id)
                # Stop may already have made the session terminal. Preserve its
                # status but close this specific step, never publish its output.
                saved = next(
                    (item for item in record["steps"] if item["id"] == identity.attempt_id), None
                )
                observed = _retain_unaccepted_observation(
                    record, identity, checkpoint, binding, observations
                )
                if saved is not None and saved["status"] == "running":
                    saved.update(
                        status=(
                            "incomplete" if isinstance(exc, IncompleteInference) else "interrupted"
                        ),
                        finished_at=rs._now(),
                        failure_kind="admitted_attempt_not_accepted",
                        token_usage_status="unavailable",
                    )
                    if not cancelled:
                        saved.update(failure_stage=diagnostics.phase, reason=failure_summary)
                    if isinstance(exc, IncompleteInference):
                        saved["incomplete_reason"] = "max_output_tokens"
                    rs._record_guidance_interruption(record, saved, "interrupted")
                    branch = _branch(record, strategy_id)
                    if record["status"] not in TERMINAL:
                        branch.update(
                            status="paused",
                            current_action="Paused · provider attempt",
                            reason=(
                                "The provider did not return a usable response. Saved findings are intact."
                            ),
                        )
                    _finish_step(record)
                    rs._save(path, record)
                elif observed:
                    rs._save(path, record)
        if isinstance(exc, asyncio.CancelledError):
            raise
        return False

    async with state_lock:
        with project_write_lock(path):
            record = rs._read(path, session_id)
            saved = _running_step(record, identity, checkpoint, iteration)
            if (
                saved is None
                or inspect_project(path).project.id != identity.project_id
                or len(observations) != 1
                or observations[0] != result.observation
                or result.observation.binding != binding
            ):
                # Financial settlement belongs to the original claim. Never
                # resurrect a stopped/replaced step or publish late output.
                if _retain_unaccepted_observation(
                    record, identity, checkpoint, binding, observations
                ):
                    rs._save(path, record)
                return False
            branch = _branch(record, strategy_id)
            rs._record_guidance_acknowledgments(
                record,
                strategy_id=strategy_id,
                role=role,
                step_id=identity.attempt_id,
                guidance=guidance,
                output=result.output,
            )
            saved.update(
                status="completed",
                finished_at=rs._now(),
                output=result.output,
                provenance=result.provenance,
                inference_observation=_observation(result.observation),
                token_usage_status=(
                    "reported" if result.usage_status == "measured" else "unavailable"
                ),
            )
            if result.context_evidence is not None:
                saved[admitted_evidence.FIELD] = result.context_evidence
                if admitted_evidence.accepted_evidence(saved) is None:
                    raise ProjectError("Accepted research evidence does not match the receipt.")
            if result.usage_status == "measured":
                saved["token_usage"] = {
                    "input_tokens": result.usage.input_tokens,
                    "output_tokens": result.usage.output_tokens,
                    "cached_input_tokens": result.usage.cached_input_tokens,
                    "reasoning_tokens": result.usage.reasoning_output_tokens,
                }
            if result.transcript_accepted_response_digest is not None:
                saved["transcript_accepted_response_digest"] = (
                    result.transcript_accepted_response_digest
                )
            saved["potential_truncation_fields"] = rs._potential_truncation_fields(
                role, result.output, context_version=record.get("research_context_version")
            )
            if role == "investigator":
                branch["pending_investigation"] = result.output
                if branch.get("pending_peer_handoffs"):
                    branch["active_peer_handoffs"] = branch.pop("pending_peer_handoffs")
                    branch.pop("peer_handoff_base_question", None)
                branch["current_action"] = "Skeptic"
            else:
                branch["pending_skeptic"] = result.output
                branch["current_action"] = "Coordinator"
            _finish_step(record)
            rs._event(record, "call.completed", f"{role.title()} output saved.", role)
            rs._save(path, record)
    _trace(
        path,
        session_id,
        "role_completed",
        attempt_id=identity.attempt_id,
        role=role,
        cycle=cycle,
        family=binding.family,
        model=binding.model,
        receipt_state=result.observation.receipt.state,
        http_status=result.observation.receipt.http_status,
        status="completed",
    )
    return True
