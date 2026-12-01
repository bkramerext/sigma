"""Local, durable single-session matched-arm identity and admission fence.

The registry is private local operator state, never a project export. A claim
without a saved session remains consumed after a crash. No provider calls or
scientific certification occur here.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import stat
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from sigma.projects import ProjectError, local_projects_root
from sigma.research_method_sources import methodology_digest
from sigma.rq_benchmarks import freeze


class BoundedDispatchDenied(ProjectError):
    """A bounded role was refused before starting provider transport."""


VERSION = "rq-bounded-arm-v1"
KEY = "matched_arm_admission"
_INTEGER_LIMITS = ("call_limit", "input_token_limit", "output_tokens_per_call")
_AMOUNT_LIMITS = ("cost_limit_usd", "input_price_per_million", "output_price_per_million")
_FIELDS = {
    "version",
    "slot_id",
    "manifest_digest",
    "source_digest",
    "project_id",
    "project_path",
    "session_id",
    "idempotency_key",
    "model",
    "reasoning_effort",
    "identity_hash",
    "mode",
    "funding_source",
    "deadline_at",
    "limits",
    "guard_state_hash",
    "strategy_ids",
    "settings_digest",
    "controls_digest",
    "admission_digest",
}


def _uuid(value: Any) -> bool:
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except (TypeError, ValueError, AttributeError):
        return False


def _hex(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def _amount(value: Any) -> bool:
    try:
        return type(value) in (int, float) and math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def _deadline(value: Any) -> datetime:
    try:
        if not isinstance(value, str):
            raise TypeError
        result = datetime.fromisoformat(value)
        if result.utcoffset() != UTC.utcoffset(None):
            raise ValueError
        return result
    except (TypeError, ValueError) as exc:
        raise ProjectError("Bounded arm requires an absolute UTC deadline") from exc


def _path(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise ProjectError("Bounded arm project path is invalid")
    path = Path(value)
    root = local_projects_root()
    if not path.is_absolute() or str(path.resolve()) != value or not path.is_relative_to(root):
        raise ProjectError("Bounded arm requires a canonical local project path")
    if path == root:
        raise ProjectError("Bounded arm project is unavailable")
    return value


def validate_marker(marker: Any) -> dict[str, Any]:
    """Validate structure and content identity; this alone is not admission."""
    if (
        not isinstance(marker, dict)
        or set(marker) not in (_FIELDS, _FIELDS | {"live_binding_sha256", "live_history_sha256"})
        or marker.get("version") != VERSION
    ):
        raise ProjectError("Invalid bounded arm marker")
    if not all(
        _uuid(marker[key]) for key in ("slot_id", "project_id", "session_id", "idempotency_key")
    ):
        raise ProjectError("Bounded arm identities must be canonical UUIDs")
    if not all(
        _hex(marker[key])
        for key in (
            "manifest_digest",
            "source_digest",
            "identity_hash",
            "guard_state_hash",
            "settings_digest",
            "controls_digest",
            "admission_digest",
        )
    ):
        raise ProjectError("Invalid bounded arm digest")
    if "live_binding_sha256" in marker and not all(
        _hex(marker[key]) for key in ("live_binding_sha256", "live_history_sha256")
    ):
        raise ProjectError("Invalid live calibration binding digest")
    _path(marker["project_path"])
    _deadline(marker["deadline_at"])
    if marker["mode"] != "api_key" or marker["funding_source"] != "api_key":
        raise ProjectError("Bounded arms require local API-key funding")
    if any(
        not isinstance(marker[key], str) or not marker[key] for key in ("model", "reasoning_effort")
    ):
        raise ProjectError("Invalid bounded arm model or effort")
    strategies = marker["strategy_ids"]
    if (
        not isinstance(strategies, list)
        or not strategies
        or not all(_uuid(item) for item in strategies)
        or len(set(strategies)) != len(strategies)
    ):
        raise ProjectError("Invalid bounded arm strategy roster")
    limits = marker["limits"]
    required = set(_INTEGER_LIMITS) | set(_AMOUNT_LIMITS)
    if (
        not isinstance(limits, dict)
        or not required <= set(limits)
        or set(limits) - required - {"total_output_token_limit"}
    ):
        raise ProjectError("Invalid bounded arm limits")
    integer_limits: list[str] = list(_INTEGER_LIMITS)
    if "total_output_token_limit" in limits:
        integer_limits.append("total_output_token_limit")
    if any(type(limits[key]) is not int or limits[key] <= 0 for key in integer_limits):
        raise ProjectError("Bounded arm token and call caps must be positive integers")
    if not all(_amount(limits[key]) for key in _AMOUNT_LIMITS) or limits["cost_limit_usd"] <= 0:
        raise ProjectError("Bounded arm rates and cost cap are invalid")
    body = {key: value for key, value in marker.items() if key != "admission_digest"}
    if freeze(body) != marker["admission_digest"]:
        raise ProjectError("Bounded arm marker digest differs")
    return deepcopy(marker)


def freeze_marker(fields: dict[str, Any]) -> dict[str, Any]:
    """Construct a marker from independently frozen operator input, not a run."""
    if "admission_digest" in fields:
        raise ProjectError("Bounded arm marker already has a digest")
    body = {**fields, "version": VERSION}
    return validate_marker({**body, "admission_digest": freeze(body)})


@contextmanager
def _locked_registry(*, create: bool = False) -> Iterator[Path | None]:
    root = local_projects_root()
    directory = root / ".rq-bounded-arms"
    if create:
        directory.mkdir(mode=0o700, exist_ok=True)
        root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(root_fd)
        finally:
            os.close(root_fd)
    if not directory.exists() and not directory.is_symlink():
        yield None
        return
    if (
        directory.is_symlink()
        or not directory.is_dir()
        or directory.stat().st_uid != os.geteuid()
        or directory.stat().st_mode & 0o077
    ):
        raise ProjectError("Bounded arm registry is not private local storage")
    fd = os.open(directory / "lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ProjectError("Bounded arm registry lock is invalid")
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield directory
    finally:
        os.close(fd)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate registry field")
        result[key] = value
    return result


def _read_entry(path: Path) -> dict[str, Any]:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "r", encoding="utf-8") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or info.st_mode & 0o077
                or info.st_size > 128_000
            ):
                raise ValueError("Invalid registry file")
            entry = json.load(stream, object_pairs_hook=_unique_object)
        if (
            not isinstance(entry, dict)
            or set(entry) != {"marker", "claimed", "credential_digest"}
            or not _hex(entry["credential_digest"])
            or type(entry["claimed"]) is not bool
        ):
            raise ValueError
        marker = validate_marker(entry["marker"])
        if path.name != marker["slot_id"] + ".json":
            raise ValueError
        return {**entry, "marker": marker}
    except (OSError, TypeError, ValueError) as exc:
        raise ProjectError("Bounded arm registry entry is unreadable") from exc


def _entries(directory: Path) -> list[dict[str, Any]]:
    return [_read_entry(path) for path in sorted(directory.glob("*.json"))]


def _write_entry(directory: Path, entry: dict[str, Any]) -> None:
    target = directory / (entry["marker"]["slot_id"] + ".json")
    fd, name = tempfile.mkstemp(dir=directory, prefix=".pending-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(entry, stream, sort_keys=True, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, target)
        directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        Path(name).unlink(missing_ok=True)


def credential_fingerprint(token: str) -> str:
    """Private registry binding; never persist the bearer credential."""
    if not isinstance(token, str) or not token:
        raise ProjectError("Bounded arm requires an explicit API-key credential")
    return hashlib.sha256(("rq-bounded-arm-credential-v1:" + token).encode()).hexdigest()


def register_arm(marker: dict[str, Any], *, credential_digest: str) -> None:
    """Explicit local administrator registration before session admission.

    One project identity and canonical path per arm; no overwrite or reset.
    """
    marker = validate_marker(marker)
    _require_live_context(marker)
    if _deadline(marker["deadline_at"]) <= datetime.now(UTC):
        raise ProjectError("Bounded arm deadline has expired")
    if not _hex(credential_digest) or not Path(marker["project_path"]).exists():
        raise ProjectError("Bounded arm private credential or project is unavailable")
    with _locked_registry(create=True) as directory:
        if directory is None:
            raise ProjectError("Bounded arm registry unavailable")
        for entry in _entries(directory):
            previous = entry["marker"]
            if any(
                previous[key] == marker[key]
                for key in (
                    "slot_id",
                    "project_id",
                    "project_path",
                    "session_id",
                    "idempotency_key",
                )
            ):
                raise ProjectError("Bounded arm slot or project is already registered")
        _write_entry(
            directory,
            {"marker": marker, "claimed": False, "credential_digest": credential_digest},
        )


def registered_arm(path: str, project_id: str) -> dict[str, Any] | None:
    """Find a local registration by either identity or canonical project path."""
    with _locked_registry() as directory:
        if directory is None:
            return None
        for entry in _entries(directory):
            marker = entry["marker"]
            if marker["project_id"] == project_id or marker["project_path"] == path:
                if marker["project_id"] != project_id or marker["project_path"] != path:
                    raise ProjectError("Bounded arm project was relocated or rekeyed")
                return marker
    return None


def claim_arm(marker: dict[str, Any]) -> None:
    """Consume an exact registered slot durably before any external dispatch."""
    marker = validate_marker(marker)
    _require_live_context(marker)
    if _deadline(marker["deadline_at"]) <= datetime.now(UTC):
        raise ProjectError("Bounded arm deadline has expired")
    with _locked_registry() as directory:
        if directory is None:
            raise ProjectError("Bounded arm registry unavailable")
        target = directory / (marker["slot_id"] + ".json")
        entry = _read_entry(target)
        if entry["marker"] != marker or entry["claimed"]:
            raise ProjectError("Bounded arm slot is changed or already consumed")
        _write_entry(directory, {**entry, "claimed": True})


def admission_controls_digest(record: dict[str, Any]) -> str:
    """Frozen scientific input and policy, excluding mutable run outcomes."""
    fields = (
        "problem",
        "desired_outcomes",
        "matched_arm_initial_questions",
        "backend_build_commit",
        "research_method_references",
        "use_saved_project_type_settings",
        "research_ethos",
        "research_method_version",
        "research_context_version",
        "investigation_type",
        "project_type_snapshot",
        "strategy_snapshot",
        "session_settings",
        "scheduler_version",
        "cycle_limit",
        "research_round_limit",
        "turns_per_round",
        "turns_are_flat",
        "max_concurrent_sessions",
        "configured_duration_limit_minutes",
        "duration_limit_minutes",
        "research_method_sources",
        "prior_session_findings",
        "prior_session_obligations",
        "prior_session_failures",
        "approved_continuations",
        "iteration_contract_version",
        "iteration_policy_version",
        "iteration_policy_config",
        "obligation_attention",
        "targeted_context_version",
        "adaptive_schedule_version",
        "verification_dependency_version",
        "research_instruction_profile",
        "agent_role_policy_version",
        "obligation_lifecycle_version",
    )
    return freeze(
        {
            **{key: record.get(key) for key in fields},
            "strategies": [
                {key: row.get(key) for key in ("strategy_id", "strategy_title", "strategy_text")}
                for row in record.get("strategy_runs", [])
            ],
        }
    )


def live_history_controls_digest(record: dict[str, Any]) -> str:
    """Bind complete history extraction and original question provenance for live arms."""
    return freeze(
        {
            **{
                key: record.get(key)
                for key in (
                    "prior_session_findings_omitted",
                    "prior_session_findings_omitted_source_ids",
                    "prior_session_obligations_omitted",
                    "prior_session_obligation_omitted_ids",
                    "prior_session_obligation_omitted_by_strategy",
                    "prior_session_obligation_omitted_ids_by_strategy",
                    "prior_session_failures_omitted",
                    "prior_session_failure_omitted_attempt_ids",
                    "initial_question_source",
                )
            },
            "strategy_question_sources": [
                {
                    "strategy_id": row.get("strategy_id"),
                    "source": row.get("initial_question_source"),
                }
                for row in record.get("strategy_runs", [])
            ],
        }
    )


def validate_credential(
    marker: dict[str, Any], token: str, identity: str, *, require_claim: bool = True
) -> None:
    """Check actual transport credential against the independently frozen private slot."""
    if hashlib.sha256(identity.encode()).hexdigest() != marker["identity_hash"]:
        raise ProjectError("Bounded arm credential identity changed")
    with _locked_registry() as directory:
        if directory is None:
            raise ProjectError("Bounded arm registry unavailable")
        entry = _read_entry(directory / (marker["slot_id"] + ".json"))
        if (
            entry["marker"] != marker
            or (require_claim and not entry["claimed"])
            or entry["credential_digest"] != credential_fingerprint(token)
        ):
            raise ProjectError("Bounded arm private credential changed")


def validate_record(marker: dict[str, Any], record: dict[str, Any], path: str) -> None:
    """Check frozen saved identity, funding, source and authoritative caps."""
    for field in (
        "project_id",
        "project_path",
        "idempotency_key",
        "model",
        "reasoning_effort",
        "identity_hash",
        "mode",
        "funding_source",
        "deadline_at",
        "guard_state_hash",
        "strategy_ids",
    ):
        if record.get(field) != marker[field]:
            raise ProjectError("Bounded arm saved identity or configuration changed")
    if path != marker["project_path"] or record.get("id") != marker["session_id"]:
        raise ProjectError("Bounded arm saved session was relocated or rekeyed")
    if (
        record.get("cloud_sponsored") is not False
        or record.get("scheduler_version") != 2
        or not record.get("strategy_runs")
        or record.get("imported_via_bundle") is True
        or record.get("uploaded_project_evidence")
        or record.get("supplied_evidence_compilation")
        or record.get("interventions")
        or record.get("model_change_history")
        or freeze({"settings": record.get("session_settings")}) != marker["settings_digest"]
        or admission_controls_digest(record) != marker["controls_digest"]
    ):
        raise ProjectError("Bounded arm saved execution policy changed")
    if "live_history_sha256" in marker and (
        live_history_controls_digest(record) != marker["live_history_sha256"]
    ):
        raise ProjectError("Bounded live history or question provenance changed")
    questions = record.get("matched_arm_initial_questions")
    runs = record.get("strategy_runs")
    if (
        not isinstance(questions, list)
        or not isinstance(runs, list)
        or any(not isinstance(row, dict) for row in questions + runs)
        or [row.get("strategy_id") for row in questions] != marker["strategy_ids"]
        or [row.get("strategy_id") for row in runs] != marker["strategy_ids"]
        or any(
            set(row) != {"strategy_id", "question"}
            or not isinstance(row.get("question"), str)
            or not row["question"].strip()
            for row in questions
        )
        or any(
            question["question"] != run.get("current_question")
            and not any(
                isinstance(step, dict)
                and step.get("strategy_id") == run["strategy_id"]
                and step.get("role") in {"investigator", "skeptic"}
                and step.get("attempt_status") != "not_dispatched"
                for step in record.get("steps", [])
            )
            for question, run in zip(questions, runs, strict=True)
        )
    ):
        raise ProjectError("Bounded arm initial question or strategy roster changed")
    sources = record.get("research_method_sources")
    if (
        not isinstance(sources, dict)
        or sources.get("sha256") != marker["source_digest"]
        or methodology_digest(sources) != marker["source_digest"]
    ):
        raise ProjectError("Bounded arm frozen source snapshot changed")
    ledger = record.get("hard_budget_ledger")
    limits = marker["limits"]
    if (
        not isinstance(ledger, dict)
        or ledger.get("version") != 1
        or ledger.get("strict_output_cap") is not True
        or any(
            type(ledger.get(key)) is not type(value) or ledger.get(key) != value
            for key, value in limits.items()
        )
        or ("total_output_token_limit" in ledger) != ("total_output_token_limit" in limits)
        or record.get("call_limit") != limits["call_limit"]
        or record.get("output_token_limit") != limits["output_tokens_per_call"]
        or record.get("maximum_input_tokens_per_session") != limits["input_token_limit"]
        or record.get("maximum_estimated_cost_usd") != limits["cost_limit_usd"]
    ):
        raise ProjectError("Bounded arm authoritative hard budget changed")


def validate_saved_arm(
    record: dict[str, Any], path: str, *, check_deadline: bool = True
) -> dict[str, Any]:
    """Positive validation at resume and dispatch, not a permission from a key."""
    marker = validate_marker(record.get(KEY))
    if check_deadline:
        _require_live_context(marker)
    with _locked_registry() as directory:
        if directory is None:
            raise ProjectError("Bounded arm registry unavailable")
        entry = _read_entry(directory / (marker["slot_id"] + ".json"))
        if entry["marker"] != marker or not entry["claimed"]:
            raise ProjectError("Bounded arm claim is absent or changed")
    validate_record(marker, record, path)
    if check_deadline and record["hard_budget_ledger"].get("strict_integrity_error"):
        raise ProjectError("Bounded arm has a permanent budget integrity failure")
    if check_deadline and _deadline(marker["deadline_at"]) <= datetime.now(UTC):
        raise ProjectError("Bounded arm deadline has expired")
    return marker


def validate_execution_record(record: dict[str, Any], path: str | None) -> dict[str, Any] | None:
    """Fence stripped markers on registered local projects as well as marked records."""
    if KEY in record:
        if not isinstance(path, str):
            raise ProjectError("Bounded arm path is missing")
        return validate_saved_arm(record, path)
    ledger = record.get("hard_budget_ledger")
    if "matched_arm_initial_questions" in record or (
        isinstance(ledger, dict) and ledger.get("strict_output_cap") is True
    ):
        raise ProjectError("Bounded arm execution metadata requires its saved marker")
    try:
        local_projects_root()
    except ProjectError:
        # Ordinary non-local deployments have no local registry. A marked
        # record takes the strict path above and can never use this fallback.
        return None
    project_id = record.get("project_id")
    if not isinstance(path, str) or not isinstance(project_id, str):
        return None
    if registered_arm(path, project_id) is not None:
        raise ProjectError("A registered bounded arm cannot execute without its saved marker")
    return None


def start_registration(path: str, project_id: str, slot: str | None) -> dict[str, Any] | None:
    """Do not allow a registered project to take the ordinary admission path."""
    try:
        local_projects_root()
    except ProjectError:
        if slot is not None:
            raise
        return None
    marker = registered_arm(path, project_id)
    if marker is None and slot is None:
        return None
    if marker is None or marker["slot_id"] != slot:
        raise ProjectError("Explicit registered bounded arm slot is required")
    _require_live_context(marker)
    return marker


def _require_live_context(marker: dict[str, Any]) -> None:
    if "live_binding_sha256" in marker:
        from sigma.rq_live_calibration import require_live_context

        require_live_context(marker)


def require_integrated_ports() -> None:
    """Require explicit local opt-in; ordinary installs never enable bounded arms."""
    if os.environ.get("SIGMA_RQ_BOUNDED_ARMS_ENABLED") != "1":
        raise ProjectError("Bounded arm activation is not enabled")


def strict_budget_options(marker: dict[str, Any]) -> dict[str, Any]:
    return {
        "strict_output_cap": True,
        **(
            {"total_output_token_limit": marker["limits"]["total_output_token_limit"]}
            if "total_output_token_limit" in marker["limits"]
            else {}
        ),
    }


def validate_wire_reservation(
    record: dict[str, Any],
    call_id: str | None,
    wire: bytes,
    output_cap: int,
    *,
    purpose: str = "role",
) -> None:
    """Require the exact durable reservation before a bounded role request."""
    ledger = record.get("hard_budget_ledger")
    if (
        not isinstance(ledger, dict)
        or ledger.get("strict_output_cap") is not True
        or not isinstance(ledger.get("calls"), list)
        or any(not isinstance(row, dict) for row in ledger["calls"])
    ):
        raise BoundedDispatchDenied("Bounded role ledger is missing or invalid")
    calls = [item for item in ledger["calls"] if item.get("call_id") == call_id]
    if (
        ledger.get("blocked_reason")
        or ledger.get("strict_integrity_error")
        or not isinstance(call_id, str)
        or len(calls) != 1
        or calls[0].get("status") != "reserved"
        or calls[0].get("purpose") != purpose
        or calls[0].get("request_body_bytes") != len(wire)
        or type(output_cap) is not int
        or output_cap <= 0
        or type(ledger.get("output_tokens_per_call")) is not int
        or output_cap > ledger["output_tokens_per_call"]
        or calls[0].get("output_token_reservation") != output_cap
        or calls[0].get("request_body_sha256") != hashlib.sha256(wire).hexdigest()
    ):
        raise BoundedDispatchDenied("Bounded role wire does not have an exact active reservation")


def marker_from_preview(
    record: dict[str, Any],
    *,
    slot_id: str,
    manifest_digest: str,
    live_binding_sha256: str | None = None,
) -> dict[str, Any]:
    """Freeze a reviewed, provider-free production preview for a distinct slot.

    This helper does not register or claim anything. The caller must retain
    the independently reviewed manifest and use the actual local registry.
    """
    ledger = record.get("hard_budget_ledger")
    if (
        record.get("status") != "queued"
        or record.get("calls_used") != 0
        or record.get("steps") != []
        or record.get("artifacts") != []
        or KEY in record
        or not isinstance(ledger, dict)
        or ledger.get("calls") != []
        or ledger.get("strict_output_cap") is not True
    ):
        raise ProjectError("Expected an unused bounded production preview")
    limits = {key: ledger[key] for key in (*_INTEGER_LIMITS, *_AMOUNT_LIMITS)}
    if "total_output_token_limit" in ledger:
        limits["total_output_token_limit"] = ledger["total_output_token_limit"]
    marker = freeze_marker(
        {
            **{
                key: record[key]
                for key in (
                    "project_id",
                    "project_path",
                    "idempotency_key",
                    "model",
                    "reasoning_effort",
                    "identity_hash",
                    "mode",
                    "funding_source",
                    "deadline_at",
                    "guard_state_hash",
                    "strategy_ids",
                )
            },
            "session_id": record["id"],
            "slot_id": slot_id,
            "manifest_digest": manifest_digest,
            **(
                {
                    "live_binding_sha256": live_binding_sha256,
                    "live_history_sha256": live_history_controls_digest(record),
                }
                if live_binding_sha256 is not None
                else {}
            ),
            "source_digest": record["research_method_sources"]["sha256"],
            "settings_digest": freeze({"settings": record["session_settings"]}),
            "controls_digest": admission_controls_digest(record),
            "limits": limits,
        }
    )
    validate_record(marker, record, record["project_path"])
    return marker
