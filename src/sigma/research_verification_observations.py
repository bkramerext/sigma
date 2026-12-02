"""Read-only verification observation adapter at the research orchestration boundary.

The policy receives validated facts, never execution or storage authority.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from typing import Any

from sigma.context_optimization import OptimizationConfig, wire_context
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


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


@dataclass(frozen=True, slots=True)
class AcceptedInvestigatorFacts:
    step_id: str
    strategy_id: str | None
    role: str | None
    status: str | None
    cycle: int | None
    # Only code and the receipt fields checked by this adapter; never whole output.
    computation_json: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.step_id, str)
            or not self.step_id
            or any(
                value is not None and not isinstance(value, str)
                for value in (self.strategy_id, self.role, self.status)
            )
            or (self.cycle is not None and type(self.cycle) is not int)
            or not isinstance(self.computation_json, str)
        ):
            raise ValueError("Invalid Investigator facts")

    def computation(self) -> dict[str, Any]:
        return json.loads(self.computation_json)


@dataclass(frozen=True, slots=True)
class VerificationFacts:
    enabled: bool
    project_id: str | None
    session_id: str | None
    strategy_id: str | None
    project_path: str | None
    investigator_step_id: str | None
    steps: tuple[AcceptedInvestigatorFacts, ...]

    def __post_init__(self) -> None:
        if (
            type(self.enabled) is not bool
            or any(
                value is not None and not isinstance(value, str)
                for value in (
                    self.project_id,
                    self.session_id,
                    self.strategy_id,
                    self.project_path,
                    self.investigator_step_id,
                )
            )
            or not isinstance(self.steps, tuple)
            or any(not isinstance(step, AcceptedInvestigatorFacts) for step in self.steps)
        ):
            raise ValueError("Invalid verification facts")

    def unique_step(self, identifier: str | None) -> AcceptedInvestigatorFacts | None:
        matches = [step for step in self.steps if step.step_id == identifier]
        return matches[0] if len(matches) == 1 else None


def verification_facts(
    record: Mapping[str, Any], strategy_id: Any, investigator_step_id: Any
) -> VerificationFacts:
    """Select the current accepted step and its referenced execution origins.

    Only this adapter sees the saved session. Receipt snapshots are immutable
    JSON of the precise fields used below, not a second authoritative ledger.
    """
    enabled = verification_enabled(record)
    step_id = _text(investigator_step_id)
    rows = record.get("steps", [])
    selected: list[AcceptedInvestigatorFacts] = []
    relevant = {step_id} if enabled and step_id else set()
    for step in rows:
        if not isinstance(step, dict) or step.get("id") != step_id or not relevant:
            continue
        output = step.get("output")
        if isinstance(output, dict):
            for field in ("python_execution", "sage_execution"):
                execution = output.get(field)
                agent = execution.get("agent") if isinstance(execution, dict) else None
                if isinstance(agent, dict) and isinstance(agent.get("step_id"), str):
                    relevant.add(agent["step_id"])
    for step in rows:
        if not isinstance(step, dict):
            continue
        identifier = step.get("id")
        if not isinstance(identifier, str) or identifier not in relevant:
            continue
        output = step.get("output")
        projected: dict[str, Any] = {}
        if isinstance(output, dict):
            for field in ("python", "sage"):
                projected[field + "_code"] = _text(output.get(field + "_code"))
                receipt = output.get(field + "_execution")
                if isinstance(receipt, dict):
                    projected[field + "_execution"] = {
                        key: receipt.get(key)
                        for key in (
                            "id",
                            "status",
                            "agent",
                            "source_sha256",
                            "exit_code",
                            "stdout",
                            "stderr",
                            "artifacts",
                        )
                    }
        cycle = step.get("cycle")
        selected.append(
            AcceptedInvestigatorFacts(
                identifier,
                _text(step.get("strategy_id")),
                _text(step.get("role")),
                _text(step.get("status")),
                cycle if type(cycle) is int else None,
                json.dumps(projected, ensure_ascii=False),
            )
        )
    return VerificationFacts(
        enabled,
        _text(record.get("project_id")),
        _text(record.get("id")),
        _text(strategy_id),
        _text(record.get("project_path")),
        step_id,
        tuple(selected),
    )


def verification_context_facts(
    record: Mapping[str, Any], context: Mapping[str, Any]
) -> VerificationFacts:
    strategy = context.get("strategy")
    strategy_id = strategy.get("id") if isinstance(strategy, dict) else record.get("strategy_id")
    return verification_facts(record, strategy_id, context.get("investigator_step_id"))


@dataclass(frozen=True, slots=True)
class AcceptedVerificationAudit:
    cycle: int
    envelope: tuple[tuple[str, str | int], ...]
    outcomes_json: str

    def __post_init__(self) -> None:
        if (
            type(self.cycle) is not int
            or not isinstance(self.envelope, tuple)
            or any(
                not isinstance(item, tuple)
                or len(item) != 2
                or not isinstance(item[0], str)
                or type(item[1]) not in (str, int)
                for item in self.envelope
            )
            or not isinstance(self.outcomes_json, str)
        ):
            raise ValueError("Invalid verification audit facts")


def accepted_verification_audit(
    step: Mapping[str, Any], strategy_id: str
) -> AcceptedVerificationAudit | None:
    """Detach a bounded wire envelope and its accepted observation inventory."""
    audit = step.get("provider_input_audit")
    cycle = step.get("cycle")
    if (
        step.get("role") != "skeptic"
        or step.get("status") != "completed"
        or step.get("strategy_id") != strategy_id
        or type(cycle) is not int
        or not isinstance(audit, dict)
        or audit.get("kind") != "exact_provider_request_body"
        or audit.get("status") != "provider_response_received"
        or not isinstance(audit.get("verification_dependency_outcomes"), list)
    ):
        return None
    envelope: list[tuple[str, str | int]] = []
    for key in ("request_body_compressed", "request_body_sha256", "request_body_bytes"):
        if key in audit:
            value = audit[key]
            if type(value) not in (str, int):
                return None
            envelope.append((key, value))
    return AcceptedVerificationAudit(
        cycle,
        tuple(envelope),
        json.dumps(audit["verification_dependency_outcomes"], ensure_ascii=False),
    )


@dataclass(frozen=True, slots=True)
class VerificationObservation:
    version: str
    request_id: str
    dependency_key: str
    scope_sha256: str
    strategy_id: str
    investigator_step_id: str
    origin_step_id: str
    execution_id: str
    runtime: str
    source_sha256: str
    execution_status: str
    dependency_outcome: str
    result_sha256: str
    qualification: str
    condition_fingerprint: str

    def as_row(self) -> dict[str, Any]:
        """Materialize a detached compatibility row at the existing policy port."""
        return asdict(self)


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


def annotate_verification_outcomes(facts: VerificationFacts, context: dict[str, Any]) -> None:
    """Observe the actual current Investigator computation, not proposed code.

    Reuse the existing saved execution and final evidence permissions. No new
    execution or peer access is granted, and no scientific truth is inferred.
    """
    if not facts.enabled:
        return
    context.pop("verification_dependency_outcomes", None)
    strategy = context.get("strategy")
    if (isinstance(strategy, dict) and strategy.get("id") != facts.strategy_id) or context.get(
        "investigator_step_id"
    ) != facts.investigator_step_id:
        return
    strategy_id = facts.strategy_id
    project_id, session_id = facts.project_id, facts.session_id
    step_id, cycle = facts.investigator_step_id, context.get("cycle")
    if (
        not isinstance(project_id, str)
        or not project_id
        or not isinstance(session_id, str)
        or not session_id
        or not isinstance(strategy_id, str)
        or not strategy_id
        or not isinstance(step_id, str)
        or not step_id
        or not isinstance(facts.project_path, str)
        or type(cycle) is not int
    ):
        return
    step = facts.unique_step(step_id)
    if (
        step is None
        or step.role != "investigator"
        or step.status != "completed"
        or step.strategy_id != strategy_id
        or step.cycle != cycle
    ):
        return
    output = step.computation()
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
            saved = get_execution(facts.project_path, visible["id"])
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
        original = facts.unique_step(agent["step_id"])
        if (
            original is None
            or original.strategy_id != strategy_id
            or original.cycle != saved_cycle
            or original.role != "investigator"
            or original.status != "completed"
            or original.computation().get(field + "_code") != source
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
    facts: VerificationFacts,
    row: Mapping[str, Any],
) -> bool:
    """Only validated accepted-step audit observations feed the adaptive policy."""
    if not facts.enabled or row.get("version") != VERIFICATION_VERSION:
        return False
    project_id, session_id = facts.project_id, facts.session_id
    strategy_id, investigator_step_id = facts.strategy_id, facts.investigator_step_id
    if (
        not isinstance(project_id, str)
        or not project_id
        or not isinstance(session_id, str)
        or not session_id
        or not isinstance(strategy_id, str)
        or not strategy_id
        or not isinstance(investigator_step_id, str)
        or not investigator_step_id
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
    origin = facts.unique_step(investigator_step_id)
    if (
        origin is None
        or origin.strategy_id != strategy_id
        or origin.role != "investigator"
        or origin.status != "completed"
    ):
        return False
    output = origin.computation()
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
    facts: VerificationFacts,
    audit: AcceptedVerificationAudit | None,
    *,
    decode_audit: Callable[[dict[str, Any]], None],
) -> tuple[VerificationObservation, ...]:
    """Reconcile accepted wire and result without borrowing mutable session state."""
    if not facts.enabled or audit is None:
        return ()
    strategy_id, investigator_step_id = facts.strategy_id, facts.investigator_step_id
    decoded: dict[str, Any] = dict(audit.envelope)
    decode_audit(decoded)
    payload = decoded.get("request_body")
    if not isinstance(payload, dict):
        return ()
    raw = payload.get("input")
    if isinstance(raw, list) and len(raw) == 1 and isinstance(raw[0], dict):
        raw = raw[0].get("content") if raw[0].get("role") == "user" else None
    if not isinstance(raw, str):
        return ()
    try:
        context = wire_context.decode_context(raw)
        canonical = json.dumps(context, ensure_ascii=False)
        # The accepted audit validates actual request bytes. Its context
        # manifest instead describes the canonical, pre-optimization JSON.
        # Independently check the representation without re-encoding it.
        config = (
            OptimizationConfig(toon=True)
            if wire_context.is_mixed(raw)
            else OptimizationConfig.for_new_session()
        )
        wire_context.verify_context(canonical, raw, config)
        if (
            not isinstance(context, dict)
            or context.get("investigator_step_id") != investigator_step_id
            or context.get("cycle") != audit.cycle
            or not isinstance(context.get("strategy"), dict)
            or context["strategy"].get("id") != strategy_id
            or payload.get("text", {}).get("format", {}).get("name") != "research_skeptic"
            or not isinstance(context.get("evidence_catalog"), dict)
            or context["evidence_catalog"] != build_catalog(context)
            or not isinstance(context.get("context_manifest"), dict)
            or context["context_manifest"].get("assembled_context_bytes")
            != len(canonical.encode("utf-8"))
        ):
            return ()
        rows = context.get("verification_dependency_outcomes", [])
        if (
            not isinstance(rows, list)
            or rows != json.loads(audit.outcomes_json)
            or any(not isinstance(row, dict) for row in rows)
            or len({row.get("dependency_key") for row in rows}) != len(rows)
        ):
            return ()
        # Recalculate from the actual wire's visible computation and existing
        # saved execution. A rehashed relabeling is not evidence of delivery.
        annotate_verification_outcomes(facts, context)
        if rows != context.get("verification_dependency_outcomes", []):
            return ()
        if not all(valid_verification_outcome(facts, row) for row in rows):
            return ()
        return tuple(VerificationObservation(**row) for row in rows)
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        return ()
