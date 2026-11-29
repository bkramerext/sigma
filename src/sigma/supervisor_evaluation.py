"""Offline matched-arm comparisons of Supervisor settings, not a research quality scorer."""

from __future__ import annotations

import math
import re
from typing import Any

from sigma.projects import ProjectError

SETTINGS = ("model", "reasoning_effort", "steering")


def _number(value: Any) -> float | None:
    if type(value) not in (int, float):
        return None
    try:
        result = float(value)
    except OverflowError:
        return None
    return result if math.isfinite(result) and result >= 0 else None


def _verified_replay(arm: dict[str, Any], evaluator: Any) -> dict[str, Any]:
    """Bind claims to supplied frozen inputs and YELLOW's canonical saved output.

    The operator must still establish that the two saved results came from the
    declared offline executions; hashes are integrity checks, not authentication.
    """
    rq = arm.get("rq_observation")
    if not isinstance(rq, dict):
        raise ProjectError("Missing frozen independent replay observation")
    starting = rq.get("starting_state")
    fixed = rq.get("fixed_settings")
    saved = rq.get("replay_result")
    if not isinstance(starting, dict) or not isinstance(fixed, dict) or not isinstance(saved, dict):
        raise ProjectError("Non-synthetic comparisons require frozen inputs and saved replay")
    if any(key in fixed for key in SETTINGS):
        raise ProjectError(
            "Fixed controls must exclude the separately declared Supervisor settings"
        )
    if (
        evaluator.freeze(starting) != arm["starting_state_sha256"]
        or evaluator.freeze(fixed) != arm["fixed_settings_sha256"]
    ):
        raise ProjectError("Frozen comparison inputs do not match their digests")
    output = evaluator.replay_output(saved)
    if output != rq.get("output"):
        raise ProjectError("Independent review output does not match the saved replay")
    if output.get("reported_total_tokens") != arm.get("reported_tokens"):
        raise ProjectError("Reported tokens do not match canonical saved usage")
    outcome = saved.get("outcome")
    metrics = outcome.get("metrics") if isinstance(outcome, dict) else None
    economics = metrics.get("economics") if isinstance(metrics, dict) else None
    session = economics.get("session") if isinstance(economics, dict) else None
    cost_row = session.get("api_rate_equivalent_usd") if isinstance(session, dict) else None
    cost = _number(cost_row.get("total")) if isinstance(cost_row, dict) else None
    if cost != arm.get("api_rate_equivalent_usd"):
        raise ProjectError("Cost does not match canonical complete saved usage")
    return output


def _independent_dimensions(arm: dict[str, Any]) -> dict[str, Any]:
    """Consume the shared RQ rubric without using Supervisor scores or inventing scores."""
    rq = arm.get("rq_observation")
    if rq is None and arm.get("observation_kind") == "synthetic":
        # Explicitly hypothetical data can exercise the comparison contract
        # before the independent evaluator is installed. Never use it for
        # historical or controlled efficacy claims.
        return arm.get("quality_dimensions", {})
    if not isinstance(rq, dict):
        raise ProjectError("Independent RQ evidence is required for non-synthetic comparisons")
    from importlib import import_module

    try:
        evaluator = import_module("sigma.rq_benchmarks")
    except ModuleNotFoundError as exc:
        raise ProjectError("Shared independent RQ evaluator is unavailable") from exc
    output = rq.get("output")
    assessments = rq.get("assessments")
    if not isinstance(output, dict) or not isinstance(assessments, list):
        raise ProjectError("Independent RQ observation is incomplete")
    if arm.get("observation_kind") != "synthetic":
        output = _verified_replay(arm, evaluator)
    digest = evaluator.freeze(output)
    if digest != arm["independent_output_sha256"] or rq.get("reviewed_output_sha256") != digest:
        raise ProjectError("Independent assessment is not bound to the frozen arm output")
    if "reported_total_tokens" in output and (
        output["reported_total_tokens"] != arm.get("reported_tokens")
    ):
        raise ProjectError("Independent evaluation usage does not match the saved output")
    findings, evidence = output.get("finding_ids"), output.get("evidence_ids")
    if (
        not isinstance(findings, list)
        or not isinstance(evidence, list)
        or any(not isinstance(item, str) for item in findings)
        or any(not isinstance(item, str) for item in evidence)
    ):
        raise ProjectError("Independent RQ observation lacks evidence identities")
    evaluation = evaluator.evaluate(
        assessments,
        finding_ids=set(findings),
        evidence_ids=set(evidence),
        total_tokens=arm.get("reported_tokens"),
    )
    if evaluation.get("rubric") != arm.get("evaluation_protocol"):
        raise ProjectError("Independent evaluation protocol does not match the recorded arm")
    # Preserve multidimensional counts, not a composite or a rate when
    # some assessments are missing or conflicting.
    result: dict[str, Any] = {}
    for dimension, counts in evaluation["dimensions"].items():
        for label, value in counts.items():
            result[f"{dimension}:{label}"] = (
                value if evaluation["assessment_complete"] is True else None
            )
    result["unassessed_or_conflicting"] = evaluation["unassessed_or_conflicting"]
    result["material_supported_objective_contributions"] = (
        evaluation["material_supported_objective_contributions"]
        if evaluation["assessment_complete"] is True
        else None
    )
    return result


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
    for key in ("starting_state_sha256", "fixed_settings_sha256"):
        if re.fullmatch(r"[a-f0-9]{64}", baseline[key]) is None:
            raise ProjectError("Supervisor comparison requires valid frozen digests")
    if baseline["observation_kind"] not in {"synthetic", "historical", "controlled"}:
        raise ProjectError("Supervisor comparison observation kind is unknown")
    for key in SETTINGS:
        left, right = baseline.get(key), candidate.get(key)
        if not isinstance(left, str) or not isinstance(right, str) or not left or not right:
            raise ProjectError("Supervisor comparison settings are incomplete")
        if (left != right) != (key == changed_setting):
            raise ProjectError("Supervisor comparison must vary only the declared setting")
    for arm in (baseline, candidate):
        if (
            arm.get("quality_source") != "independent"
            or not isinstance(arm.get("independent_assessment_id"), str)
            or not arm["independent_assessment_id"]
            or not isinstance(arm.get("independent_output_sha256"), str)
            or re.fullmatch(r"[a-f0-9]{64}", arm["independent_output_sha256"]) is None
        ):
            raise ProjectError("Supervisor scores cannot substitute for independent evaluation")
        for key in ("reported_tokens", "received_interventions", "process_safety_violations"):
            value = arm.get(key)
            if value is not None and (type(value) is not int or value < 0):
                raise ProjectError("Supervisor comparison has invalid observed counts")
        cost = arm.get("api_rate_equivalent_usd")
        if cost is not None and _number(cost) is None:
            raise ProjectError("Supervisor comparison has invalid observed cost")
    if baseline["independent_assessment_id"] == candidate["independent_assessment_id"]:
        raise ProjectError("Supervisor arms require distinct independent assessment identities")

    def difference(left: Any, right: Any) -> dict[str, float | None]:
        a, b = _number(left), _number(right)
        return {
            "baseline": a,
            "candidate": b,
            "delta": b - a if a is not None and b is not None else None,
        }

    left_quality = _independent_dimensions(baseline)
    right_quality = _independent_dimensions(candidate)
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
        "input_binding": (
            "synthetic_asserted_test_data"
            if baseline["observation_kind"] == "synthetic"
            else "frozen_inputs_and_saved_output_verified_execution_provenance_externally_asserted"
        ),
        "causal_effect_established": False,
    }
