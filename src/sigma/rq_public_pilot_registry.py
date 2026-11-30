"""Fixture-only bridge to the actual bounded registry.

Separate project identities are required by the registry. This bridge checks
explicit physical templates and logical equivalence for a public mock harness;
it never rewrites saved records or upgrades v3 matched comparison eligibility.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import timedelta
from typing import Any
from uuid import UUID

from sigma import rq_benchmarks as rq
from sigma import rq_bounded_admission as bounded
from sigma import rq_public_pilot as pilot
from sigma.projects import ProjectError
from sigma.research_method_sources import methodology_digest
from sigma.rq_architecture_profiles import profiles
from sigma.rq_matched_comparator import scientific_starting_input
from sigma.rq_matched_runs import _controls

VERSION = "rq-public-pilot-registry-bridge-v2"
PROJECTION_VERSION = "rq-logical-physical-projection-v1"


def _slot_uuid(slot: dict[str, Any]) -> str:
    # The original complete 256-bit slot ID remains bound in the bridge.
    return str(UUID(hex=slot["slot_id"][:32], version=5))


def _strict_limits(record: dict[str, Any]) -> dict[str, Any]:
    ledger = record["hard_budget_ledger"]
    if ledger.get("strict_output_cap") is not True:
        raise ValueError("Public registry fixture requires the actual strict ledger")
    keys = (
        "call_limit",
        "input_token_limit",
        "output_tokens_per_call",
        "cost_limit_usd",
        "input_price_per_million",
        "output_price_per_million",
    )
    result = {key: ledger[key] for key in keys}
    if "total_output_token_limit" in ledger:
        cap = ledger["total_output_token_limit"]
        if type(cap) is not int or cap < 1:
            raise ValueError("Invalid explicit aggregate output cap")
        result["total_output_token_limit"] = cap
    return result


def _logical_inputs(
    record: dict[str, Any], baseline: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any], dict[str, str]]:
    """Compare only declared physical ID substitutions, never edit saved inputs."""
    controls = _controls(record)
    starting = scientific_starting_input(record)
    old = baseline["strategy_snapshot"]
    new = controls["strategy_snapshot"]
    if (
        not isinstance(old, list)
        or not isinstance(new, list)
        or len(old) != len(new)
        or any(
            not isinstance(row, dict)
            or set(row) != {"id", "title", "eligibility"}
            or not isinstance(row["id"], str)
            for row in old + new
        )
        or len({row["id"] for row in old}) != len(old)
        or len({row["id"] for row in new}) != len(new)
    ):
        raise ValueError("Invalid explicit strategy identity inventory")
    mapping = {right["id"]: left["id"] for left, right in zip(old, new, strict=True)}
    try:
        controls["strategy_ids"] = [mapping[item] for item in controls["strategy_ids"]]
        for row in controls["strategy_snapshot"]:
            row["id"] = mapping[row["id"]]
        for row in controls["strategies"]:
            row["strategy_id"] = mapping[row["strategy_id"]]
        for row in starting["strategies"]:
            row["id"] = mapping[row["id"]]
    except KeyError as exc:
        raise ValueError("Unmapped strategy identity") from exc
    # Physical project/guard values are independently retained in each marker
    # and template digest, not considered equal scientific controls by v3.
    for key in ("project_id", "guard_hash", "guard_state_hash"):
        controls.pop(key)
    questions = record.get("matched_arm_initial_questions")
    expected = [
        {"strategy_id": row["strategy_id"], "question": row["current_question"]}
        for row in record["strategy_runs"]
    ]
    if questions != expected:
        raise ValueError("Missing or changed frozen initial question roster")
    controls["matched_arm_initial_questions"] = [
        {"strategy_id": mapping[row["strategy_id"]], "question": row["question"]}
        for row in expected
    ]
    return controls, starting, mapping


def _check_consent(
    consent: dict[str, Any] | None, plan_digest: str, fixture_digest: str
) -> None:
    if consent != {
        "mode": "mock_fixture_only",
        "plan_sha256": plan_digest,
        "fixture_sha256": fixture_digest,
    }:
        raise ValueError("Explicit bound mock-only fixture consent is required")


def freeze_registry_bridge(
    plan: dict[str, Any],
    expected_plan_sha256: str,
    *,
    baseline_admission: dict[str, Any],
    case: dict[str, Any],
    fixture_sha256: str,
    queued_by_slot: dict[str, dict[str, Any]],
    consent: dict[str, Any] | None,
    transport_mode: str,
) -> dict[str, Any]:
    """Freeze all four physical templates using RED's actual marker constructor.

    The harness supplies independently prepared predispatch templates; this
    function neither captures a real admission nor claims a production slot.
    """
    if transport_mode != "mock_fixture_only":
        raise ValueError("Only a mock fixture harness is supported")
    _check_consent(consent, expected_plan_sha256, fixture_sha256)
    if (
        plan != pilot.freeze_public_pilot(
            baseline_admission, case, fixture_sha256=fixture_sha256
        )
        or plan["sha256"] != expected_plan_sha256
    ):
        raise ValueError("Changed public fixture plan")
    slots = plan["slots"]
    if set(queued_by_slot) != {slot["slot_id"] for slot in slots}:
        raise ValueError("Physical template inventory must cover every slot exactly")
    common_controls, common_start, _ = _logical_inputs(baseline_admission, baseline_admission)
    limits = _strict_limits(baseline_admission)
    projection = {
        "version": PROJECTION_VERSION,
        "controls_sha256": rq.freeze(common_controls),
        "starting_input_sha256": rq.freeze(common_start),
        "strict_limits_sha256": rq.freeze(limits),
        "initial_questions_sha256": rq.freeze(common_controls["matched_arm_initial_questions"]),
        "access_sha256": plan["protocol"]["access_sha256"],
    }
    projection["sha256"] = rq.freeze(projection)
    rows = []
    used: dict[str, set[str]] = {
        key: set()
        for key in ("slot_id", "project_id", "project_path", "session_id", "idempotency_key")
    }
    for slot in slots:
        record = queued_by_slot[slot["slot_id"]]
        profiles()[slot["arm"]].verify_saved(record)
        # Existing protocol validation independently checks queued and capped
        # controls, including v3 verification marker; don't change its digest.
        registration = pilot._registration(record, case, fixture_sha256)
        controls, starting, mapping = _logical_inputs(record, baseline_admission)
        if (
            controls != common_controls
            or starting != common_start
            or registration["access"] != plan["access"]
            or registration["caps"] != plan["caps"]
            or _strict_limits(record) != limits
            or bounded.KEY in record
            or record.get("cloud_sponsored") is not False
            or record.get("funding_source") != "api_key"
        ):
            raise ValueError("Physical fixture does not match common scientific inputs and caps")
        if slot["arm"] != pilot.ARMS[0] and record.get("iteration_policy_config") != {
            "candidate_limit": 6,
            "repeat_limit": 1,
            "repeat_matching": 1,
        }:
            raise ValueError("Changed adaptive fixture thresholds")
        sources = record["research_method_sources"]
        if sources.get("sha256") != methodology_digest(sources):
            raise ValueError("Frozen actual methodology snapshot differs")
        deadline = bounded._deadline(record.get("deadline_at"))
        start = bounded._deadline(record.get("started_at"))
        if not timedelta(0) < deadline - start <= timedelta(
            minutes=plan["caps"]["duration_limit_minutes"]
        ):
            raise ValueError("Fixture deadline differs from frozen wall-time ceiling")
        template_digest = rq.freeze(record)
        physical_manifest = {
            "plan_sha256": expected_plan_sha256,
            "slot": slot,
            "registry_slot_id": _slot_uuid(slot),
            "queued_template_sha256": template_digest,
            "strategy_id_mapping": mapping,
            "strict_limits": limits,
            "logical_projection_sha256": projection["sha256"],
            "initial_questions_sha256": rq.freeze(record["matched_arm_initial_questions"]),
            "remaining_wall_seconds": (deadline - start).total_seconds(),
        }
        fields = {
            "slot_id": physical_manifest["registry_slot_id"],
            "manifest_digest": rq.freeze(physical_manifest),
            "source_digest": sources["sha256"],
            "project_id": record["project_id"],
            "project_path": record["project_path"],
            "session_id": record["id"],
            "idempotency_key": record["idempotency_key"],
            "model": record["model"],
            "reasoning_effort": record["reasoning_effort"],
            "identity_hash": record["identity_hash"],
            "mode": record["mode"],
            "funding_source": record["funding_source"],
            "deadline_at": record["deadline_at"],
            "limits": deepcopy(limits),
            "guard_state_hash": record["guard_state_hash"],
            "strategy_ids": deepcopy(record["strategy_ids"]),
            "settings_digest": rq.freeze({"settings": record["session_settings"]}),
            "controls_digest": bounded.admission_controls_digest(record),
        }
        marker = bounded.freeze_marker(fields)
        bounded.validate_record(marker, record, marker["project_path"])
        for key, seen in used.items():
            if marker[key] in seen:
                raise ValueError("Duplicate physical registry identity")
            seen.add(marker[key])
        rows.append(
            {
                "pilot_slot_id": slot["slot_id"],
                "arm": slot["arm"],
                "seed": slot["seed"],
                "registry_marker": marker,
                "queued_template_sha256": template_digest,
                "physical_manifest": physical_manifest,
                "physical_protocol_sha256": registration["protocol"]["sha256"],
                "strategy_id_mapping": mapping,
            }
        )
    body = {
        "version": VERSION,
        "plan_sha256": expected_plan_sha256,
        "fixture_sha256": fixture_sha256,
        "strict_limits": limits,
        "logical_projection": projection,
        "slots": rows,
        "production_launch_authorized": False,
        "matched_v3_comparison_eligible": False,
        "confirmatory_eligible": False,
    }
    return {**body, "sha256": rq.freeze(body)}


def validate_logical_projection(
    bridge: dict[str, Any], expected_bridge_sha256: str, **freeze_inputs: Any
) -> dict[str, Any]:
    """Rebuild from independent predispatch inputs, not terminal run outcomes.

    The caller retains the original bridge digest and must separately validate
    the claimed registry marker and accounted terminal record. This never
    confers v3 eligibility, registry authority or empirical validity.
    """
    rebuilt = freeze_registry_bridge(**freeze_inputs)
    if bridge != rebuilt or rebuilt["sha256"] != expected_bridge_sha256:
        raise ValueError("Changed independently retained physical equivalence projection")
    return deepcopy(rebuilt["logical_projection"])


def register_fixture_bridge(
    bridge: dict[str, Any],
    expected_bridge_sha256: str,
    *,
    plan: dict[str, Any],
    expected_plan_sha256: str,
    baseline_admission: dict[str, Any],
    case: dict[str, Any],
    fixture_sha256: str,
    queued_by_slot: dict[str, dict[str, Any]],
    plan_consent: dict[str, Any] | None,
    consent: dict[str, Any] | None,
    credential_digest: str,
    transport_mode: str,
) -> list[dict[str, Any]]:
    """Explicitly preregister (never claim) exact previously frozen fixture slots.

    Registry registration is one-use. A partial failure remains registered;
    do not retry with a new UUID or silently roll back registry entries.
    """
    rebuilt_bridge = freeze_registry_bridge(
        plan,
        expected_plan_sha256,
        baseline_admission=baseline_admission,
        case=case,
        fixture_sha256=fixture_sha256,
        queued_by_slot=queued_by_slot,
        consent=plan_consent,
        transport_mode=transport_mode,
    )
    if (
        transport_mode != "mock_fixture_only"
        or bridge != rebuilt_bridge
        or bridge.get("version") != VERSION
        or bridge.get("sha256") != expected_bridge_sha256
        or rq.freeze({key: value for key, value in bridge.items() if key != "sha256"})
        != expected_bridge_sha256
        or consent != {
            "mode": "mock_fixture_only",
            "bridge_sha256": expected_bridge_sha256,
            "plan_sha256": bridge["plan_sha256"],
            "fixture_sha256": bridge["fixture_sha256"],
            "credential_digest": credential_digest,
        }
    ):
        raise ValueError("Missing exact independent bridge registration consent")
    # Recheck every marker before mutating the registry; the registry itself
    # still enforces atomic one-use identity and credential fingerprint.
    markers = [bounded.validate_marker(row["registry_marker"]) for row in bridge["slots"]]
    for marker in markers:
        if bounded.registered_arm(marker["project_path"], marker["project_id"]) is not None:
            raise ProjectError("Fixture project already registered; do not recreate slots")
    for marker in markers:
        bounded.register_arm(marker, credential_digest=credential_digest)
    return deepcopy(markers)
