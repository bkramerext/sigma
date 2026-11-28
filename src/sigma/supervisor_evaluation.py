"""Offline matched-arm comparisons of Supervisor settings, not a research quality scorer."""

from __future__ import annotations

import math
from typing import Any

from sigma.projects import ProjectError

SETTINGS = ("model", "reasoning_effort", "steering")


def _number(value: Any) -> float | None:
    if type(value) not in (int, float) or not math.isfinite(value):
        return None
    return float(value)


def compare_matched_arms(
    baseline: dict[str, Any], candidate: dict[str, Any], *, changed_setting: str
) -> dict[str, Any]:
    """Compare recorded observations from a frozen case, changing exactly one setting.

    Independent assessments are supplied by an external evaluator or the shared
    RQ evaluation harness. This function neither scores research nor runs models.
    Missing usage/quality observations remain missing; no composite RQ score.
    """
    if changed_setting not in SETTINGS:
        raise ProjectError("Unknown Supervisor comparison setting")
    for key in (
        "case_id",
        "starting_state_sha256",
        "fixed_settings_sha256",
        "evaluation_protocol",
        "observation_kind",
    ):
        if (
            not isinstance(baseline.get(key), str)
            or not baseline[key]
            or baseline[key] != candidate.get(key)
        ):
            raise ProjectError("Supervisor arms do not share a frozen comparison case")
    if baseline["observation_kind"] not in {"synthetic", "historical", "controlled"}:
        raise ProjectError("Supervisor comparison observation kind is unknown")
    for key in SETTINGS:
        left, right = baseline.get(key), candidate.get(key)
        if not isinstance(left, str) or not isinstance(right, str) or not left or not right:
            raise ProjectError("Supervisor comparison settings are incomplete")
        if (left != right) != (key == changed_setting):
            raise ProjectError("Supervisor comparison must vary only the declared setting")
    for arm in (baseline, candidate):
        if arm.get("quality_source") != "independent" or not isinstance(
            arm.get("independent_assessment_id"), str
        ) or not arm["independent_assessment_id"]:
            raise ProjectError("Supervisor scores cannot substitute for independent evaluation")

    def difference(left: Any, right: Any) -> dict[str, float | None]:
        a, b = _number(left), _number(right)
        return {
            "baseline": a,
            "candidate": b,
            "delta": b - a if a is not None and b is not None else None,
        }

    left_quality = baseline.get("quality_dimensions")
    right_quality = candidate.get("quality_dimensions")
    if not isinstance(left_quality, dict) or not isinstance(right_quality, dict):
        raise ProjectError("Independent quality dimensions must be explicitly recorded")
    if any(not isinstance(key, str) for key in left_quality | right_quality):
        raise ProjectError("Independent quality dimension names must be strings")
    return {
        "case_id": baseline["case_id"],
        "starting_state_sha256": baseline["starting_state_sha256"],
        "fixed_settings_sha256": baseline["fixed_settings_sha256"],
        "evaluation_protocol": baseline["evaluation_protocol"],
        "observation_kind": baseline["observation_kind"],
        "changed_setting": changed_setting,
        "baseline_setting": baseline[changed_setting],
        "candidate_setting": candidate[changed_setting],
        "independent_assessment_ids": [
            baseline["independent_assessment_id"],
            candidate["independent_assessment_id"],
        ],
        "quality_dimensions": {
            key: difference(left_quality.get(key), right_quality.get(key))
            for key in sorted(left_quality.keys() | right_quality.keys())
        },
        "reported_tokens": difference(
            baseline.get("reported_tokens"), candidate.get("reported_tokens")
        ),
        "api_rate_equivalent_usd": difference(
            baseline.get("api_rate_equivalent_usd"), candidate.get("api_rate_equivalent_usd")
        ),
        "received_interventions": difference(
            baseline.get("received_interventions"), candidate.get("received_interventions")
        ),
        "process_safety_violations": difference(
            baseline.get("process_safety_violations"), candidate.get("process_safety_violations")
        ),
        "causal_effect_established": False,
    }
