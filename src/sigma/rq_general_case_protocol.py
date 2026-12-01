"""Pure case/order binding for bounded empirical protocols.

This module never registers, claims, or dispatches an arm. Digests are
commitments supplied by an independent custodian, not custody authentication.
The live registry owner must separately enforce actual consent and resources.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from sigma import rq_benchmarks as rq
from sigma.rq_architecture_profiles import profiles
from sigma.rq_case_adjudication import freeze_case
from sigma.rq_matched_runs import expected_verification_versions
from sigma.rq_trial_order import freeze_onp_order, freeze_trial_order

VERSION = "rq-general-case-protocol-v1"
_STAGES = ("pre_stagnation", "blocked")
_CATEGORIES = ("onp", "mathematical", "computational", "evidence-limited")
_COMMITMENTS = (
    "starting_state_sha256",
    "access_sha256",
    "source_snapshot_sha256",
    "custody_commitment_sha256",
)


def _digest(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(ch in "0123456789abcdef" for ch in value)
    )


def freeze_case_protocol(
    phase: str,
    cases: dict[str, dict[str, Any]],
    *,
    snapshots: dict[str, str] | None = None,
    reviewer_seed: int,
) -> dict[str, Any]:
    """Bind the existing predeclared order to independently frozen case criteria."""
    if phase not in ("historical_calibration", "historical_exploratory", "sealed_pilot"):
        raise ValueError("Unsupported general-case phase")
    historical = phase.startswith("historical_")
    keys = _STAGES if historical else _CATEGORIES
    if (
        not isinstance(cases, dict)
        or set(cases) != set(keys)
        or type(reviewer_seed) is not int
        or (historical and not isinstance(snapshots, dict))
        or (not historical and snapshots is not None)
    ):
        raise ValueError("Invalid case protocol inventory")
    case_ids: set[str] = set()
    case_digests: set[str] = set()
    starting_digests: set[str] = set()
    bindings = {}
    for key in keys:
        case = cases[key]
        if not isinstance(case, dict):
            raise ValueError("Invalid case definition")
        rebuilt = freeze_case({k: v for k, v in case.items() if k != "sha256"})
        if (
            rebuilt != case
            or case["category"] != ("onp" if historical else key)
            or case["partition"] != ("historical_exploratory" if historical else "sealed_candidate")
            or case["case_id"] in case_ids
            or case["sha256"] in case_digests
            or case["starting_state_sha256"] in starting_digests
        ):
            raise ValueError("Changed, reused or ineligible case")
        case_ids.add(case["case_id"])
        case_digests.add(case["sha256"])
        starting_digests.add(case["starting_state_sha256"])
        bindings[key] = {
            "case_sha256": case["sha256"],
            **{field: case[field] for field in _COMMITMENTS},
        }
    if historical:
        assert snapshots is not None
        order = freeze_onp_order(phase.removeprefix("historical_"), snapshots)
    else:
        order = freeze_trial_order("pilot", {key: cases[key]["sha256"] for key in keys})
    arm_names = {arm for block in order["blocks"] for arm in block["arms"]}
    paired_names = sorted(arm_names - {"unaided_single_model"})
    versions = expected_verification_versions(paired_names)
    slots = []
    for block in order["blocks"]:
        key = block["stage"] if historical else block["case_category"]
        for arm in block["arms"]:
            slot = {
                "phase": phase,
                "case_key": key,
                "block": block["block"],
                "arm": arm,
                "order_sha256": order["sha256"],
                **bindings[key],
                "profile_environment": (
                    profiles()[arm].experiment_environment() if arm in paired_names else None
                ),
                "verification_dependency_version": versions.get(arm),
            }
            if historical:
                slot["snapshot_sha256"] = block["snapshot_sha256"]
            slots.append({**slot, "slot_id": rq.freeze(slot)})
    body = {
        "version": VERSION,
        "phase": phase,
        "reviewer_seed": reviewer_seed,
        "order": order,
        "bindings": bindings,
        "slots": slots,
        "custody_authenticated": False,
        "production_launch_authorized": False,
        "confirmatory_eligible": False,
    }
    return {**body, "sha256": rq.freeze(body)}


def validate_case_slot(
    protocol: dict[str, Any],
    expected_protocol_sha256: str,
    *,
    phase: str,
    cases: dict[str, dict[str, Any]],
    snapshots: dict[str, str] | None,
    reviewer_seed: int,
    slot_id: str,
    observed_commitments: dict[str, str],
) -> dict[str, Any]:
    """Rebuild the whole case/phase roster and bind a single exact slot."""
    rebuilt = freeze_case_protocol(
        phase, cases, snapshots=snapshots, reviewer_seed=reviewer_seed
    )
    if rebuilt != protocol or rebuilt["sha256"] != expected_protocol_sha256:
        raise ValueError("Changed or unregistered case protocol")
    selected = [slot for slot in rebuilt["slots"] if slot["slot_id"] == slot_id]
    if len(selected) != 1:
        raise ValueError("Unknown or duplicate case slot")
    slot = selected[0]
    keys = ("case_sha256", *_COMMITMENTS)
    if observed_commitments != {key: slot[key] for key in keys}:
        raise ValueError("Observed case commitments differ from registered slot")
    return deepcopy(slot)


def validate_case_consent(
    protocol: dict[str, Any],
    expected_protocol_sha256: str,
    *,
    consent: dict[str, Any] | None,
    expected_authorization_sha256: str,
    expected_campaign_sha256: str,
) -> None:
    """Check an exact separate live declaration; not a registration or grant.

    Call validate_case_slot as well, using independently retained case inputs.
    RED owns verification of actual authorization, credential, physical slot
    and campaign claim. A supplied digest alone does not authenticate consent.
    """
    if (
        not all(
            _digest(value)
            for value in (
                expected_protocol_sha256,
                expected_authorization_sha256,
                expected_campaign_sha256,
            )
        )
        or not isinstance(protocol, dict)
        or protocol.get("version") != VERSION
        or protocol.get("sha256") != expected_protocol_sha256
        or rq.freeze({k: v for k, v in protocol.items() if k != "sha256"})
        != expected_protocol_sha256
        or consent
        != {
            "mode": "bounded_live",
            "case_protocol_sha256": expected_protocol_sha256,
            "authorization_sha256": expected_authorization_sha256,
            "campaign_sha256": expected_campaign_sha256,
        }
    ):
        raise ValueError("Missing or changed independent bounded-live declaration")
