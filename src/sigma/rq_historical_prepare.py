"""Private, provider-free preparation of the initial historical calibration.

This module creates only unsigned candidates. It never registers, claims,
initializes, dispatches, authenticates a custodian, or issues consent.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import inspect
import json
import math
import os
import stat
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn
from uuid import uuid4

from sigma import chat
from sigma import research_sessions as sessions
from sigma import rq_campaign_budget as campaign
from sigma import rq_historical_input as history
from sigma import rq_historical_restore as restore
from sigma import rq_live_calibration as live
from sigma import rq_live_review as review
from sigma import rq_local_empirical as local
from sigma.model_catalog import validate_pair
from sigma.research_budget import new_ledger, reserve_before_dispatch
from sigma.rq_architecture_profiles import profiles
from sigma.rq_benchmarks import RUBRIC_VERSION, freeze
from sigma.rq_case_adjudication import freeze_case
from sigma.rq_general_case_protocol import freeze_case_protocol

Record = dict[str, Any]
VERSION = "rq-historical-prepare-v1"
STAGES = ("pre_stagnation", "blocked")
MAX_ORIGINAL_BYTES = 32 * 1024 * 1024
_ARTIFACTS = (
    "protocol",
    "cases",
    "snapshots",
    "campaign",
    "bindings",
    "custody",
    "review_plan",
    "pricing",
)


class PreparationError(ValueError):
    """Finite diagnostic only; private exception details never reach CLI output."""

    def __init__(self, stage: str, reason: str):
        super().__init__("Private historical preparation rejected")
        self.stage = stage
        self.reason = reason


@contextmanager
def _stage_gate(stage: str, reason: str) -> Iterator[None]:
    try:
        yield
    # Any private decoder/backend failure must be sanitized at this boundary.
    except PreparationError:
        raise
    except restore.HistoricalRestoreError as exc:
        raise PreparationError(stage, exc.reason) from None
    except Exception:  # noqa: BLE001
        raise PreparationError(stage, reason) from None


def _require(ok: bool) -> None:
    if not ok:
        raise ValueError("Private historical preparation rejected")


def _keys(value: Any, keys: set[str]) -> None:
    _require(isinstance(value, dict) and set(value) == keys)


def _ref(root: Path, reference: Record) -> bytes:
    _keys(reference, {"file", "sha256"})
    return local.read_artifact(root, reference["file"], reference["sha256"])


def _json_ref(root: Path, reference: Record) -> Record:
    value = local._json(_ref(root, reference))
    _require(isinstance(value, dict))
    return value


def _write_ref(root: Path, name: str, value: Record) -> Record:
    local.write_new(root, name, value)
    return {"file": name, "sha256": live._record_digest(value)}


def _original(reference: Record) -> bytes:
    _keys(reference, {"path", "sha256"})
    path = Path(reference["path"])
    _require(path.is_absolute() and path.resolve(strict=True) == path)
    _require(local._digest(reference["sha256"]))
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        _require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.geteuid()
            and info.st_nlink == 1
            and not info.st_mode & 0o077
            and 0 < info.st_size <= MAX_ORIGINAL_BYTES
        )
        raw = stream.read(MAX_ORIGINAL_BYTES + 1)
    _require(
        len(raw) <= MAX_ORIGINAL_BYTES and hashlib.sha256(raw).hexdigest() == reference["sha256"]
    )
    return raw


def _checkout(checkout: Path, expected: str) -> str:
    _require(isinstance(expected, str) and len(expected) == 40)
    head = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=checkout, text=True, stderr=subprocess.DEVNULL
    ).strip()
    _require(head == expected)
    _require(
        not subprocess.check_output(
            ["git", "status", "--porcelain"], cwd=checkout, stderr=subprocess.DEVNULL
        ).strip()
    )
    return hashlib.sha256((checkout / "uv.lock").read_bytes()).hexdigest()


@contextmanager
def _isolated_projects(root: Path, name: str) -> Iterator[Path]:
    target = root / name
    target.mkdir(mode=0o700)
    changes = {
        **profiles()["paired_control"].experiment_environment(),
        "SIGMA_PROJECTS_ROOT": str(target),
    }
    old = {key: os.environ.get(key) for key in changes}
    try:
        os.environ.update(changes)
        yield target
    finally:
        for key, value in old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _stage(root: Path, key: str, reference: Record, raw: bytes, expected: str) -> Record:
    data = _json_ref(root, reference)
    _keys(
        data,
        {
            "stage",
            "original_sha256",
            "project_id",
            "boundary_session_id",
            "boundary_session_sha256",
            "strategy_id",
            "inventory",
            "starting",
            "access",
            "source",
            "custody",
            "evaluator",
            "scientific_sidecar",
        },
    )
    _require(data["stage"] == key and data["original_sha256"] == expected)
    members = restore.decode_historical_export(raw)
    with restore.restore_gate("HISTORICAL_PROJECT_OR_SESSION_REJECTED"):
        records = restore._sessions(members)
    last = max(records.values(), key=lambda row: row["session_number"])
    identifier = data["boundary_session_id"]
    strategy = data["strategy_id"]
    _require(
        last["id"] == identifier
        and last["project_id"] == data["project_id"]
        and hashlib.sha256(members[f"research-sessions/{identifier}.json"]).hexdigest()
        == data["boundary_session_sha256"]
        and (
            last.get("strategy_id") == strategy
            or any(row["strategy_id"] == strategy for row in last.get("strategy_runs", []))
        )
    )
    inventory = _json_ref(root, data["inventory"])
    _keys(inventory, set(history.HISTORY_FIELDS))
    starting = _json_ref(root, data["starting"])
    access = _json_ref(root, data["access"])
    source = _ref(root, data["source"])
    custody = _ref(root, data["custody"])
    _require(bool(custody))
    _keys(access, {"mode", "source_sha256", *history._ACCESS_FLAGS})
    _require(
        all(access[key] is False for key in history._ACCESS_FLAGS)
        and access.get("mode") == "bounded_live"
        and hashlib.sha256(source).hexdigest() == access.get("source_sha256")
        and access["source_sha256"]
        == freeze(
            {
                "methodology": starting["research_method_sources"],
                "uploaded": starting["uploaded_project_evidence"],
            }
        )
    )
    case = None
    if data["evaluator"] is not None or data["scientific_sidecar"] is not None:
        evaluator_ref = data["evaluator"]
        sidecar_ref = data["scientific_sidecar"]
        if not isinstance(evaluator_ref, dict) or not isinstance(sidecar_ref, dict):
            raise ValueError("Incomplete evaluator references")
        evaluator = _json_ref(root, evaluator_ref)
        _keys(
            evaluator,
            {
                "version",
                "stage",
                "case_id",
                "evaluator_id",
                "objective",
                "advances",
                "scientific_sidecar_sha256",
            },
        )
        sidecar = _ref(root, sidecar_ref)
        _require(
            bool(sidecar)
            and evaluator["version"] == "rq-historical-evaluator-input-v1"
            and evaluator["stage"] == key
            and isinstance(evaluator["evaluator_id"], str)
            and evaluator["evaluator_id"] == evaluator["evaluator_id"].strip()
            and evaluator["objective"] == starting["objective"]
            and evaluator["scientific_sidecar_sha256"] == hashlib.sha256(sidecar).hexdigest()
        )
        case = freeze_case(
            {
                "version": "rq-general-case-v1",
                "case_id": evaluator["case_id"],
                "category": "onp",
                "partition": "historical_exploratory",
                "objective": starting["objective"],
                "evaluator_id": evaluator["evaluator_id"],
                "rubric": RUBRIC_VERSION,
                "advances": evaluator["advances"],
                "starting_state_sha256": freeze(starting),
                "access_sha256": freeze(access),
                "source_snapshot_sha256": hashlib.sha256(source).hexdigest(),
                "custody_commitment_sha256": hashlib.sha256(custody).hexdigest(),
            }
        )
    return {
        "data": data,
        "raw": raw,
        "original_sha256": expected,
        "inventory": inventory,
        "starting": starting,
        "access": access,
        "source": source,
        "custody": custody,
        "case": case,
    }


def _runtime(value: Record) -> None:
    _keys(
        value,
        {
            "model",
            "reasoning_effort",
            "session_settings",
            "total_output_token_limit",
            "deadline_at",
            "expected_limits",
            "pricing_reviewed_at",
            "schedule_seconds",
            "contingency_seconds",
        },
    )
    model, effort = value["model"], value["reasoning_effort"]
    validate_pair(model, effort)
    price = sessions.TOKEN_PRICES_PER_MILLION[model]
    _require(model in sessions.MODEL_OUTPUT_LIMITS)
    limits = value["expected_limits"]
    _keys(limits, set(campaign.LIMITS))
    new_ledger(**limits, strict_output_cap=True)
    _require(
        all(
            type(limits[key]) in (int, float) and math.isfinite(limits[key]) and limits[key] > 0
            for key in campaign.LIMITS[-2:]
        )
        and limits["input_price_per_million"] == max(price["input"], price["cache_write"])
        and limits["output_price_per_million"] == price["output"]
        and 0 < limits["call_limit"] <= 12
        and 0 < limits["input_token_limit"] <= 200_000
        and 0 < limits["output_tokens_per_call"] <= 4000
        and 0 < limits["total_output_token_limit"] <= 48_000
        and 0 < limits["cost_limit_usd"] <= 4
        and value["total_output_token_limit"] == limits["total_output_token_limit"]
        and isinstance(value["session_settings"], dict)
    )
    now = datetime.now(UTC)
    reviewed = datetime.fromisoformat(value["pricing_reviewed_at"])
    deadline = datetime.fromisoformat(value["deadline_at"])
    _require(
        reviewed.tzinfo is not None
        and reviewed <= now
        and deadline.utcoffset() == UTC.utcoffset(None)
        and 0 < (deadline - now).total_seconds() <= 3600
    )
    if value["schedule_seconds"] is not None:
        _schedule(value, now)


def _schedule(runtime: Record, now: datetime) -> None:
    estimates = runtime["schedule_seconds"]
    reserve = runtime["contingency_seconds"]
    _require(
        isinstance(estimates, list)
        and len(estimates) == 8
        and all(type(x) in (int, float) and math.isfinite(x) and x > 0 for x in estimates)
        and type(reserve) in (int, float)
        and math.isfinite(reserve)
        and reserve >= 0
        and sum(estimates) + reserve
        < (datetime.fromisoformat(runtime["deadline_at"]) - now).total_seconds()
    )


def _restore(raw: bytes, expected: str, destination: Path) -> Record:
    receipt = restore.restore_historical_project(raw, expected, destination)
    with restore.restore_gate("HISTORICAL_RECEIPT_REJECTED"):
        records, unavailable = sessions.read_session_snapshot(str(destination))
        _require(unavailable == 0)
        restore.verify_historical_restore(destination, receipt, receipt["sha256"], records)
    return receipt


async def _preview(stage: Record, runtime: Record, destination: Path) -> Record:
    receipt = _restore(stage["raw"], stage["original_sha256"], destination)
    # Preserve the explicit original strategy roster. Do not guess a capability
    # or substitute a single strategy for a historical multi-strategy input.
    selected = [row["id"] for row in stage["starting"]["strategies"]]
    _require(
        bool(selected)
        and len(set(selected)) == len(selected)
        and selected[0] == stage["data"]["strategy_id"]
    )
    selection: Record = {}
    if "strategy_ids" in inspect.signature(sessions.preview_bounded_arm).parameters:
        selection["strategy_ids"] = selected
    else:
        _require(len(selected) == 1)
    preview = await sessions.preview_bounded_arm(
        str(destination),
        stage["data"]["strategy_id"],
        str(uuid4()),
        receipt["project_id"],
        session_id=str(uuid4()),
        model=runtime["model"],
        reasoning_effort=runtime["reasoning_effort"],
        deadline_at=runtime["deadline_at"],
        session_settings=runtime["session_settings"],
        total_output_token_limit=runtime["total_output_token_limit"],
        historical_restore_receipt=receipt,
        expected_restore_sha256=receipt["sha256"],
        **selection,
    )
    inventory = restore._rebind(stage["inventory"], receipt["identity_mapping"])
    projection = history.freeze_history_projection(
        preview,
        access=stage["access"],
        expected_source_sha256=stage["access"]["source_sha256"],
        history_inventory=inventory,
    )
    logical = live._logical_starting(projection["starting_input"], receipt)
    if freeze(logical) != freeze(stage["starting"]):
        raise ValueError("Original logical input differs from restored preview")
    if stage["case"] is not None:
        live._verify_case_input(stage["case"], logical)
    live._verify_profile("paired_control", preview, None)
    ledger = preview["hard_budget_ledger"]
    if preview["strategy_ids"] != selected:
        raise ValueError("Preview strategy roster differs")
    if (
        preview["model"] != runtime["model"]
        or preview["reasoning_effort"] != runtime["reasoning_effort"]
        or preview["mode"] != "api_key"
        or preview["funding_source"] != "api_key"
        or preview["cloud_sponsored"] is not False
    ):
        raise ValueError("Preview model or funding differs")
    if (
        ledger["strict_output_cap"] is not True
        or ledger["calls"] != []
        or ledger.get("blocked_reason")
        or freeze({key: ledger[key] for key in campaign.LIMITS})
        != freeze(runtime["expected_limits"])
    ):
        raise ValueError("Preview ledger differs")
    # The native preview has a configured ceiling and an effective whole-minute
    # duration. Compare the absolute deadline to the configured ceiling, not a
    # potentially rounded effective duration. Both limits remain enforced by
    # the actual paired runner, and no frozen deadline is changed.
    configured = preview["configured_duration_limit_minutes"]
    remaining = (datetime.fromisoformat(preview["deadline_at"]) - datetime.now(UTC)).total_seconds()
    if (
        preview["deadline_at"] != runtime["deadline_at"]
        or not 0 < preview["duration_limit_minutes"] <= configured <= 60
        or not 0 < remaining <= configured * 60
    ):
        raise ValueError("Preview absolute deadline or duration differs")
    return {
        "preview": preview,
        "history_projection": projection,
        "history_inventory": inventory,
        "access": stage["access"],
        "restore_receipt": receipt,
        "source": stage["data"]["source"],
        "custody": stage["data"]["custody"],
    }


def _declared_producers(spec: Record) -> set[str]:
    producers = spec["producers"]
    _require(
        isinstance(producers, list)
        and bool(producers)
        and all(isinstance(x, str) and x and x == x.strip() for x in producers)
        and len(set(producers)) == len(producers)
    )
    return set(producers)


def _check_evaluator_independence(stages: Record, spec: Record) -> None:
    producers = _declared_producers(spec)
    for stage in stages.values():
        case = stage["case"]
        if case is not None:
            _require(case["evaluator_id"] not in producers)


def _review_rank(protocol: Record, row: Record) -> str:
    return freeze(
        {
            "purpose": "rq-review-presentation-v1",
            "seed": protocol["reviewer_seed"],
            "protocol_sha256": protocol["sha256"],
            "review_slot_id": row["slot_id"],
        }
    )


def _review_plan(root: Path, protocol: Record, spec: Record) -> tuple[Record, list[Record]]:
    _keys(spec, {"reviewers", "consents", "producers", "blocks", "limits"})
    reviewers = spec["reviewers"]
    _require(
        isinstance(reviewers, list)
        and len(reviewers) >= 2
        and all(isinstance(x, str) and x and x == x.strip() for x in reviewers)
        and len(set(reviewers)) == len(reviewers)
        and not set(reviewers).intersection(_declared_producers(spec))
        and isinstance(spec["consents"], dict)
        and set(spec["consents"]) == set(reviewers)
    )
    for reviewer in reviewers:
        consent = _json_ref(root, spec["consents"][reviewer])
        expected = {
            "version": "rq-historical-review-consent-v1",
            "reviewer_id": reviewer,
            "phase": "historical_calibration",
            "protocol_sha256": protocol["sha256"],
            "qualified": True,
            "independent": True,
            "prior_answer_exposure": False,
            "consents": True,
        }
        _require(freeze(consent) == freeze(expected))
    _keys(spec["limits"], set(campaign.LIMITS))
    new_ledger(**spec["limits"], strict_output_cap=True)
    _require(spec["limits"]["call_limit"] == 1)
    plan: Record = {
        "version": "rq-live-human-review-v1",
        "protocol_sha256": protocol["sha256"],
        "reviewers": reviewers,
        "slots": {},
        "provider_mode": "human_only",
    }
    blocks = spec["blocks"]
    _require(isinstance(blocks, list) and len(blocks) == 4)
    seen = set()
    allocations = []
    for block in blocks:
        _keys(block, {"case_key", "block", "primary", "secondary"})
        key = (block["case_key"], block["block"])
        _require(key not in seen and type(block["block"]) is int)
        seen.add(key)
        treatments = [row for row in protocol["slots"] if (row["case_key"], row["block"]) == key]
        _require(len(treatments) == 2 and block["primary"] in reviewers)
        for position in ("primary", "secondary"):
            reviewer = block[position]
            if position == "secondary" and reviewer is None:
                continue
            _require(reviewer in reviewers)
            for treatment in treatments:
                binding = review.review_allocation_digest(
                    protocol["sha256"], treatment["slot_id"], reviewer, position
                )
                identifier = freeze({"review_allocation": binding})
                plan["slots"][identifier] = {"binding_sha256": binding, "reviewer_id": reviewer}
                allocations.append(
                    {
                        "slot_id": identifier,
                        "kind": "review",
                        "binding_sha256": binding,
                        "limits": spec["limits"],
                    }
                )
    _require(len(allocations) == 10)
    review.validate_review_allocations(protocol, plan)
    allocations.sort(key=lambda row: _review_rank(protocol, row))
    return plan, allocations


def _summary(status: str, stages: Record, missing: list[str], **extra: Any) -> Record:
    return {
        "version": VERSION,
        "status": status,
        "stages": stages,
        "missing": missing,
        "provider_calls": 0,
        "launch_authorized": False,
        "custody_authenticated": False,
        "scientific_result_accepted": False,
        "campaign_enforcement_verified": False,
        **extra,
    }


async def prepare_historical(
    root: Path,
    checkout: Path,
    expected_checkout: str,
    originals: Record,
    *,
    action: str,
    specification: Record | None = None,
) -> Record:
    """Validate actual originals; optionally assemble all unsigned native artifacts."""
    with _stage_gate("global", "PRIVATE_ROOT_REJECTED"):
        root = local.private_root(root, checkout)
    with _stage_gate("global", "CHECKOUT_REJECTED"):
        lock_sha = _checkout(checkout, expected_checkout)
    _require(action in {"check", "prepare"})
    with _stage_gate("global", "LOCAL_TRANSPORT_OR_OPT_IN_REJECTED"):
        _require(
            not os.environ.get("OPENAI_API_KEY")
            and os.environ.get("SIGMA_RQ_BOUNDED_ARMS_ENABLED") != "1"
        )
        chat.require_local_supervisor_wire_transport()
    with _stage_gate("global", "ORIGINAL_ROSTER_REJECTED"):
        _keys(originals, set(STAGES))
        _require(len({ref["sha256"] for ref in originals.values()}) == 2)
    raw: dict[str, bytes] = {}
    status: Record = {}
    for key in STAGES:
        try:
            with _stage_gate(key, "ORIGINAL_INTEGRITY_OR_PATH_REJECTED"):
                _require(not Path(originals[key]["path"]).is_relative_to(checkout.resolve()))
                raw[key] = _original(originals[key])
        except PreparationError as exc:
            if action != "check":
                raise
            status[key] = exc.reason
    with _stage_gate("global", "EXISTING_CAMPAIGN_OR_OUTPUT_REJECTED"):
        for name in (
            "authorization.json",
            "run-spec.json",
            "campaign-journal.json",
            "campaign-journal.json.lock",
            "historical-run.lock",
            "unsigned-preparation.json",
        ):
            _require(not os.path.lexists(root / name))
    spec = _json_ref(root, specification) if specification is not None else None
    stages: Record = {}
    runtime = None
    missing: list[str] = []
    if spec is not None:
        _keys(
            spec,
            {
                "version",
                "stages",
                "runtime",
                "credential_digest",
                "custodian",
                "reviewer_seed",
                "review",
                "campaign",
            },
        )
        _require(spec["version"] == VERSION)
        _keys(spec["stages"], set(STAGES))
        runtime = spec["runtime"]
        if runtime is not None:
            _runtime(runtime)
        for key in STAGES:
            if spec["stages"][key] is not None and key in raw:
                try:
                    with _stage_gate(key, "BOUNDARY_OR_INDEPENDENT_INPUT_REJECTED"):
                        stages[key] = _stage(
                            root, key, spec["stages"][key], raw[key], originals[key]["sha256"]
                        )
                except PreparationError as exc:
                    if action != "check":
                        raise
                    status[key] = exc.reason
    for key in STAGES:
        if key not in stages:
            missing.append(key + "_independent_boundary_history_source_access_custody")
        elif stages[key]["case"] is None:
            missing.append(key + "_independent_evaluator")
    if runtime is None:
        missing.append("explicit_preview_configuration_and_reviewed_rates")
    elif runtime["schedule_seconds"] is None:
        missing.append("serial_schedule_estimates")
    for key in ("credential_digest", "custodian", "reviewer_seed", "review", "campaign"):
        if spec is None or spec[key] is None:
            missing.append(key)
    if spec is not None:
        if spec["credential_digest"] is not None:
            _require(local._digest(spec["credential_digest"]))
        if spec["custodian"] is not None:
            _require(isinstance(spec["custodian"], str) and bool(spec["custodian"].strip()))
        if spec["reviewer_seed"] is not None:
            _require(type(spec["reviewer_seed"]) is int)
    if spec is not None and isinstance(spec["review"], dict) and "producers" in spec["review"]:
        _check_evaluator_independence(stages, spec["review"])
    if action == "check" or missing:
        name = "check-projects" if action == "check" else "draft-projects"
        with (
            _stage_gate("global", "PRIVATE_RESTORE_ROOT_REJECTED"),
            _isolated_projects(root, name) as projects,
        ):
            for key in STAGES:
                if key in status:
                    continue
                try:
                    destination = projects / (key + ".json")
                    with _stage_gate(key, "RESTORE_OR_BOUNDED_INPUT_REJECTED"):
                        if runtime is not None and key in stages:
                            context = await _preview(stages[key], runtime, destination)
                            local.write_new(
                                root, name + "-" + key + "-receipt.json", context["restore_receipt"]
                            )
                            if action == "prepare":
                                local.write_new(root, name + "-" + key + "-context.json", context)
                            status[key] = "BOUNDED_INPUT_VERIFIED"
                        else:
                            receipt = _restore(raw[key], originals[key]["sha256"], destination)
                            local.write_new(root, name + "-" + key + "-receipt.json", receipt)
                            status[key] = "STRUCTURE_VERIFIED_BOUNDED_INPUT_UNVERIFIED"
                except PreparationError as exc:
                    if action != "check":
                        raise
                    status[key] = exc.reason
        verified = {"BOUNDED_INPUT_VERIFIED", "STRUCTURE_VERIFIED_BOUNDED_INPUT_UNVERIFIED"}
        if action == "check" and (
            set(status) != set(STAGES) or not set(status.values()) <= verified
        ):
            return _summary("NO_GO_REJECTED", status, missing + ["inspect_private_inputs_locally"])
        if (
            action == "prepare"
            and len(stages) == 2
            and runtime is not None
            and all(stages[key]["case"] is not None for key in STAGES)
            and spec is not None
            and type(spec["reviewer_seed"]) is int
        ):
            seed = spec["reviewer_seed"]
            assert isinstance(seed, int)
            cases = {key: stages[key]["case"] for key in STAGES}
            snapshots = {key: originals[key]["sha256"] for key in STAGES}
            protocol = freeze_case_protocol(
                "historical_calibration",
                cases,
                snapshots=snapshots,
                reviewer_seed=seed,
            )
            for key, value in (("protocol", protocol), ("cases", cases), ("snapshots", snapshots)):
                local.write_new(root, "draft-" + key + ".json", value)
        pending = ["full_unsigned_native_assembly", "operator_approval"]
        for key in ("review", "campaign"):
            if spec is not None and spec[key] is not None:
                pending.append(key + "_supplied_not_validated")
        return _summary("NO_GO_INPUTS_OR_APPROVAL_PENDING", status, missing + pending)

    assert spec is not None and runtime is not None
    credential_digest = spec["credential_digest"]
    seed = spec["reviewer_seed"]
    if not isinstance(credential_digest, str) or type(seed) is not int:
        raise ValueError("Missing frozen credential or reviewer seed")
    _check_evaluator_independence(stages, spec["review"])
    cases = {key: stages[key]["case"] for key in STAGES}
    snapshots = {key: originals[key]["sha256"] for key in STAGES}
    protocol = freeze_case_protocol(
        "historical_calibration", cases, snapshots=snapshots, reviewer_seed=seed
    )
    review_plan, review_allocations = _review_plan(root, protocol, spec["review"])
    caps = spec["campaign"]
    _keys(caps, {"total_cost_nanos", "total_calls", "total_input", "total_output"})
    _require(
        type(caps["total_cost_nanos"]) is int and 0 < caps["total_cost_nanos"] <= 40_000_000_000
    )
    review_cost = sum(
        campaign._nanos(row["limits"]["cost_limit_usd"]) for row in review_allocations
    )
    _require(review_cost <= 8_000_000_000)
    base_limits = runtime["expected_limits"]
    proposed = {
        "total_cost_nanos": 8 * campaign._nanos(base_limits["cost_limit_usd"]) + review_cost,
        "total_calls": 4 * base_limits["call_limit"]
        + 4
        + sum(row["limits"]["call_limit"] for row in review_allocations),
        "total_input": 8 * base_limits["input_token_limit"]
        + sum(row["limits"]["input_token_limit"] for row in review_allocations),
        "total_output": 4 * base_limits["total_output_token_limit"]
        + 4 * base_limits["output_tokens_per_call"]
        + sum(row["limits"]["total_output_token_limit"] for row in review_allocations),
    }
    _require(all(type(caps[key]) is int and caps[key] >= used for key, used in proposed.items()))
    for name in _ARTIFACTS:
        _require(not os.path.lexists(root / (name + ".json")))
    for slot in protocol["slots"]:
        identifier = slot["slot_id"]
        _require(not os.path.lexists(root / identifier))
        _require(not os.path.lexists(root / (identifier + "-context.json")))
    for allocation in review_allocations:
        _require(not os.path.lexists(root / allocation["slot_id"]))
    _schedule(runtime, datetime.now(UTC))
    bindings: Record = {}
    contexts: Record = {}
    treatment_allocations = []
    controls: Record = {}
    comparator_reserves = 0
    with _isolated_projects(root, "prepare-projects") as projects:
        for slot in protocol["slots"]:
            identifier = slot["slot_id"]
            stage = stages[slot["case_key"]]
            with _stage_gate(slot["case_key"], "PHYSICAL_PREVIEW_REJECTED"):
                context = await _preview(stage, runtime, projects / (identifier + ".json"))
            projection = context["history_projection"]
            receipt = context["restore_receipt"]
            binding = live.freeze_live_binding(
                slot,
                context["preview"],
                projection,
                expected_history_sha256=projection["sha256"],
                access=context["access"],
                history_inventory=context["history_inventory"],
                source_bytes=stage["source"],
                custody_bytes=stage["custody"],
                credential_digest=credential_digest,
                campaign_journal=str(root / "campaign-journal.json"),
                restore_receipt=receipt,
                expected_restore_sha256=receipt["sha256"],
            )
            match = freeze(
                {"controls": binding["controls_sha256"], "limits": binding["base_limits"]}
            )
            _require(controls.setdefault(slot["case_key"], match) == match)
            if slot["arm"] == "unaided_single_model":
                ledger = new_ledger(**binding["limits"], strict_output_cap=True)
                wire = live._unaided_wire(binding, stage["starting"])
                reserve_before_dispatch(
                    ledger,
                    call_id="offline-check",
                    request_body=wire,
                    output_token_reservation=binding["limits"]["output_tokens_per_call"],
                )
                comparator_reserves += 1
            bindings[identifier] = binding
            contexts[identifier] = context
            treatment_allocations.append(
                {
                    "slot_id": identifier,
                    "kind": "comparator" if slot["arm"] == "unaided_single_model" else "paired",
                    "binding_sha256": binding["sha256"],
                    "limits": binding["limits"],
                }
            )
    for field in (
        "project_id",
        "project_path",
        "session_id",
        "idempotency_key",
        "physical_slot_id",
        "restore_sha256",
        "preview_sha256",
    ):
        _require(len({row[field] for row in bindings.values()}) == 8)
    _require(comparator_reserves == 4)
    _require(
        sum(campaign._nanos(row["limits"]["cost_limit_usd"]) for row in treatment_allocations)
        <= 32_000_000_000
    )
    plan = campaign.freeze_campaign(treatment_allocations + review_allocations, **caps)
    custody_keys = (
        "history_projection_sha256",
        "restore_sha256",
        "source_snapshot_sha256",
        "custody_commitment_sha256",
        "starting_state_sha256",
        "access_sha256",
    )
    artifacts: Record = {
        "protocol": protocol,
        "cases": cases,
        "snapshots": snapshots,
        "campaign": plan,
        "bindings": bindings,
        "custody": {
            "version": "rq-live-custody-v1",
            "protocol_sha256": protocol["sha256"],
            "custodian": spec["custodian"],
            "slot_commitments": {
                identifier: {key: row[key] for key in custody_keys}
                for identifier, row in bindings.items()
            },
        },
        "review_plan": review_plan,
        "pricing": {
            "version": "rq-live-pricing-v1",
            "models": {
                runtime["model"]: {
                    key: runtime["expected_limits"][key] for key in campaign.LIMITS[-2:]
                }
            },
            "reviewed_at": runtime["pricing_reviewed_at"],
        },
    }
    # These are structural cross-checks, not a synthetic authorization.
    commitments = {
        "protocol_sha256": protocol["sha256"],
        "campaign_sha256": plan["sha256"],
        "custodian": spec["custodian"],
    }
    local.validate_protocol(commitments, artifacts)
    local.validate_manifest_roster(commitments, artifacts, root, credential_digest)
    _schedule(runtime, datetime.now(UTC))
    assert specification is not None
    _require(_json_ref(root, specification) == spec)
    for key in STAGES:
        _require(_original(originals[key]) == raw[key])
        # Recheck every independently retained input, not only the output hashes.
        refreshed = _stage(root, key, spec["stages"][key], raw[key], originals[key]["sha256"])
        _require(refreshed == stages[key])
    final_review, final_review_allocations = _review_plan(root, protocol, spec["review"])
    _require(final_review == review_plan and final_review_allocations == review_allocations)
    refs = {key: _write_ref(root, key + ".json", value) for key, value in artifacts.items()}
    sidecars = {
        identifier: _write_ref(root, identifier + "-context.json", context)
        for identifier, context in contexts.items()
    }
    # No usable completion marker if final serialization exhausts the deadline.
    _schedule(runtime, datetime.now(UTC))
    local.write_new(
        root,
        "unsigned-preparation.json",
        {
            "version": VERSION,
            "checkout_sha": expected_checkout,
            "lock_sha256": lock_sha,
            "protocol_sha256": protocol["sha256"],
            "campaign_sha256": plan["sha256"],
            "custodian": spec["custodian"],
            "specification": specification,
            "artifacts": refs,
            "slots": sidecars,
            "projects_root": str(root / "prepare-projects"),
            "launch_authorized": False,
        },
    )
    return _summary(
        "UNSIGNED_CANDIDATE_PREPARED",
        dict.fromkeys(STAGES, "BOUNDED_INPUT_VERIFIED"),
        [
            "authenticated_custody_and_reviewers",
            "actual_credential_verification",
            "independent_operator_authorization_and_run_spec",
            "paired_wire_and_runtime_uncertainty",
        ],
        prepared_treatments=8,
        prepared_reviews=10,
        comparator_reservations_verified=4,
    )


class _PrivateParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        self.exit(2, "Private historical preparation arguments rejected.\n")
        raise SystemExit(2)


def main(argv: list[str] | None = None) -> int:
    parser = _PrivateParser(
        description=__doc__, epilog="Operator guide: docs/evaluations/rq_historical_prepare.md"
    )
    parser.add_argument("--action", choices=("check", "prepare"), required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--checkout-sha", required=True)
    parser.add_argument("--pre-stagnation", required=True)
    parser.add_argument("--pre-sha256", required=True)
    parser.add_argument("--blocked", required=True)
    parser.add_argument("--blocked-sha256", required=True)
    parser.add_argument("--spec")
    parser.add_argument("--spec-sha256")
    args = parser.parse_args(argv)
    try:
        _require(bool(args.spec) == bool(args.spec_sha256))
        report = asyncio.run(
            prepare_historical(
                args.root,
                Path(__file__).resolve().parents[2],
                args.checkout_sha,
                {
                    "pre_stagnation": {"path": args.pre_stagnation, "sha256": args.pre_sha256},
                    "blocked": {"path": args.blocked, "sha256": args.blocked_sha256},
                },
                action=args.action,
                specification=(
                    {"file": args.spec, "sha256": args.spec_sha256} if args.spec else None
                ),
            )
        )
    except PreparationError as exc:
        report = _summary(
            "NO_GO_REJECTED", {exc.stage: exc.reason}, ["inspect_private_inputs_locally"]
        )
    # Never print private input, paths, or unexpected backend exception text.
    except (Exception, KeyboardInterrupt):  # noqa: BLE001
        report = _summary("NO_GO_REJECTED", {}, ["inspect_private_inputs_locally"])
    print(json.dumps(report, sort_keys=True))
    # Even a complete unsigned candidate is not launch-ready.
    return 0 if report["status"] == "UNSIGNED_CANDIDATE_PREPARED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
