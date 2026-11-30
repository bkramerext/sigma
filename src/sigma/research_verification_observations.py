"""Read-only verification observation adapter at the research orchestration boundary.

The policy receives validated facts, never execution or storage authority.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from typing import Any

from sigma.projects import ProjectError
from sigma.python_sandbox import get_execution
from sigma.research_evidence_catalog import (
    build_catalog,
    computation_targets,
    execution_permissions,
)
from sigma.research_evidence_dependencies import _digest, dependency_key

VERIFICATION_VERSION = "verification-result-v1"


def verification_enabled(record: Mapping[str, Any]) -> bool:
    """Old frozen sessions never gain verification observations on resume."""
    if "verification_dependency_version" not in record:
        return False
    if record.get("verification_dependency_version") != VERIFICATION_VERSION:
        raise ProjectError("Unknown frozen verification dependency version")
    return True


def _verification_fingerprint(row: Mapping[str, Any]) -> str:
    return _digest(
        [
            row.get("dependency_key"),
            row.get("execution_id"),
            row.get("execution_status"),
            row.get("result_sha256"),
            row.get("dependency_outcome"),
        ]
    )


def annotate_verification_outcomes(record: Mapping[str, Any], context: dict[str, Any]) -> None:
    """Observe the actual current Investigator computation, not proposed code.

    Reuse the existing saved execution and final evidence permissions. No new
    execution or peer access is granted, and no scientific truth is inferred.
    """
    if not verification_enabled(record):
        return
    context.pop("verification_dependency_outcomes", None)
    strategy = context.get("strategy")
    strategy_id = strategy.get("id") if isinstance(strategy, dict) else record.get("strategy_id")
    project_id, session_id = record.get("project_id"), record.get("id")
    step_id, cycle = context.get("investigator_step_id"), context.get("cycle")
    if (
        not isinstance(project_id, str)
        or not project_id
        or not isinstance(session_id, str)
        or not session_id
        or not isinstance(strategy_id, str)
        or not strategy_id
        or not isinstance(step_id, str)
        or not step_id
        or not isinstance(record.get("project_path"), str)
        or type(cycle) is not int
    ):
        return
    origin = [
        step
        for step in record.get("steps", [])
        if isinstance(step, dict) and step.get("id") == step_id
    ]
    if len(origin) != 1:
        return
    step = origin[0]
    if (
        step.get("role") != "investigator"
        or step.get("status") != "completed"
        or step.get("strategy_id") != strategy_id
        or step.get("cycle") != cycle
        or not isinstance(step.get("output"), dict)
    ):
        return
    output = step["output"]
    rows = []
    for target in computation_targets(context):
        if target["research_artifact_id"] is not None:
            continue
        visible = target["execution"]
        runtime = visible.get("runtime", "python")
        if runtime not in ("python", "sagemath"):
            continue
        field = "sage" if runtime == "sagemath" else "python"
        reference = output.get(field + "_execution")
        source = output.get(field + "_code")
        if (
            not isinstance(source, str)
            or not isinstance(reference, dict)
            or reference.get("id") != visible.get("id")
        ):
            continue
        source_digest = hashlib.sha256(source.encode()).hexdigest()
        if visible.get("source_sha256") != source_digest:
            continue
        try:
            saved = get_execution(record["project_path"], visible["id"])
        except (ProjectError, OSError, ValueError):
            continue
        agent = saved.get("agent")
        saved_cycle = saved.get("cycle")
        if (
            saved.get("project_id") != project_id
            or saved.get("session_id") != session_id
            or saved.get("strategy_id") != strategy_id
            or saved.get("runtime", "python") != runtime
            or saved.get("source_sha256") != source_digest
            or saved.get("source") != source
            or saved.get("status") != visible.get("status")
            or saved.get("status") != reference.get("status")
            or any(
                reference.get(key) != saved.get(key)
                for key in (
                    "agent",
                    "source_sha256",
                    "exit_code",
                    "stdout",
                    "stderr",
                    "artifacts",
                )
            )
            or type(saved_cycle) is not int
            or not 1 <= saved_cycle <= cycle
            or not isinstance(agent, dict)
            or agent.get("role") != "investigator"
            or not isinstance(agent.get("step_id"), str)
        ):
            continue
        original = [
            item
            for item in record.get("steps", [])
            if isinstance(item, dict) and item.get("id") == agent["step_id"]
        ]
        if (
            len(original) != 1
            or original[0].get("strategy_id") != strategy_id
            or original[0].get("cycle") != saved_cycle
            or original[0].get("role") != "investigator"
            or original[0].get("status") != "completed"
            or not isinstance(original[0].get("output"), dict)
            or original[0]["output"].get(field + "_code") != source
            or visible.get("agent") != agent
            or visible.get("cycle") != saved_cycle
            or visible.get("session_id") != session_id
            or visible.get("strategy_id") != strategy_id
        ):
            continue
        # An arbitrary duplicate representation cannot claim delivery of a
        # different result under the same execution ID.
        if any(
            visible.get(key) != saved.get(key)
            for key in ("exit_code", "source_sha256", "artifacts")
        ):
            continue
        if any(
            isinstance(visible.get(key), str)
            and visible[key] != saved.get(key)
            and not (
                visible.get(key + "_truncated") is True
                and isinstance(saved.get(key), str)
                and saved[key].startswith(visible[key])
            )
            for key in ("stdout", "stderr")
        ):
            continue
        permission = execution_permissions(visible)
        status = saved["status"]
        if (
            status == "completed"
            and type(saved.get("exit_code")) is int
            and saved["exit_code"] == 0
        ):
            outcome = (
                "verification_result"
                if permission["closure_output"] or permission["closure_filenames"]
                else "budget_or_size"
            )
        elif status in ("running", "queued", "interrupted", "cancelled"):
            outcome = "uncertain_delivery"
        elif status in ("timeout", "timed_out"):
            outcome = "transient_failure"
        else:
            outcome = "unavailable"
        key = dependency_key(
            project_id, session_id, strategy_id, "verification", runtime + ":" + source_digest
        )
        row = {
            "version": VERIFICATION_VERSION,
            "request_id": key,
            "dependency_key": key,
            # Preserve original dispatch scope across project-copy identity rebasing.
            "scope_sha256": _digest([project_id, session_id, strategy_id]),
            "strategy_id": strategy_id,
            "investigator_step_id": step_id,
            "origin_step_id": agent["step_id"],
            "execution_id": saved["id"],
            "runtime": runtime,
            "source_sha256": source_digest,
            "execution_status": status,
            "dependency_outcome": outcome,
            "result_sha256": _digest(
                [
                    saved.get("exit_code"),
                    saved.get("stdout"),
                    saved.get("stderr"),
                    saved.get("artifacts"),
                ]
            ),
            "qualification": (
                "Executed bounded test result, including possible negative findings; not a proof."
                if outcome == "verification_result"
                else "Environmental or delivery limitation, not a negative scientific test."
            ),
        }
        row["condition_fingerprint"] = _verification_fingerprint(row)
        rows.append(row)
    if rows:
        context["verification_dependency_outcomes"] = rows


def valid_verification_outcome(
    record: Mapping[str, Any],
    row: Mapping[str, Any],
    *,
    strategy_id: str,
    investigator_step_id: str,
) -> bool:
    """Only validated accepted-step audit observations feed the adaptive policy."""
    if not verification_enabled(record) or row.get("version") != VERIFICATION_VERSION:
        return False
    project_id, session_id = record.get("project_id"), record.get("id")
    if (
        not isinstance(project_id, str)
        or not project_id
        or not isinstance(session_id, str)
        or not session_id
        or row.get("scope_sha256") != _digest([project_id, session_id, strategy_id])
        or row.get("strategy_id") != strategy_id
        or row.get("investigator_step_id") != investigator_step_id
        or row.get("runtime") not in ("python", "sagemath")
        or row.get("dependency_outcome")
        not in (
            "verification_result",
            "budget_or_size",
            "uncertain_delivery",
            "transient_failure",
            "unavailable",
        )
        or not all(
            isinstance(row.get(field), str) and re.fullmatch(r"[0-9a-f]{64}", row[field])
            for field in ("source_sha256", "result_sha256", "condition_fingerprint")
        )
        or not all(
            isinstance(row.get(field), str) and row[field]
            for field in ("execution_id", "origin_step_id")
        )
    ):
        return False
    origins = [
        step
        for step in record.get("steps", [])
        if isinstance(step, dict) and step.get("id") == investigator_step_id
    ]
    if len(origins) != 1:
        return False
    origin = origins[0]
    output = origin.get("output")
    if (
        origin.get("strategy_id") != strategy_id
        or origin.get("role") != "investigator"
        or origin.get("status") != "completed"
        or not isinstance(output, dict)
    ):
        return False
    field = "sage" if row["runtime"] == "sagemath" else "python"
    execution, source = output.get(field + "_execution"), output.get(field + "_code")
    if (
        not isinstance(execution, dict)
        or not isinstance(source, str)
        or hashlib.sha256(source.encode()).hexdigest() != row["source_sha256"]
        or execution.get("source_sha256") != row["source_sha256"]
        or execution.get("id") != row["execution_id"]
        or execution.get("status") != row.get("execution_status")
        or not isinstance(execution.get("agent"), dict)
        or execution["agent"].get("step_id") != row["origin_step_id"]
        or row["result_sha256"]
        != _digest(
            [
                execution.get("exit_code"),
                execution.get("stdout"),
                execution.get("stderr"),
                execution.get("artifacts"),
            ]
        )
    ):
        return False
    key = dependency_key(
        project_id,
        session_id,
        strategy_id,
        "verification",
        row["runtime"] + ":" + row["source_sha256"],
    )
    return (
        row.get("request_id") == key
        and row.get("dependency_key") == key
        and row.get("condition_fingerprint") == _verification_fingerprint(row)
        and (
            row.get("dependency_outcome") != "verification_result"
            or (
                row.get("execution_status") == "completed"
                and type(execution.get("exit_code")) is int
                and execution["exit_code"] == 0
            )
        )
    )


def accepted_verification_outcomes(
    record: Mapping[str, Any],
    step: Mapping[str, Any],
    *,
    strategy_id: str,
    investigator_step_id: str,
    decode_audit: Callable[[dict[str, Any]], None],
) -> list[dict[str, Any]]:
    """Reconcile the audit projection with the actual accepted request and result."""
    if (
        not verification_enabled(record)
        or step.get("role") != "skeptic"
        or step.get("status") != "completed"
        or step.get("strategy_id") != strategy_id
    ):
        return []
    audit = step.get("provider_input_audit")
    if (
        not isinstance(audit, dict)
        or audit.get("kind") != "exact_provider_request_body"
        or audit.get("status") != "provider_response_received"
        or not isinstance(audit.get("verification_dependency_outcomes"), list)
    ):
        return []
    # The decoder needs only the exact wire envelope, not ambient audit state.
    # Accept only immutable scalars at this boundary and never share history.
    decoded = {
        key: audit[key]
        for key in ("request_body_compressed", "request_body_sha256", "request_body_bytes")
        if key in audit
    }
    if any(type(value) not in (str, int) for value in decoded.values()):
        return []
    decode_audit(decoded)
    payload = decoded.get("request_body")
    if not isinstance(payload, dict):
        return []
    raw = payload.get("input")
    if isinstance(raw, list) and len(raw) == 1 and isinstance(raw[0], dict):
        raw = raw[0].get("content") if raw[0].get("role") == "user" else None
    if not isinstance(raw, str):
        return []
    try:
        context = json.loads(raw)
        if (
            not isinstance(context, dict)
            or context.get("investigator_step_id") != investigator_step_id
            or context.get("cycle") != step.get("cycle")
            or not isinstance(context.get("strategy"), dict)
            or context["strategy"].get("id") != strategy_id
            or payload.get("text", {}).get("format", {}).get("name") != "research_skeptic"
            or not isinstance(context.get("evidence_catalog"), dict)
            or context["evidence_catalog"] != build_catalog(context)
            or not isinstance(context.get("context_manifest"), dict)
            or context["context_manifest"].get("assembled_context_bytes") != len(raw.encode())
        ):
            return []
        rows = context.get("verification_dependency_outcomes", [])
        if (
            not isinstance(rows, list)
            or rows != audit["verification_dependency_outcomes"]
            or any(not isinstance(row, dict) for row in rows)
            or len({row.get("dependency_key") for row in rows}) != len(rows)
        ):
            return []
        # Recalculate from the actual wire's visible computation and existing
        # saved execution. A rehashed relabeling is not evidence of delivery.
        annotate_verification_outcomes(record, context)
        if rows != context.get("verification_dependency_outcomes", []):
            return []
        if not all(
            valid_verification_outcome(
                record,
                row,
                strategy_id=strategy_id,
                investigator_step_id=investigator_step_id,
            )
            for row in rows
        ):
            return []
    except (AttributeError, KeyError, TypeError, ValueError):
        return []
    return rows
