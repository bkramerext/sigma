"""Read-only proof of a settled admitted research attempt.

Historical observations and imported checkpoints cannot authorize a send.
This is a minimized accounting proof, not proof of accepted domain output.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import ExitStack, closing
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from typing import Literal

from sigma import cloud_auth, cloud_research, cloud_workspaces, project_collaboration, projects
from sigma.inference_adapter import AttemptReceipt, InferenceBinding, UsageObservation
from sigma.provider_accounting import maximum_liability, usage_cost
from sigma.provider_admission import _binding_json, _digest, _read_tariff, _units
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
        or row["workspace_id"] != workspace_id
        or row["job_id"] != session_id
        or row["operation_id"] != session_id
        or row["claim_id"] != claim_id
        or row["wire_sha"] != wire_sha256
        or (row["family"], row["model"], row["effort"]) != (family, model, effort)
        or row["state"] != "settled"
        or row["conflict"] != 0
        or type(row["wire_bytes"]) is not int
        or not 0 < row["wire_bytes"] <= row["input_bound"]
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
    usage = UsageObservation(incoming, outgoing, cached, reasoning)
    receipt = AttemptReceipt("terminal", usage, receipt_row["http_status"])
    digest = hashlib.sha256(
        json.dumps(asdict(receipt), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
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
        measured = usage_cost(
            tariff,
            input_tokens=incoming,
            output_tokens=outgoing,
            cached_input_tokens=cached,
            reasoning_output_tokens=reasoning,
        )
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
    )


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
