"""Bounded live calibration commitments, distinct from the public mock bridge.

No function in this module grants access to private data. Independent custody
and operator authorization are inputs, not conclusions inferred from hashes.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid5

import httpx

from sigma import chat, chatgpt_auth
from sigma import rq_bounded_admission as bounded
from sigma import rq_campaign_budget as campaign
from sigma import rq_general_case_protocol as general
from sigma import rq_historical_input as history
from sigma import rq_historical_restore as restoration
from sigma import rq_local_empirical as local
from sigma.projects import ProjectError
from sigma.research_budget import (
    BudgetExceeded,
    mark_unknown,
    new_ledger,
    reserve_before_dispatch,
    settle_after_response,
)
from sigma.rq_architecture_profiles import profiles
from sigma.rq_benchmarks import RUBRIC_VERSION, freeze
from sigma.rq_matched_runs import expected_verification_versions

Record = dict[str, Any]
VERSION = "rq-live-calibration-binding-v1"
_SLOT_NAMESPACE = UUID("c167a8ac-2fab-43b5-b853-5c8f59bbd845")


def _require(ok: bool, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def _digest(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def _logical_starting(starting: Record, receipt: Record) -> Record:
    """Undo only the explicitly audited scalar identity map, never prose rewrites."""
    mapping = receipt["identity_mapping"]
    inverse = {value: key for key, value in mapping.items()}
    _require(len(inverse) == len(mapping), "Ambiguous restored identities")
    # The exact map and original/restored member inventories are verified by
    # restoration.verify_historical_restore before a binding can be accepted.
    return restoration._rebind(starting, inverse)


def _profile_for(arm: str) -> str:
    name = "paired_control" if arm == "unaided_single_model" else arm
    _require(
        name in profiles() and not profiles()[name].auxiliary,
        "Unsupported live profile or unmetered auxiliary treatment",
    )
    return name


def _verify_profile(arm: str, record: Record, expected_version: str | None) -> None:
    name = _profile_for(arm)
    profile = profiles()[name]
    profile.verify_saved(record)
    _require(
        (
            "verification_dependency_version" not in record
            if expected_version is None
            else record.get("verification_dependency_version") == expected_version
        ),
        "Changed verification dependency revision",
    )
    if profile.iteration:
        config = record.get("iteration_policy_config")
        _require(
            isinstance(config, dict)
            and config.get("candidate_limit") == 6
            and config.get("repeat_limit") == 1
            and config.get("repeat_matching") == 1,
            "Changed adaptive thresholds or repeat matching revision",
        )


def _verify_case_input(case: Record, starting: Record) -> None:
    """Reject a case whose declared objective or rubric differs from actual inputs."""
    _require(
        case["objective"] == starting["objective"]
        and case["rubric"] == RUBRIC_VERSION
        and case["starting_state_sha256"] == freeze(starting),
        "Case objective, rubric or starting input differs",
    )


def _matched_controls(record: Record, restore: Record) -> str:
    """Freeze non-treatment production controls, not physical clone identities."""
    fields = (
        "backend_build_commit",
        "project_title",
        "investigation_type",
        "project_type_snapshot",
        "strategy_snapshot",
        "research_method_references",
        "research_ethos",
        "research_method_version",
        "research_context_version",
        "use_saved_project_type_settings",
        "session_settings",
        "scheduler_version",
        "cycle_limit",
        "research_round_limit",
        "turns_per_round",
        "turns_are_flat",
        "max_concurrent_sessions",
        "configured_duration_limit_minutes",
        "duration_limit_minutes",
        "iteration_contract_version",
        "research_instruction_profile",
        "agent_role_policy_version",
        "obligation_lifecycle_version",
    )
    return freeze(_logical_starting({key: record.get(key) for key in fields}, restore))


def freeze_live_binding(
    slot: Record,
    preview: Record,
    history_projection: Record,
    *,
    expected_history_sha256: str,
    access: Record,
    history_inventory: Record,
    source_bytes: bytes,
    custody_bytes: bytes,
    credential_digest: str,
    campaign_journal: str,
    restore_receipt: Record,
    expected_restore_sha256: str,
) -> Record:
    """Freeze one physical allocation BEFORE campaign and authorization digests.

    Only exact supported no-external-work inputs qualify. No ID or history
    rewriting, no mock consent, no inferred equivalence of historical exports.
    """
    phase = slot.get("phase")
    _require(
        phase
        in {
            "historical_calibration",
            "historical_exploratory",
            "sealed_calibration",
            "sealed_pilot",
            "sealed_ablation",
            "sealed_replication",
        },
        "Unsupported preregistered phase",
    )
    arm = slot["arm"]
    name = _profile_for(arm)
    profile = profiles()[name]
    version = expected_verification_versions([name])[name]
    _require(
        slot.get("profile_environment")
        == (None if arm == "unaided_single_model" else profile.experiment_environment())
        and slot.get("verification_dependency_version") == version,
        "Changed preregistered architecture profile",
    )
    _require(_digest(credential_digest), "Missing private credential commitment")
    journal_path = Path(campaign_journal)
    _require(
        journal_path.is_absolute()
        and journal_path.resolve() == journal_path
        and journal_path.name == "campaign-journal.json",
        "Canonical campaign journal required",
    )
    from sigma import research_sessions as sessions

    records, unavailable = sessions.read_session_snapshot(preview["project_path"])
    _require(unavailable == 0, "Incomplete historical snapshot")
    restoration.verify_historical_restore(
        preview["project_path"],
        restore_receipt,
        expected_restore_sha256,
        records,
    )
    if phase in {"historical_calibration", "historical_exploratory"}:
        _require(
            restore_receipt["bundle_sha256"] == slot["snapshot_sha256"],
            "Restored historical export differs from registered snapshot",
        )
    starting = history.validate_history_projection(
        preview,
        history_projection,
        expected_history_sha256,
        access=access,
        history_inventory=history_inventory,
    )
    logical_starting = _logical_starting(starting, restore_receipt)
    _require(
        access.get("mode") == "bounded_live"
        and type(source_bytes) is bytes
        and type(custody_bytes) is bytes
        and hashlib.sha256(source_bytes).hexdigest()
        == slot["source_snapshot_sha256"]
        == access.get("source_sha256")
        == freeze(
            {
                "methodology": logical_starting["research_method_sources"],
                "uploaded": logical_starting["uploaded_project_evidence"],
            }
        )
        and hashlib.sha256(custody_bytes).hexdigest() == slot["custody_commitment_sha256"]
        and freeze(logical_starting) == slot["starting_state_sha256"]
        and freeze(access) == slot["access_sha256"],
        "Actual scientific input/source/access/custody differs from frozen case",
    )
    _verify_profile(arm, preview, version)
    ledger = preview["hard_budget_ledger"]
    _require(
        preview["mode"] == "api_key"
        and preview["funding_source"] == "api_key"
        and preview["cloud_sponsored"] is False
        and ledger.get("strict_output_cap") is True
        and ledger["calls"] == [],
        "Expected unused direct API-key strict preview",
    )
    limits = {key: ledger[key] for key in campaign.LIMITS}
    base_limits = dict(limits)
    _require(
        0 < limits["call_limit"] <= 12
        and 0 < limits["input_token_limit"] <= 200_000
        and 0 < limits["output_tokens_per_call"] <= 4000
        and 0 < limits["total_output_token_limit"] <= 48_000
        and 0 < limits["cost_limit_usd"] <= 4
        and 0 < preview["duration_limit_minutes"] <= 60,
        "Calibration ceilings exceed allocated treatment scope",
    )
    deadline = datetime.fromisoformat(preview["deadline_at"])
    _require(deadline.utcoffset() == UTC.utcoffset(None), "UTC deadline required")
    if arm == "unaided_single_model":
        limits["call_limit"] = 1
        limits["total_output_token_limit"] = limits["output_tokens_per_call"]
    body = {
        "version": VERSION,
        "mode": "bounded_live",
        "phase": phase,
        "slot_id": slot["slot_id"],
        "physical_slot_id": str(uuid5(_SLOT_NAMESPACE, slot["slot_id"])),
        "arm": arm,
        "profile_environment": slot.get("profile_environment"),
        "verification_dependency_version": version,
        "project_id": preview["project_id"],
        "project_path": preview["project_path"],
        "session_id": preview["id"],
        "idempotency_key": preview["idempotency_key"],
        "controls_sha256": _matched_controls(preview, restore_receipt),
        "base_limits": base_limits,
        "case_sha256": slot["case_sha256"],
        "starting_state_sha256": slot["starting_state_sha256"],
        "source_snapshot_sha256": slot["source_snapshot_sha256"],
        "access_sha256": slot["access_sha256"],
        "custody_commitment_sha256": slot["custody_commitment_sha256"],
        "history_projection_sha256": expected_history_sha256,
        "restore_sha256": expected_restore_sha256,
        "snapshot_sha256": restore_receipt["bundle_sha256"],
        "preview_sha256": freeze(preview),
        "model": preview["model"],
        "reasoning_effort": preview["reasoning_effort"],
        "deadline_at": preview["deadline_at"],
        "credential_digest": credential_digest,
        "campaign_journal": campaign_journal,
        "limits": limits,
    }
    return {**body, "sha256": freeze(body)}


def validate_live_binding(
    binding: Record,
    expected_binding_sha256: str,
    *,
    protocol: Record,
    expected_protocol_sha256: str,
    cases: dict[str, Record],
    snapshots: dict[str, str] | None,
    reviewer_seed: int,
    preview: Record,
    history_projection: Record,
    expected_history_sha256: str,
    access: Record,
    history_inventory: Record,
    source_bytes: bytes,
    custody_bytes: bytes,
    authorization_bytes: bytes,
    expected_authorization_sha256: str,
    consent: Record,
    campaign_plan: Record,
    expected_campaign_sha256: str,
    credential_digest: str,
    campaign_journal: str,
    restore_receipt: Record,
    expected_restore_sha256: str,
) -> Record:
    """Rebuild physical/case/campaign bindings and exact local live declaration.

    Raw authorization digest must come from the independent operator/custodian,
    not from the supplied artifact itself. Local custody/checkout verification
    is a separate mandatory operator gate.
    """
    _require(
        _digest(expected_authorization_sha256)
        and hashlib.sha256(authorization_bytes).hexdigest() == expected_authorization_sha256,
        "Changed independent authorization artifact",
    )
    auth = json.loads(authorization_bytes)
    _require(
        isinstance(auth, dict)
        and set(auth)
        == {
            "version",
            "mode",
            "checkout_sha",
            "lock_sha256",
            "operator",
            "custodian",
            "approved_at",
            "credential_mode",
            "fallback",
            "retry_unknown",
            "protocol_sha256",
            "campaign_sha256",
            "artifacts",
        }
        and auth.get("version") == "rq-local-authorization-v1"
        and auth.get("mode") == "bounded_live"
        and auth.get("credential_mode") == "api_key"
        and auth.get("fallback") is False
        and auth.get("retry_unknown") is False
        and auth.get("protocol_sha256") == expected_protocol_sha256
        and auth.get("campaign_sha256") == expected_campaign_sha256
        and all(
            isinstance(auth.get(key), str) and bool(auth[key].strip())
            for key in ("operator", "custodian", "approved_at")
        ),
        "Missing exact bounded-live operator authorization",
    )
    general.validate_case_consent(
        protocol,
        expected_protocol_sha256,
        consent=consent,
        expected_authorization_sha256=expected_authorization_sha256,
        expected_campaign_sha256=expected_campaign_sha256,
    )
    observed = {
        "case_sha256": binding["case_sha256"],
        "starting_state_sha256": freeze(
            _logical_starting(
                history_projection["starting_input"],
                restore_receipt,
            )
        ),
        "access_sha256": freeze(access),
        "source_snapshot_sha256": hashlib.sha256(source_bytes).hexdigest(),
        "custody_commitment_sha256": hashlib.sha256(custody_bytes).hexdigest(),
    }
    phase = protocol["phase"]
    if phase.startswith("historical_"):
        observed["snapshot_sha256"] = restore_receipt["bundle_sha256"]
    slot = general.validate_case_slot(
        protocol,
        expected_protocol_sha256,
        phase=phase,
        cases=cases,
        snapshots=snapshots,
        reviewer_seed=reviewer_seed,
        slot_id=binding["slot_id"],
        observed_commitments=observed,
    )
    _verify_case_input(
        cases[slot["case_key"]],
        _logical_starting(history_projection["starting_input"], restore_receipt),
    )
    rebuilt = freeze_live_binding(
        slot,
        preview,
        history_projection,
        expected_history_sha256=expected_history_sha256,
        access=access,
        history_inventory=history_inventory,
        source_bytes=source_bytes,
        custody_bytes=custody_bytes,
        credential_digest=credential_digest,
        campaign_journal=campaign_journal,
        restore_receipt=restore_receipt,
        expected_restore_sha256=expected_restore_sha256,
    )
    _require(
        rebuilt == binding and rebuilt["sha256"] == expected_binding_sha256,
        "Changed or unregistered physical live binding",
    )
    rebuilt_campaign = campaign.freeze_campaign(
        campaign_plan["slots"],
        total_cost_nanos=campaign_plan["total_cost_nanos"],
        total_calls=campaign_plan["total_calls"],
        total_input=campaign_plan["total_input"],
        total_output=campaign_plan["total_output"],
    )
    _require(
        rebuilt_campaign == campaign_plan
        and campaign_plan["sha256"] == expected_campaign_sha256
        and campaign_plan["total_cost_nanos"] <= 40_000_000_000,
        "Changed or excessive initial campaign allocation",
    )
    treatment = [row for row in campaign_plan["slots"] if row["kind"] != "review"]
    expected_kinds = {
        row["slot_id"]: ("comparator" if row["arm"] == "unaided_single_model" else "paired")
        for row in protocol["slots"]
    }
    _require(
        [row["slot_id"] for row in treatment] == [row["slot_id"] for row in protocol["slots"]]
        and {row["slot_id"]: row["kind"] for row in treatment} == expected_kinds
        and sum(row["limits"]["cost_limit_usd"] for row in treatment) <= 32
        and all(row["limits"]["cost_limit_usd"] <= 4 for row in treatment)
        and sum(
            row["limits"]["cost_limit_usd"]
            for row in campaign_plan["slots"]
            if row["kind"] == "review"
        )
        <= 8,
        "Campaign roster or treatment/reviewer split changed",
    )
    rows = [row for row in treatment if row["slot_id"] == binding["slot_id"]]
    _require(
        len(rows) == 1
        and rows[0]["binding_sha256"] == expected_binding_sha256
        and rows[0]["limits"] == binding["limits"],
        "Physical binding differs from allocated slot",
    )
    _require(
        0
        < (datetime.fromisoformat(binding["deadline_at"]) - datetime.now(UTC)).total_seconds()
        <= 3600,
        "Live binding expired or exceeds absolute wall limit",
    )
    return deepcopy(rebuilt)


def marker_for_live_binding(
    binding: Record,
    preview: Record,
    *,
    expected_binding_sha256: str,
    expected_authorization_sha256: str,
) -> Record:
    """Prepare a physical marker; no registration, claim, or transport."""
    _require(
        binding.get("arm") in profiles()
        and not profiles()[binding["arm"]].auxiliary
        and binding.get("sha256") == expected_binding_sha256
        and freeze({key: value for key, value in binding.items() if key != "sha256"})
        == expected_binding_sha256
        and freeze(preview) == binding["preview_sha256"]
        and _digest(expected_authorization_sha256),
        "Unmatched live paired marker",
    )
    return bounded.marker_from_preview(
        preview,
        slot_id=binding["physical_slot_id"],
        manifest_digest=expected_authorization_sha256,
        live_binding_sha256=expected_binding_sha256,
    )


# A live marker can never be resumed by the ordinary web/API path. The
# verified, claimed operator-local context is inherited by its worker task.
_ACTIVE: ContextVar[Record | None] = ContextVar("rq_live_context", default=None)


def _private_directory(path: Path) -> None:
    info = path.stat()
    _require(
        path.is_absolute()
        and path.resolve() == path
        and stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and not info.st_mode & 0o077,
        "Owner-only canonical calibration directory required",
    )


def _write_once(path: Path, data: bytes) -> None:
    _private_directory(path.parent)
    with os.fdopen(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb"
    ) as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _record_bytes(value: Record) -> bytes:
    return json.dumps(value, sort_keys=True, allow_nan=False).encode()


def _record_digest(value: Record) -> str:
    return hashlib.sha256(_record_bytes(value)).hexdigest()


def _write_record(path: Path, value: Record) -> None:
    _write_once(path, _record_bytes(value))


def _active(marker: Record) -> Record:
    state = _ACTIVE.get()
    if (
        state is None
        or state["binding"]["sha256"] != marker.get("live_binding_sha256")
        or state["authorization_sha256"] != marker.get("manifest_digest")
        or state["binding"]["physical_slot_id"] != marker.get("slot_id")
    ):
        raise ProjectError("Live calibration requires the original verified operator context")
    return state


def require_live_context(marker: Record) -> None:
    _active(marker)


def _campaign_args(state: Record, ledger: Record) -> tuple[Path, Record, str, str, str, Record]:
    binding = state["binding"]
    return (
        state["journal"],
        state["plan"],
        state["plan_sha256"],
        binding["slot_id"],
        binding["sha256"],
        ledger,
    )


def gate_live_dispatch(record: Record, call_id: str) -> None:
    marker = record.get(bounded.KEY)
    if not isinstance(marker, dict) or "live_binding_sha256" not in marker:
        return
    state = _active(marker)
    ledger = record["hard_budget_ledger"]
    try:
        _require(not state["capture_failed"], "Prior live receipt capture failed")
        campaign.check_slot_dispatch(*_campaign_args(state, ledger), call_id=call_id)
    except Exception as exc:
        raise bounded.BoundedDispatchDenied("Live campaign dispatch denied") from exc


def capture_live_receipt(call_id: str, raw: bytes, status: int) -> None:
    """Capture exact response bytes before parsing; never substitute reserialized JSON."""
    state = _ACTIVE.get()
    if state is None:
        return
    name = hashlib.sha256(call_id.encode()).hexdigest()
    digest = hashlib.sha256(raw).hexdigest()
    binding = state["binding"]
    claim = (
        state["journal"],
        state["plan"],
        state["plan_sha256"],
        binding["slot_id"],
        binding["sha256"],
    )
    try:
        _write_once(state["directory"] / (name + ".response"), raw)
        _write_record(
            state["directory"] / (name + ".receipt.json"),
            {
                "call_id": call_id,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "http_status": status,
            },
        )
        campaign.capture_slot_receipt(
            *claim,
            call_id=call_id,
            raw=raw,
            sha256=digest,
            http_status=status,
        )
        state["receipts"].append({"call_id": call_id, "raw": raw, "sha256": digest})
        state["receipt_status"][call_id] = status
    except BaseException:
        state["capture_failed"] = True
        campaign.stop_claim(*claim)
        raise


def _validate_binding_roster(
    manifest: Record,
    artifacts: Record,
    journal: Path,
    binding: Record,
) -> None:
    """Reuse the canonical manifest verifier and add physical run invariants."""
    local.validate_manifest_roster(
        manifest, artifacts, journal.parent, binding["credential_digest"]
    )
    from sigma.rq_live_review import validate_review_allocations

    protocol = artifacts["protocol"]
    validate_review_allocations(protocol, artifacts["review_plan"])
    slots = {row["slot_id"]: row for row in protocol["slots"]}
    bindings = artifacts["bindings"]
    _require(bindings[binding["slot_id"]] == binding, "Selected physical allocation changed")
    reviewed = datetime.fromisoformat(artifacts["pricing"]["reviewed_at"])
    approved = datetime.fromisoformat(manifest["approved_at"])
    _require(reviewed <= approved <= datetime.now(UTC), "Invalid pricing review chronology")
    seen: dict[str, set[str]] = {
        key: set() for key in ("project_id", "project_path", "session_id", "idempotency_key")
    }
    case_controls: dict[str, str] = {}
    for identifier, slot in slots.items():
        row = bindings[identifier]
        _require(
            set(row) == set(binding)
            and row["version"] == VERSION
            and row["phase"] == protocol["phase"]
            and row["physical_slot_id"] == str(uuid5(_SLOT_NAMESPACE, identifier))
            and row["profile_environment"] == slot["profile_environment"]
            and row["verification_dependency_version"] == slot["verification_dependency_version"]
            and all(
                _digest(row[key])
                for key in (
                    "snapshot_sha256",
                    "preview_sha256",
                    "controls_sha256",
                )
            ),
            "Changed physical allocation or profile",
        )
        _profile_for(row["arm"])
        for key, values in seen.items():
            value = row[key]
            _require(
                isinstance(value, str) and bool(value) and value not in values,
                "Reused physical project or run identity",
            )
            values.add(value)
        limits = row["base_limits"]
        expected_limits = dict(limits)
        if row["arm"] == "unaided_single_model":
            expected_limits["call_limit"] = 1
            expected_limits["total_output_token_limit"] = limits["output_tokens_per_call"]
        _require(
            set(limits) == set(campaign.LIMITS) and row["limits"] == expected_limits,
            "Changed comparator or paired allocation",
        )
        campaign.freeze_campaign(
            [
                {
                    "slot_id": identifier,
                    "kind": "paired",
                    "binding_sha256": row["sha256"],
                    "limits": limits,
                }
            ],
            total_cost_nanos=4_000_000_000,
            total_calls=12,
            total_input=200_000,
            total_output=48_000,
        )
        _require(0 < limits["output_tokens_per_call"] <= 4000, "Exceeded per-call output ceiling")
        controls = freeze(
            {
                key: row[key]
                for key in (
                    "model",
                    "reasoning_effort",
                    "controls_sha256",
                    "base_limits",
                )
            }
        )
        _require(
            case_controls.setdefault(slot["case_key"], controls) == controls,
            "Unmatched model, effort, settings or resource ceiling across case arms",
        )


def _validate_local_manifest(binding: Record, journal: Path, validation: Record) -> None:
    """Verify actual local bytes/checkout and complete roster before any claim."""
    manifest, artifacts = local.load_authorization(
        journal.parent,
        Path(__file__).resolve().parents[2],
        "authorization.json",
        validation["expected_authorization_sha256"],
    )
    local.validate_protocol(manifest, artifacts)
    _require(
        manifest == json.loads(validation["authorization_bytes"])
        and artifacts["protocol"] == validation["protocol"]
        and artifacts["cases"] == validation["cases"]
        and artifacts["snapshots"] == validation["snapshots"]
        and artifacts["campaign"] == validation["campaign_plan"],
        "Runner inputs differ from independently retained local manifest",
    )
    _validate_binding_roster(manifest, artifacts, journal, binding)


async def _prepare_context(
    binding: Record,
    expected_binding_sha256: str,
    *,
    journal: Path,
    directory: Path,
    validation: Record,
) -> Record:
    # This path is intentionally local and explicit. The independently
    # retained authorization artifact is validated again at every new slot.
    verified = validate_live_binding(binding, expected_binding_sha256, **validation)
    _validate_local_manifest(verified, journal, validation)
    bounded.require_integrated_ports()
    chat.require_local_supervisor_wire_transport()
    _require(
        (await chatgpt_auth.preferences())["mode"] == "api_key",
        "Explicit local API-key selection required",
    )
    token = os.environ.get("OPENAI_API_KEY", "").strip()
    _require(
        bounded.credential_fingerprint(token) == verified["credential_digest"],
        "Local credential differs from frozen binding",
    )
    _private_directory(directory)
    _private_directory(journal.parent)
    # Only one named journal in the independently authorized local run root.
    # Refuse alternate journals or run directories. The CLI must validate the
    # root, authorization bytes and exact checkout before invoking this port.
    _require(
        str(journal) == binding["campaign_journal"]
        and directory.parent == journal.parent
        and journal.name == "campaign-journal.json"
        and directory.name == binding["slot_id"],
        "Changed campaign journal or slot path",
    )
    _require(not any(directory.iterdir()), "Calibration slot directory already used")
    state = {
        "binding": verified,
        "journal": journal,
        "directory": directory,
        "plan": validation["campaign_plan"],
        "plan_sha256": validation["expected_campaign_sha256"],
        "authorization_sha256": validation["expected_authorization_sha256"],
        "receipts": [],
        "receipt_status": {},
        "capture_failed": False,
        "preview": validation["preview"],
        "history_projection": validation["history_projection"],
        "history_sha256": validation["expected_history_sha256"],
        "access": validation["access"],
        "history_inventory": validation["history_inventory"],
        "restore_receipt": validation["restore_receipt"],
    }
    _write_record(directory / "binding.json", verified)
    _write_record(directory / "restore.json", state["restore_receipt"])
    _write_record(directory / "history.json", state["history_projection"])
    _write_record(directory / "history-inventory.json", state["history_inventory"])
    return state


@contextmanager
def _activate(state: Record) -> Iterator[None]:
    if _ACTIVE.get() is not None:
        raise ProjectError("Nested live calibration is not permitted")
    reset = _ACTIVE.set(state)
    try:
        yield
    finally:
        _ACTIVE.reset(reset)


def _reconcile(state: Record, ledger: Record) -> Record:
    receipts = [
        row
        for row in state["receipts"]
        if any(
            call["call_id"] == row["call_id"] and call["status"] == "settled"
            for call in ledger["calls"]
        )
    ]
    if state["capture_failed"]:
        campaign.stop_campaign(*_campaign_args(state, ledger))
    return campaign.reconcile_slot(*_campaign_args(state, ledger), receipts)


def _terminal_evidence(state: Record, files: Record) -> Record:
    binding = state["binding"]
    return {
        "slot_id": binding["slot_id"],
        "physical_slot_id": binding["physical_slot_id"],
        "binding_sha256": binding["sha256"],
        "authorization_sha256": state["authorization_sha256"],
        "campaign_sha256": state["plan_sha256"],
        "case_sha256": binding["case_sha256"],
        "files": {
            "binding.json": _record_digest(binding),
            "restore.json": _record_digest(state["restore_receipt"]),
            "history.json": _record_digest(state["history_projection"]),
            "history-inventory.json": _record_digest(state["history_inventory"]),
            **files,
        },
        "receipts": {
            row["call_id"]: {
                "sha256": row["sha256"],
                "http_status": state["receipt_status"][row["call_id"]],
            }
            for row in state["receipts"]
        },
    }


def _stop(state: Record, ledger: Record) -> None:
    campaign.stop_campaign(*_campaign_args(state, ledger))


def _unaided_wire(binding: Record, starting: Record) -> bytes:
    """One exact preregistered request; same constructor at dispatch and readback."""
    _require(
        freeze(starting) == binding["starting_state_sha256"],
        "Comparator logical scientific input changed",
    )
    payload = {
        "model": binding["model"],
        "reasoning": {"effort": binding["reasoning_effort"]},
        "max_output_tokens": binding["limits"]["output_tokens_per_call"],
        "instructions": (
            "Investigate the stated objective independently using only the supplied "
            "starting knowledge. Report evidence, valid advances, uncertainty and "
            "unresolved obligations. Do not request tools or invent external evidence."
        ),
        "input": json.dumps(starting, sort_keys=True, ensure_ascii=False, allow_nan=False),
        "store": False,
    }
    return chat.response_body(payload)


def _verify_unaided_wire(binding: Record, starting: Record, raw: bytes) -> None:
    _require(
        raw == _unaided_wire(binding, starting),
        "Changed comparator scientific input, access or resource controls",
    )


async def run_unaided_slot(
    binding: Record,
    expected_binding_sha256: str,
    *,
    journal: Path,
    directory: Path,
    validation: Record,
) -> Record:
    """One real direct Responses request; strict reservation and raw receipt.

    Only operator-local use after independent checkout/custody verification.
    Offline tests must use the existing mock HTTP transport, never change
    consent or patch a positive gate. No fallback, retry, tool or synthesis.
    """
    state = await _prepare_context(
        binding,
        expected_binding_sha256,
        journal=journal,
        directory=directory,
        validation=validation,
    )
    _require(binding["arm"] == "unaided_single_model", "Not an unaided slot")
    ledger = new_ledger(**binding["limits"], strict_output_cap=True)
    campaign.claim_slot(*_campaign_args(state, ledger))
    call_id = binding["slot_id"] + ":unaided"
    with _activate(state):
        try:
            input_data = _logical_starting(
                validation["history_projection"]["starting_input"],
                state["restore_receipt"],
            )
            _require(
                freeze(input_data) == binding["starting_state_sha256"],
                "Comparator logical scientific input changed",
            )
            wire = _unaided_wire(binding, input_data)
            reservation = reserve_before_dispatch(
                ledger,
                call_id=call_id,
                request_body=wire,
                output_token_reservation=binding["limits"]["output_tokens_per_call"],
            )
            reservation["purpose"] = "unaided_single_model"
            reservation["request_body_sha256"] = hashlib.sha256(wire).hexdigest()
            _write_once(directory / "request.json", wire)
            _write_record(directory / "reserved-ledger.json", ledger)
            dispatch_started = datetime.now(UTC)
            timeout = (
                datetime.fromisoformat(binding["deadline_at"]) - dispatch_started
            ).total_seconds()
            _require(timeout > 0, "Comparator deadline expired")
            token = os.environ.get("OPENAI_API_KEY", "").strip()
            _require(
                bounded.credential_fingerprint(token) == binding["credential_digest"],
                "Comparator credential changed",
            )
            campaign.check_slot_dispatch(*_campaign_args(state, ledger), call_id=call_id)
            async with (
                asyncio.timeout(timeout),
                httpx.AsyncClient(
                    timeout=timeout, follow_redirects=False, trust_env=False
                ) as client,
                client.stream(
                    "POST",
                    "https://api.openai.com/v1/responses",
                    headers={
                        "Authorization": "Bearer " + token,
                        "Content-Type": "application/json",
                    },
                    content=wire,
                ) as response,
            ):
                collected = bytearray()
                async for chunk in response.aiter_bytes():
                    collected.extend(chunk)
                    _require(len(collected) <= campaign.MAX_FILE, "Comparator response too large")
                raw = bytes(collected)
                capture_live_receipt(call_id, raw, response.status_code)
                _require(response.status_code == 200, "Comparator provider response not successful")
            received_at = datetime.now(UTC)
            receipt = json.loads(raw)
            usage = receipt["usage"]
            _require(
                isinstance(receipt.get("id"), str)
                and bool(receipt["id"])
                and receipt.get("model") == binding["model"]
                and type(usage["input_tokens"]) is int
                and type(usage["output_tokens"]) is int
                and usage["input_tokens"] >= 0
                and usage["output_tokens"] >= 0,
                "Comparator receipt identity/model/usage unavailable or changed",
            )
            try:
                settle_after_response(
                    ledger,
                    call_id=call_id,
                    input_tokens=usage["input_tokens"],
                    output_tokens=usage["output_tokens"],
                )
            except BudgetExceeded:
                _stop(state, ledger)
            _write_record(directory / "terminal-ledger.json", ledger)
            campaign.observe_slot_ledger(*_campaign_args(state, ledger))
            accounting = _reconcile(state, ledger)
            result = {
                "version": "rq-live-unaided-v1",
                "binding_sha256": binding["sha256"],
                "receipt_sha256": hashlib.sha256(raw).hexdigest(),
                "status": receipt.get("status"),
                "dispatch_started_at": dispatch_started.isoformat(),
                "response_received_at": received_at.isoformat(),
                "ledger": ledger,
                "accounting": accounting,
                "evidence": _terminal_evidence(
                    state,
                    {
                        "request.json": hashlib.sha256(wire).hexdigest(),
                        "terminal-ledger.json": _record_digest(ledger),
                    },
                ),
                "scientific_result_accepted": False,
            }
            _write_record(directory / "result.json", result)
            return result
        except BaseException:
            if any(
                row["call_id"] == call_id and row["status"] == "reserved" for row in ledger["calls"]
            ):
                mark_unknown(ledger, call_id=call_id)
            _stop(state, ledger)
            if not (directory / "terminal-ledger.json").exists():
                _write_record(directory / "terminal-ledger.json", ledger)
            raise


def validate_live_queued(marker: Record, record: Record) -> None:
    """Recheck the actual reconstructed scientific input before the registry claim."""
    state = _active(marker)
    _verify_profile(
        state["binding"]["arm"], record, state["binding"]["verification_dependency_version"]
    )
    actual = history.validate_history_projection(
        record,
        state["history_projection"],
        state["history_sha256"],
        access=state["access"],
        history_inventory=state["history_inventory"],
    )
    _require(
        freeze(_logical_starting(actual, state["restore_receipt"]))
        == state["binding"]["starting_state_sha256"],
        "Actual queued scientific state differs from registered case",
    )
    _require(
        _matched_controls(record, state["restore_receipt"]) == state["binding"]["controls_sha256"],
        "Actual queued non-treatment controls changed",
    )
    preview_start = datetime.fromisoformat(state["preview"]["started_at"])
    actual_start = datetime.fromisoformat(record["started_at"])
    _require(
        preview_start <= actual_start < datetime.fromisoformat(marker["deadline_at"]),
        "Actual start extended frozen deadline",
    )


def observe_saved_live_budget(record: Record) -> None:
    """Fence subsequent calls and slots immediately after durable uncertainty."""
    marker = record.get(bounded.KEY)
    if not isinstance(marker, dict) or "live_binding_sha256" not in marker:
        return
    if _ACTIVE.get() is None:
        # An interrupted claim remains held by the durable campaign journal.
        # Ordinary recovery cannot acquire a new dispatch context.
        return
    state = _active(marker)
    ledger = record["hard_budget_ledger"]
    campaign.observe_slot_ledger(*_campaign_args(state, ledger))
    if (
        state["capture_failed"]
        or ledger.get("blocked_reason")
        or ledger.get("strict_integrity_error")
        or any(row.get("status") == "unknown" for row in ledger["calls"])
    ):
        _stop(state, ledger)


def deny_live_curation(record: Record) -> None:
    marker = record.get(bounded.KEY)
    if isinstance(marker, dict) and "live_binding_sha256" in marker:
        raise bounded.BoundedDispatchDenied(
            "Bounded live profiles do not permit unmetered auxiliary calls"
        )


async def run_paired_slot(
    binding: Record,
    expected_binding_sha256: str,
    *,
    journal: Path,
    directory: Path,
    validation: Record,
    start_args: Record,
) -> Record:
    """Launch the actual registered local paired Session, never a fixture worker.

    A claim, queued capture or receipt failure leaves the allocation held.
    The one-use runner never creates a replacement slot or resumes it.
    """
    from sigma import research_sessions as sessions
    from sigma.rq_matched_runs import account_registered_arm

    _require(
        binding["arm"] in profiles() and not profiles()[binding["arm"]].auxiliary,
        "Not a supported paired treatment slot",
    )
    state = await _prepare_context(
        binding,
        expected_binding_sha256,
        journal=journal,
        directory=directory,
        validation=validation,
    )
    preview = validation["preview"]
    _require(
        all(os.environ.get(key) == value for key, value in binding["profile_environment"].items()),
        "Actual local profile environment differs from frozen treatment",
    )
    marker = marker_for_live_binding(
        binding,
        preview,
        expected_binding_sha256=expected_binding_sha256,
        expected_authorization_sha256=state["authorization_sha256"],
    )
    _require(
        set(start_args)
        <= {
            "path",
            "strategy_id",
            "idempotency_key",
            "expected_project_id",
            "expected_limits",
            "strategy_ids",
            "session_settings",
        }
        and all(
            start_args.get(key) == value
            for key, value in {
                "path": marker["project_path"],
                "idempotency_key": marker["idempotency_key"],
                "expected_project_id": marker["project_id"],
                "strategy_id": marker["strategy_ids"][0],
                "strategy_ids": marker["strategy_ids"],
                "session_settings": preview["session_settings"],
            }.items()
        ),
        "Start arguments differ from physical binding",
    )
    ledger = preview["hard_budget_ledger"]
    campaign.claim_slot(*_campaign_args(state, ledger))
    queued: Record | None = None

    def capture(record: Record) -> None:
        nonlocal queued
        if queued is not None:
            raise ProjectError("Live queued capture cannot be repeated")
        bounded.validate_saved_arm(record, marker["project_path"])
        validate_live_queued(marker, record)
        _write_record(directory / "queued.json", record)
        queued = deepcopy(record)

    with _activate(state):
        try:
            bounded.register_arm(marker, credential_digest=binding["credential_digest"])
            await sessions.start_session(
                **start_args,
                expected_binding="api_key",
                matched_arm_slot=marker["slot_id"],
                _bounded_queued_capture=capture,
                _bounded_historical_restore=(state["restore_receipt"], binding["restore_sha256"]),
            )
            if queued is None:
                raise ProjectError("Actual queued Session was not captured")
            task = sessions._tasks.get(marker["session_id"])
            if task is not None:
                await task
            terminal = sessions._read(marker["project_path"], marker["session_id"])
            ledger = terminal["hard_budget_ledger"]
            _write_record(directory / "terminal.json", terminal)
            if terminal["status"] not in {"ended", "completed", "failed", "stopped", "paused"}:
                _stop(state, ledger)
                raise ProjectError("Session did not reach a durable terminal boundary")
            if terminal["status"] in {"failed", "stopped", "paused"}:
                _stop(state, ledger)
            accounting = account_registered_arm(
                queued,
                terminal,
                expected_marker_digest=marker["admission_digest"],
            )
            allocation = _reconcile(state, ledger)
            result = {
                "version": "rq-live-paired-v1",
                "binding_sha256": binding["sha256"],
                "registered_accounting": accounting,
                "campaign_accounting": allocation,
                "evidence": _terminal_evidence(
                    state,
                    {
                        "queued.json": _record_digest(queued),
                        "terminal.json": _record_digest(terminal),
                    },
                ),
                "scientific_result_accepted": False,
            }
            _write_record(directory / "result.json", result)
            return result
        except BaseException:
            # Never release the slot, even if the worker did not start.
            # The persisted claim and any original Session remain available
            # for independent recovery/accounting; no automatic replay.
            try:
                ledger = sessions._read(marker["project_path"], marker["session_id"])[
                    "hard_budget_ledger"
                ]
            except (ProjectError, OSError, KeyError):
                pass
            _stop(state, ledger)
            raise


def _terminal_review_eligible(
    journal: Path,
    plan: Record,
    digest: str,
    slot_id: str,
    binding_sha256: str,
    ledger: Record,
    receipts: list[Record],
    accounting: Record,
    *,
    completed: bool,
) -> bool:
    """Normalize only complete, unfenced, independently reconciled actual usage."""
    if (
        not completed
        or accounting["reported_tokens"] is None
        or accounting["budget_exceeded"]
        or ledger.get("blocked_reason")
        or ledger.get("strict_integrity_error")
    ):
        return False
    verified = campaign.read_reconciled_slot(
        journal,
        plan,
        digest,
        slot_id,
        binding_sha256,
        ledger,
        receipts,
    )
    _require(verified == accounting, "Changed independently read accounting")
    return True


def _comparator_terminal_elapsed(
    result: Record, binding: Record, output: Record
) -> float | None:
    """Validate retained local chronology; incomplete or late responses have no elapsed result."""
    dispatched = datetime.fromisoformat(result["dispatch_started_at"])
    received = datetime.fromisoformat(result["response_received_at"])
    deadline = datetime.fromisoformat(binding["deadline_at"])
    _require(
        dispatched.utcoffset() == UTC.utcoffset(None)
        and received.utcoffset() == UTC.utcoffset(None)
        and dispatched <= received,
        "Invalid comparator dispatch and receipt chronology",
    )
    if output.get("status") != "completed" or received > deadline:
        return None
    return (received - dispatched).total_seconds()


def bind_terminal_live_result(
    directory: Path,
    *,
    expected_result_sha256: str,
    expected_authorization_sha256: str,
) -> Record:
    """Read a real terminal slot for local independent scientific review.

    The expected result and authorization hashes must be independently retained.
    No dispatch, new claim, settlement, scientific adjudication or public export.
    Missing/uncertain evidence is not a valid completed scientific observation.
    """
    from sigma.rq_matched_runs import account_registered_arm

    _private_directory(directory)
    journal = directory.parent / "campaign-journal.json"
    result = local._json(local.read_artifact(directory, "result.json", expected_result_sha256))
    evidence = result["evidence"]
    manifest, artifacts = local.load_authorization(
        directory.parent,
        Path(__file__).resolve().parents[2],
        "authorization.json",
        expected_authorization_sha256,
    )
    local.validate_protocol(manifest, artifacts)
    binding = artifacts["bindings"][directory.name]
    _validate_binding_roster(manifest, artifacts, journal, binding)
    _require(
        evidence["slot_id"] == directory.name == binding["slot_id"]
        and evidence["physical_slot_id"] == binding["physical_slot_id"]
        and evidence["binding_sha256"] == result["binding_sha256"] == binding["sha256"]
        and evidence["authorization_sha256"] == expected_authorization_sha256
        and evidence["campaign_sha256"] == manifest["campaign_sha256"]
        and evidence["case_sha256"] == binding["case_sha256"]
        and result["scientific_result_accepted"] is False,
        "Result identity differs from frozen allocation",
    )
    files = evidence["files"]

    def raw_file(name: str) -> bytes:
        return local.read_artifact(directory, name, files[name])

    _require(local._json(raw_file("binding.json")) == binding, "Changed saved binding")
    restore = local._json(raw_file("restore.json"))
    projection = local._json(raw_file("history.json"))
    inventory = local._json(raw_file("history-inventory.json"))
    _require(
        restore["sha256"]
        == binding["restore_sha256"]
        == freeze({key: value for key, value in restore.items() if key != "sha256"})
        and restore["bundle_sha256"] == binding["snapshot_sha256"]
        and restore["project_id"] == binding["project_id"]
        and restore["project_path"] == binding["project_path"]
        and projection["sha256"]
        == binding["history_projection_sha256"]
        == freeze({key: value for key, value in projection.items() if key != "sha256"})
        and freeze(inventory) == projection["history_inventory_sha256"]
        and freeze(projection["access"]) == binding["access_sha256"]
        and projection["source_sha256"] == binding["source_snapshot_sha256"],
        "Changed independently committed historical provenance",
    )
    starting = _logical_starting(projection["starting_input"], restore)
    _require(freeze(starting) == binding["starting_state_sha256"], "Changed logical starting state")
    slot = next(row for row in artifacts["protocol"]["slots"] if row["slot_id"] == directory.name)
    _verify_case_input(artifacts["cases"][slot["case_key"]], starting)
    common_files = {"binding.json", "restore.json", "history.json", "history-inventory.json"}
    paired = binding["arm"] != "unaided_single_model"
    comparator_elapsed_seconds: float | None = None
    if paired:
        _require(
            set(files) == common_files | {"queued.json", "terminal.json"}
            and result["version"] == "rq-live-paired-v1",
            "Invalid paired evidence files",
        )
        queued = local._json(raw_file("queued.json"))
        terminal = local._json(raw_file("terminal.json"))
        actual_starting = history.validate_history_projection(
            queued,
            projection,
            binding["history_projection_sha256"],
            access=projection["access"],
            history_inventory=inventory,
        )
        _require(
            _logical_starting(actual_starting, restore) == starting,
            "Actual paired starting input differs from frozen case",
        )
        marker = bounded.validate_saved_arm(terminal, binding["project_path"], check_deadline=False)
        _require(
            marker["slot_id"] == binding["physical_slot_id"]
            and marker["live_binding_sha256"] == binding["sha256"]
            and marker["manifest_digest"] == expected_authorization_sha256,
            "Changed actual registered live run",
        )
        _verify_profile(binding["arm"], queued, binding["verification_dependency_version"])
        _verify_profile(binding["arm"], terminal, binding["verification_dependency_version"])
        registered = account_registered_arm(
            queued, terminal, expected_marker_digest=marker["admission_digest"]
        )
        _require(registered == result["registered_accounting"], "Changed registered accounting")
        ledger = terminal["hard_budget_ledger"]
        output = terminal
        accounting = result["campaign_accounting"]
        _require(
            _matched_controls(queued, restore)
            == binding["controls_sha256"]
            == _matched_controls(terminal, restore),
            "Changed matched non-treatment controls",
        )
        completed = (
            terminal["status"] in {"ended", "completed"}
            and bool(terminal["artifacts"])
            and not registered["budget_exceeded"]
            and registered["durable_reservation_inventory_complete"] is True
        )
    else:
        _require(
            set(files) == common_files | {"request.json", "terminal-ledger.json"}
            and result["version"] == "rq-live-unaided-v1",
            "Invalid comparator evidence files",
        )
        ledger = local._json(raw_file("terminal-ledger.json"))
        _require(
            ledger == result["ledger"] and len(ledger["calls"]) == 1,
            "Changed comparator terminal ledger",
        )
        call = ledger["calls"][0]
        _verify_unaided_wire(binding, starting, raw_file("request.json"))
        _require(
            call["call_id"] == binding["slot_id"] + ":unaided"
            and call["purpose"] == "unaided_single_model"
            and hashlib.sha256(raw_file("request.json")).hexdigest() == call["request_body_sha256"],
            "Changed exact comparator request",
        )
        accounting = result["accounting"]
        output = None
        completed = False
    plan = artifacts["campaign"]
    digest = manifest["campaign_sha256"]
    # The existing campaign owner is the authoritative ledger/receipt validator;
    # read the exact claim under its lock, then reuse its canonical accounting.
    campaign._slot(plan, binding["slot_id"], binding["sha256"], ledger)
    with campaign._locked(journal):
        claim = deepcopy(campaign._read(journal, digest, plan)["claims"][binding["slot_id"]])
    _require(
        claim["terminal"] is True
        and claim["accounting"] == accounting
        and claim["binding_sha256"] == binding["sha256"],
        "Unclosed or changed campaign claim",
    )
    recorded_settlements = deepcopy(claim["settlements"])
    campaign._checkpoint(claim, ledger)
    _require(
        claim["settlements"] == recorded_settlements, "Incomplete durable settlement inventory"
    )
    _require(
        set(claim["dispatched_call_ids"]) == {row["call_id"] for row in ledger["calls"]}
        and set(evidence["receipts"]) == set(claim["captures"]),
        "Incomplete capture inventory",
    )
    receipts = []
    for call_id, info in evidence["receipts"].items():
        captured = claim["captures"][call_id]
        _require(
            info == {key: captured[key] for key in ("sha256", "http_status")},
            "Changed capture-time identity",
        )
        name = hashlib.sha256(call_id.encode()).hexdigest()
        raw = local.read_artifact(directory, name + ".response", info["sha256"])
        meta = {"call_id": call_id, **info}
        _require(
            local._json(
                local.read_artifact(directory, name + ".receipt.json", _record_digest(meta))
            )
            == meta,
            "Changed captured receipt metadata",
        )
        if any(row["call_id"] == call_id and row["status"] == "settled" for row in ledger["calls"]):
            receipts.append({"call_id": call_id, "raw": raw, "sha256": info["sha256"]})
        if not paired:
            _require(
                call_id == ledger["calls"][0]["call_id"]
                and info["sha256"] == result["receipt_sha256"],
                "Comparator receipt differs from its actual call",
            )
            output = local._json(raw)
            _require(
                output.get("model") == binding["model"]
                and output.get("status") == result["status"],
                "Comparator result differs from provider receipt",
            )
            comparator_elapsed_seconds = _comparator_terminal_elapsed(result, binding, output)
            completed = comparator_elapsed_seconds is not None
    rebuilt, identities = campaign._receipt_accounting(ledger, receipts, claim["captures"])
    _require(
        rebuilt == accounting and identities == claim["receipt_ids"],
        "Changed terminal receipt accounting",
    )
    eligible = _terminal_review_eligible(
        journal,
        plan,
        digest,
        binding["slot_id"],
        binding["sha256"],
        ledger,
        receipts,
        rebuilt,
        completed=completed,
    )
    body = {
        "version": "rq-live-terminal-review-input-v1",
        "slot_id": binding["slot_id"],
        "physical_slot_id": binding["physical_slot_id"],
        "case_sha256": binding["case_sha256"],
        "binding_sha256": binding["sha256"],
        "result_sha256": expected_result_sha256,
        "authorization_sha256": expected_authorization_sha256,
        "campaign_sha256": digest,
        "output_sha256": freeze({"output": output}),
        "accounting": rebuilt,
        "starting_state_sha256": binding["starting_state_sha256"],
        "review_eligible": eligible,
        "scientific_result_accepted": False,
        "receipt_custody_authenticated": False,
    }
    return {
        "binding": {**body, "sha256": freeze(body)},
        "private_output": output,
        "private_starting_input": starting,
        # Derived from the independently retained result digest, not an authenticated clock.
        # Keep timing outside the existing terminal binding digest and blinded packet.
        "private_comparator_elapsed_seconds": comparator_elapsed_seconds if eligible else None,
    }


def validate_live_restore_context(
    marker: Record,
    restoration_args: tuple[Record | None, str | None],
) -> None:
    state = _active(marker)
    receipt, expected = restoration_args
    if receipt != state["restore_receipt"] or expected != state["binding"]["restore_sha256"]:
        raise ProjectError("Live historical restore differs from the registered binding")
