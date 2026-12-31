"""Workspace-owned standalone generation, distinct from project execution.

The legacy NOT NULL project_id/binding.project storage slot carries a tagged
workspace scope key only for job_kind='workspace'. No project is synthesized.
One immutable pending row owns one job and physical attempt. An interrupted
operation never reopens or inherits a project grant.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, ExitStack, contextmanager, nullcontext
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID, uuid4

from sigma import cloud_auth, cloud_research, cloud_workspaces
from sigma.inference_adapter import (
    InferenceBinding,
    InferenceObservation,
)
from sigma.projects import ProjectError
from sigma.provider_accounting import maximum_liability, receipt_usage_cost
from sigma.provider_admission import (
    _binding_json,
    _digest,
    _read_tariff,
    _receipt_digest,
    _receipt_from_row,
    _units,
)
from sigma.provider_lifecycle import BrowserAuthority, locked_job_quota, role_fence

if TYPE_CHECKING:
    from sigma.inference_adapter import WireAdmission
    from sigma.provider_admission import AdmissionPolicy
    from sigma.provider_registration import ExecutionBudget
    from sigma.provider_router import SelectedProvider
    from sigma.provider_settings import ProviderSettings

WorkspaceKind = Literal["chat_turn", "chat_supervisor", "lean_analysis", "test_model"]
MAX_RESULT_BYTES = 2_000_000


def workspace_scope_key(workspace_id: str) -> str:
    if not isinstance(workspace_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", workspace_id):
        raise ProjectError("Invalid workspace execution scope.")
    return "workspace:" + workspace_id


def is_workspace_scope(scope: str) -> bool:
    return scope.startswith("workspace:")


def semantic_digest(value: Any) -> str:
    return hashlib.sha256(_encode(value).encode()).hexdigest()


def _encode(value: Any) -> str:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )


@dataclass(frozen=True)
class WorkspaceOperation:
    workspace_id: str
    kind: WorkspaceKind
    operation_id: str
    resource_id: str
    input_sha256: str
    semantic_v2_sha256: str | None = None

    def __post_init__(self) -> None:
        workspace_scope_key(self.workspace_id)
        try:
            parsed = UUID(self.operation_id)
            if parsed.version != 4 or str(parsed) != self.operation_id:
                raise ValueError
        except (ValueError, AttributeError, TypeError) as exc:
            raise ProjectError("Invalid workspace operation UUID.") from exc
        if (
            self.kind not in ("chat_turn", "chat_supervisor", "lean_analysis", "test_model")
            or (
                self.kind == "test_model"
                and (
                    self.resource_id not in ("primary", "secondary")
                    or self.semantic_v2_sha256 is not None
                )
            )
            or not isinstance(self.resource_id, str)
            or not 1 <= len(self.resource_id) <= 128
            or not re.fullmatch(r"[0-9a-f]{64}", self.input_sha256)
            or (
                self.semantic_v2_sha256 is not None
                and not re.fullmatch(r"[0-9a-f]{64}", self.semantic_v2_sha256)
            )
        ):
            raise ProjectError("Invalid workspace operation intent.")

    @property
    def scope_key(self) -> str:
        return workspace_scope_key(self.workspace_id)


def verified_workspace(browser: BrowserAuthority) -> cloud_workspaces.Workspace:
    workspace = cloud_workspaces.current()
    principal = cloud_auth.current_principal()
    if (
        workspace is None
        or workspace.guest
        or workspace.verified_subject != browser.owner
        or principal is None
        or principal.subject != browser.owner
        or principal.email != workspace.email
    ):
        raise ProjectError("Verified workspace execution identity unavailable.")
    return workspace


@dataclass(frozen=True)
class WorkspaceJob:
    operation: WorkspaceOperation
    owner: str
    job_id: str
    attempt_id: str
    marker: str
    key: str
    budget: tuple[int, int, Literal["all_provider", "metered"], Decimal | None]
    resource_fence: Callable[[], AbstractContextManager[None]] = field(
        default=nullcontext, repr=False, compare=False
    )


def _schema(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS admitted_workspace_operations_v1 (
            workspace_id TEXT NOT NULL,
            operation_id TEXT NOT NULL,
            owner TEXT NOT NULL,
            job_id TEXT NOT NULL UNIQUE,
            attempt_id TEXT NOT NULL UNIQUE,
            marker TEXT NOT NULL,
            call_limit INTEGER NOT NULL CHECK(call_limit=1),
            token_limit INTEGER NOT NULL,
            cost_scope TEXT NOT NULL,
            cost_limit_units INTEGER,
            result TEXT,
            result_sha TEXT,
            PRIMARY KEY(workspace_id,operation_id)
        )
    """)


def _physical_kind(selected: SelectedProvider) -> str:
    # The user-facing ChatGPT family includes two distinct physical payers.
    # Preserve every existing account, Sponsored and Gemini marker verbatim.
    if selected.kind == "chatgpt" and selected.transport_mode == "api_key":
        return "api_key"
    return selected.kind


def _selection(selected: SelectedProvider) -> dict[str, Any]:
    return {
        "connection_id": selected.connection_id,
        "family": selected.family,
        "kind": _physical_kind(selected),
        "model": selected.model,
        "effort": selected.effort,
        "selection_revision": selected.selection_revision,
        "preference_revision": selected.preference_revision,
        "inference_principal": selected.scope.inference_principal,
        "billing_project": selected.scope.billing_project,
        "location": selected.scope.location,
        "authorization_generation": selected.scope.authorization_generation,
    }


def _operation_record(operation: WorkspaceOperation) -> dict[str, Any]:
    value = asdict(operation)
    if operation.semantic_v2_sha256 is None:
        del value["semantic_v2_sha256"]
    return value


def _same_operation(saved: dict[str, Any], operation: WorkspaceOperation) -> bool:
    current = _operation_record(operation)
    if "semantic_v2_sha256" not in saved:
        current.pop("semantic_v2_sha256", None)
        return saved == current
    # A versioned operation compares only the digest of the authored request.
    # The original full digest and selection remain in the immutable marker.
    return {key: value for key, value in saved.items() if key != "input_sha256"} == {
        key: value for key, value in current.items() if key != "input_sha256"
    }


def _marker(operation, browser, selected, *, model_test_routine=False):
    marker = {
        "operation": _operation_record(operation),
        "owner": browser.owner,
        "selection": _selection(selected),
    }
    if operation.kind == "test_model":
        from sigma.provider_model_test import diagnostic_selection

        marker["model_test"] = diagnostic_selection(browser, selected, routine=model_test_routine)
    return _encode(marker)


def require_selection(job: WorkspaceJob, selected: SelectedProvider) -> None:
    if json.loads(job.marker)["selection"] != _selection(selected):
        raise ProjectError("Workspace operation selection changed.")


def _replay(db, previous, operation: WorkspaceOperation, owner: str):
    marker = json.loads(previous["marker"])
    if (
        previous["owner"] != owner
        or marker["owner"] != owner
        or not _same_operation(marker["operation"], operation)
    ):
        raise ProjectError("Workspace operation identifier belongs to a different request.")
    if previous["result"] is None:
        raise ProjectError("Workspace operation may already have reached the provider.")
    result = json.loads(previous["result"])
    if not isinstance(result, dict) or semantic_digest(result) != previous["result_sha"]:
        raise ProjectError("Workspace operation result changed.")
    _settlement(db, previous, operation, owner)
    return result


def _require_no_native_claim(db, operation: WorkspaceOperation) -> None:
    # Same ledger transaction as registered replay/reservation. Native claims
    # perform the reciprocal check against the registered operation journal.
    if (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='native_workspace_claims_v1'"
        ).fetchone()
        and db.execute(
            "SELECT 1 FROM native_workspace_claims_v1 WHERE workspace_id=? AND operation_id=?",
            (operation.workspace_id, operation.operation_id),
        ).fetchone()
    ):
        raise ProjectError("Workspace operation already belongs to native execution.")


def replay_workspace(
    browser: BrowserAuthority,
    operation: WorkspaceOperation,
    *,
    resource_fence: Callable[[], AbstractContextManager[None]] = nullcontext,
) -> dict[str, Any] | None:
    """Read a completed operation using its original intent and settlement proof."""
    if verified_workspace(browser).workspace_id != operation.workspace_id:
        raise ProjectError("Workspace operation authority changed.")
    with resource_fence(), role_fence(browser), cloud_research._transaction() as db:
        _schema(db)
        _require_no_native_claim(db, operation)
        previous = db.execute(
            "SELECT * FROM admitted_workspace_operations_v1 WHERE workspace_id=? AND operation_id=?",
            (operation.workspace_id, operation.operation_id),
        ).fetchone()
        if previous is None:
            return None
        return _replay(db, previous, operation, browser.owner)


def _cap(budget):
    calls, tokens, scope, cost = budget
    return calls, tokens, scope, cloud_research._ceiling_units(cost) if cost is not None else None


def start_workspace(
    browser: BrowserAuthority,
    operation: WorkspaceOperation,
    selected: SelectedProvider,
    budget: ExecutionBudget,
    *,
    resource_fence: Callable[[], AbstractContextManager[None]] = nullcontext,
    replay_resource_fence: Callable[[], AbstractContextManager[None]] | None = None,
    model_test_store: ProviderSettings | None = None,
    model_test_one_shot: bool = False,
    model_test_routine: bool = False,
) -> WorkspaceJob | dict[str, Any]:
    workspace = verified_workspace(browser)
    if workspace.workspace_id != operation.workspace_id or selected.scope.owner != browser.owner:
        raise ProjectError("Workspace operation authority changed.")
    if operation.kind == "test_model":
        from sigma.provider_model_test import validate_reservation

        validate_reservation(
            browser,
            operation,
            selected,
            budget,
            model_test_store,
            one_shot=model_test_one_shot,
            routine=model_test_routine,
        )
    elif model_test_store is not None or model_test_one_shot or model_test_routine:
        raise ProjectError("Diagnostic authority cannot admit another operation.")
    funding = {
        "chatgpt": "personal",
        "chatgpt_sponsored": "sponsored",
        "gemini": "google_project",
        "api_key": "api_key",
        "gateway": "api_key",
    }.get(_physical_kind(selected))
    if funding is None:
        raise ProjectError("Workspace provider grant unavailable.")
    if funding == "personal" and budget.cost_scope != "metered":
        raise ProjectError("Subscription dollar liability is unknown.")
    values = budget.auxiliary_budget()
    if (
        type(budget.call_limit) is not int
        or budget.call_limit != 1
        or type(budget.token_limit) is not int
        or budget.token_limit <= 0
        or budget.cost_scope not in ("all_provider", "metered")
        or budget.cost_limit is None
        or not budget.cost_limit.is_finite()
        or budget.cost_limit < 0
    ):
        raise ProjectError("Workspace one-call funding budget unavailable.")
    marker = _marker(operation, browser, selected, model_test_routine=model_test_routine)
    key = "workspace:" + semantic_digest((operation.scope_key, operation.operation_id))
    job = WorkspaceJob(
        operation,
        browser.owner,
        "workspace:" + uuid4().hex,
        uuid4().hex,
        marker,
        key,
        values,
        resource_fence,
    )
    # A saved-result hit during reservation must recheck authored source
    # freshness, but actual provider claim/publication retains its own fence.
    admission_fence = replay_resource_fence or resource_fence
    with admission_fence(), role_fence(browser) as live, ExitStack() as stack:
        if model_test_store is not None:
            try:
                stack.enter_context(selected.dispatch_fence(model_test_store, browser.owner))
                if selected.catalog_current is None or not selected.catalog_current():
                    raise ProjectError("Diagnostic model catalog changed.")
            except ValueError as exc:
                raise ProjectError("Diagnostic model selection changed.") from exc
        locked_job_quota(live, browser.owner, funding)
        if model_test_one_shot:
            from sigma.provider_model_test import consume_one_shot

            return _reserve_workspace_job(
                job, before_insert=lambda db: consume_one_shot(db, job, live.principal)
            )
        return _reserve_workspace_job(job)


def _reserve_workspace_job(
    job: WorkspaceJob, *, before_insert: Callable[[Any], None] | None = None
) -> WorkspaceJob | dict[str, Any]:
    """Shared journal insertion; caller holds credential/role/settings fences."""
    operation, key = job.operation, job.key
    with cloud_research._transaction() as db:
        _schema(db)
        _require_no_native_claim(db, operation)
        previous = db.execute(
            "SELECT * FROM admitted_workspace_operations_v1 WHERE workspace_id=? AND operation_id=?",
            (operation.workspace_id, operation.operation_id),
        ).fetchone()
        if previous is not None:
            return _replay(db, previous, operation, job.owner)
        totals = db.execute(
            "SELECT COUNT(*),COALESCE(SUM(length(marker)+COALESCE(length(result),0)),0) "
            "FROM admitted_workspace_operations_v1 WHERE workspace_id=?",
            (operation.workspace_id,),
        ).fetchone()
        if totals[0] >= 10000 or totals[1] >= 128_000_000:
            raise ProjectError("Workspace operation journal is full.")
        if before_insert is not None:
            before_insert(db)
        now = cloud_research._now()
        db.execute(
            "INSERT INTO jobs(session_id,workspace_id,project_id,idempotency_key,status,created_at,"
            "updated_at,project_relpath,process_epoch,session_slot,job_kind) "
            "VALUES(?,?,?,?,'running',?,?,?, ?,0,'workspace')",
            (
                job.job_id,
                operation.workspace_id,
                operation.scope_key,
                key,
                now,
                now,
                operation.scope_key,
                cloud_research._PROCESS_EPOCH,
            ),
        )
        db.execute(
            "INSERT INTO admitted_workspace_operations_v1 "
            "(workspace_id,operation_id,owner,job_id,attempt_id,marker,call_limit,token_limit,"
            "cost_scope,cost_limit_units) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                operation.workspace_id,
                operation.operation_id,
                job.owner,
                job.job_id,
                job.attempt_id,
                job.marker,
                *_cap(job.budget),
            ),
        )
    return job


def _pending(db, job: WorkspaceJob):
    _schema(db)
    row = db.execute(
        "SELECT * FROM admitted_workspace_operations_v1 WHERE workspace_id=? AND operation_id=?",
        (job.operation.workspace_id, job.operation.operation_id),
    ).fetchone()
    if (
        row is None
        or (
            row["owner"],
            row["job_id"],
            row["attempt_id"],
            row["marker"],
            row["call_limit"],
            row["token_limit"],
            row["cost_scope"],
            row["cost_limit_units"],
        )
        != (job.owner, job.job_id, job.attempt_id, job.marker, *_cap(job.budget))
        or row["result"] is not None
    ):
        raise ProjectError("Workspace pending operation changed.")
    return row


@contextmanager
def workspace_fence(browser: BrowserAuthority, job: WorkspaceJob) -> Iterator[None]:
    if (
        verified_workspace(browser).workspace_id != job.operation.workspace_id
        or browser.owner != job.owner
    ):
        raise ProjectError("Workspace operation owner changed.")
    # The immutable marker is rechecked inside reserve_intent's transaction.
    with job.resource_fence():
        with cloud_research._transaction() as db:
            _pending(db, job)
        yield


def check_workspace_claim(
    db, policy: AdmissionPolicy, binding: InferenceBinding, *, wire: WireAdmission | None = None
) -> None:
    job = policy.workspace_job
    scoped = is_workspace_scope(binding.project)
    if job is None:
        if scoped or policy.job_kind == "workspace" or policy.diagnostic_claim is not None:
            raise ProjectError("Workspace claim requires exact registered authority.")
        return
    op = job.operation
    if op.kind == "test_model":
        if "draft_model_test" in json.loads(job.marker):
            from sigma.provider_draft_dispatch import validate_draft_claim

            validate_draft_claim(policy, binding, wire, job)
        else:
            from sigma.provider_model_test import validate_diagnostic_claim

            validate_diagnostic_claim(db, policy, binding, wire, job)
        _require_no_native_claim(db, op)
    elif policy.diagnostic_claim is not None:
        raise ProjectError("Diagnostic authority cannot claim another operation.")
    if (
        not scoped
        or policy.job_kind != "workspace"
        or policy.auxiliary_job is not None
        or policy.research_auxiliary is not None
        or (policy.job_id, policy.workspace_id, policy.project_relpath)
        != (job.job_id, op.workspace_id, op.scope_key)
        or (binding.owner, binding.project, binding.operation_id, binding.attempt_id)
        != (job.owner, op.scope_key, op.operation_id, job.attempt_id)
        or (policy.call_limit, policy.token_limit, policy.cost_scope, policy.cost_limit)
        != job.budget
    ):
        raise ProjectError("Workspace claim identity changed.")
    _pending(db, job)
    selection = json.loads(job.marker)["selection"]
    if any(
        getattr(binding, key) != selection[key]
        for key in (
            "connection_id",
            "family",
            "kind",
            "model",
            "effort",
            "inference_principal",
            "billing_project",
            "location",
            "authorization_generation",
        )
    ):
        raise ProjectError("Workspace claim selection changed.")
    if db.execute("SELECT 1 FROM calls WHERE session_id=?", (job.job_id,)).fetchone():
        raise ProjectError("Workspace operation already claimed.")


def _settlement(db, saved, operation: WorkspaceOperation, owner: str, observation=None) -> None:
    """Reconstruct exact paid evidence; no current generation required for replay."""
    job_id, attempt = saved["job_id"], saved["attempt_id"]
    job = db.execute("SELECT * FROM jobs WHERE session_id=?", (job_id,)).fetchone()
    cap = db.execute(
        "SELECT call_limit,token_limit,cost_scope,cost_limit_units FROM provider_job_caps_v1 "
        "WHERE job_id=? AND workspace_id=?",
        (job_id, operation.workspace_id),
    ).fetchone()
    rows = db.execute("SELECT * FROM provider_attempts_v1 WHERE job_id=?", (job_id,)).fetchall()
    if (
        job is None
        or (
            job["workspace_id"],
            job["project_id"],
            job["project_relpath"],
            job["job_kind"],
            job["session_slot"],
            job["idempotency_key"],
        )
        != (
            operation.workspace_id,
            operation.scope_key,
            operation.scope_key,
            "workspace",
            0,
            "workspace:" + semantic_digest((operation.scope_key, operation.operation_id)),
        )
        or cap is None
        or tuple(cap)
        != (
            saved["call_limit"],
            saved["token_limit"],
            saved["cost_scope"],
            saved["cost_limit_units"],
        )
        or len(rows) != 1
    ):
        raise ProjectError("Workspace settlement job proof unavailable.")
    row = rows[0]
    if (
        row["attempt_id"],
        row["workspace_id"],
        row["operation_id"],
        row["state"],
        row["conflict"],
    ) != (attempt, operation.workspace_id, operation.operation_id, "settled", 0):
        raise ProjectError("Workspace settlement attempt proof unavailable.")
    evidence = db.execute(
        "SELECT * FROM provider_binding_evidence_v1 WHERE attempt_id=?", (attempt,)
    ).fetchone()
    receipt = db.execute(
        "SELECT r.*,g.cache_write_input_tokens,g.observed_served_model,g.observed_served_effort "
        "FROM provider_receipt_evidence_v1 r LEFT JOIN provider_receipt_gateway_evidence_v1 g "
        "ON g.attempt_id=r.attempt_id AND g.digest=r.digest WHERE r.attempt_id=? AND r.digest=?",
        (attempt, row["receipt_digest"]),
    ).fetchone()
    if (
        evidence is None
        or not evidence["session_generation"]
        or receipt is None
        or receipt["state"] != "terminal"
        or receipt["invalid"] != 0
    ):
        raise ProjectError("Workspace settlement receipt unavailable.")
    binding = InferenceBinding(**json.loads(evidence["binding_json"]))
    selection = json.loads(saved["marker"])["selection"]
    if (
        (binding.owner, binding.project, binding.operation_id, binding.attempt_id)
        != (owner, operation.scope_key, operation.operation_id, attempt)
        or _binding_json(binding) != evidence["binding_json"]
        or _digest(binding) != row["binding_digest"]
        or (binding.family, binding.kind, binding.funding, binding.model, binding.effort)
        != (row["family"], row["kind"], row["funding"], row["model"], row["effort"])
        or any(
            getattr(binding, key) != selection[key]
            for key in (
                "connection_id",
                "family",
                "kind",
                "model",
                "effort",
                "inference_principal",
                "billing_project",
                "location",
                "authorization_generation",
            )
        )
    ):
        raise ProjectError("Workspace settlement binding changed.")
    incoming, outgoing = receipt["input_tokens"], receipt["output_tokens"]
    cached, reasoning = receipt["cached_input_tokens"], receipt["reasoning_output_tokens"]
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
        or type(row["wire_bytes"]) is not int
        or row["wire_bytes"] <= 0
        or type(row["input_bound"]) is not int
        or row["input_bound"] <= 0
        or (binding.family != "gateway" and row["wire_bytes"] > row["input_bound"])
        or row["input_bound"] + row["output_bound"] > saved["token_limit"]
    ):
        raise ProjectError("Workspace settlement usage changed.")
    # Match the original canonical receipt, including any physical Pro proof.
    try:
        settled = _receipt_from_row(receipt)
    except cloud_research.CloudResearchUnavailable as exc:
        raise ProjectError("Workspace settlement receipt unavailable.") from exc
    if (binding.reasoning_mode == "pro") != (settled.observed_effective_mode == "pro"):
        raise ProjectError("Workspace effective Mode attestation unavailable.")
    digest = _receipt_digest(settled)
    if digest != row["receipt_digest"]:
        raise ProjectError("Workspace settlement receipt digest changed.")
    if binding.funding == "personal":
        # Subscription usage has observed tokens but no dollar tariff. A
        # metered-only cap excludes that unknown monetary amount, exactly as
        # in the registered research settlement proof.
        if (
            saved["cost_scope"] != "metered"
            or row["tariff"] is not None
            or row["charged_units"] is not None
            or row["held_units"] is not None
        ):
            raise ProjectError("Workspace subscription liability changed.")
    else:
        tariff = _read_tariff(row["tariff"])
        if tariff is None:
            raise ProjectError("Workspace settlement tariff unavailable.")
        measured = receipt_usage_cost(tariff, binding, settled)
        if (
            measured is None
            or saved["cost_limit_units"] is None
            or type(row["charged_units"]) is not int
            or type(row["held_units"]) is not int
            or row["charged_units"] != _units(measured)
            or row["held_units"]
            != _units(maximum_liability(tariff, row["input_bound"], row["output_bound"]))
            or not 0 <= row["charged_units"] <= row["held_units"] <= saved["cost_limit_units"]
        ):
            raise ProjectError("Workspace settlement liability changed.")
    calls = db.execute(
        "SELECT call_id,workspace_id,session_id,status,input_tokens,output_tokens,token_reservation,"
        "amount_usd,maximum_liability_usd FROM calls WHERE session_id=?",
        (job_id,),
    ).fetchall()
    sponsored = binding.funding == "sponsored"
    if len(calls) != 1 or tuple(calls[0]) != (
        attempt,
        operation.workspace_id,
        job_id,
        "usage_estimated",
        incoming,
        outgoing,
        incoming + outgoing,
        row["charged_units"] / cloud_research.USD_UNITS if sponsored else 0,
        row["held_units"] / cloud_research.USD_UNITS if sponsored else 0,
    ):
        raise ProjectError("Workspace physical call proof changed.")
    if observation is not None and (
        observation.binding != binding
        or observation.claim_id != row["claim_id"]
        or observation.request_sha256 != row["wire_sha"]
        or observation.request_bytes != row["wire_bytes"]
        or observation.receipt != settled
    ):
        raise ProjectError("Workspace observed receipt changed.")


def complete_workspace(
    browser: BrowserAuthority,
    job: WorkspaceJob,
    publish: Callable[[], dict[str, Any]],
    observation: InferenceObservation,
) -> dict[str, Any]:
    if (
        verified_workspace(browser).workspace_id != job.operation.workspace_id
        or browser.owner != job.owner
    ):
        raise ProjectError("Workspace operation owner changed.")
    with job.resource_fence(), role_fence(browser), cloud_research._transaction() as db:
        saved = _pending(db, job)
        _settlement(db, saved, job.operation, job.owner, observation)
        result = publish()
        encoded = _encode(result)
        if len(encoded.encode()) > MAX_RESULT_BYTES:
            raise ProjectError("Workspace result exceeds its storage bound.")
        updated = db.execute(
            "UPDATE admitted_workspace_operations_v1 SET result=?,result_sha=? "
            "WHERE workspace_id=? AND operation_id=? AND result IS NULL",
            (
                encoded,
                semantic_digest(result),
                job.operation.workspace_id,
                job.operation.operation_id,
            ),
        )
        if updated.rowcount != 1:
            raise ProjectError("Workspace operation publication changed.")
    return result


def finish_workspace(job: WorkspaceJob) -> None:
    # Always retire only this immutable job; cancellation keeps unknown liability.
    with cloud_research._transaction() as db:
        row = db.execute(
            "SELECT owner,job_id,attempt_id,marker FROM admitted_workspace_operations_v1 "
            "WHERE workspace_id=? AND operation_id=?",
            (job.operation.workspace_id, job.operation.operation_id),
        ).fetchone()
        if row is None or tuple(row) != (job.owner, job.job_id, job.attempt_id, job.marker):
            raise ProjectError("Workspace job ownership changed.")
        now = cloud_research._now()
        db.execute(
            "UPDATE calls SET status='unknown',updated_at=? WHERE session_id=? AND workspace_id=? AND status='reserved'",
            (now, job.job_id, job.operation.workspace_id),
        )
        cloud_research._reconcile_claimed_unknown(db)
        db.execute(
            "UPDATE jobs SET status='terminal',updated_at=? WHERE session_id=? AND workspace_id=? AND job_kind='workspace'",
            (now, job.job_id, job.operation.workspace_id),
        )
