"""Offline recorded independent sampling, never a product agent or provider client.

The local evaluator supplies a preregistered shared scientific input and
recorded samples. Receipt identifiers and usage are attestations from that
evaluator, not authentication or actual live trial evidence.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from sigma import rq_benchmarks as rq
from sigma.research_budget import new_ledger, reserve_before_dispatch, settle_after_response, totals
from sigma.rq_matched_runs import _controls, _require_queued, freeze_protocol

VERSION = "rq-offline-comparator-v1"


def scientific_starting_input(admission: dict[str, Any]) -> dict[str, Any]:
    """Canonical full frozen scientific input, excluding treatment and answer history."""
    _require_queued(admission)
    _controls(admission)
    return deepcopy(
        {
            "objective": admission["problem"],
            "desired_outcomes": admission.get("desired_outcomes"),
            "research_method_sources": admission["research_method_sources"],
            "uploaded_project_evidence": admission.get("uploaded_project_evidence", []),
            "prior_findings": admission["prior_session_findings"],
            "prior_obligations": admission["prior_session_obligations"],
            "prior_failures": admission["prior_session_failures"],
            "strategies": [
                {
                    "id": row["strategy_id"],
                    "title": row["strategy_title"],
                    "approach": row["strategy_text"],
                    "initial_question": row["current_question"],
                }
                for row in admission["strategy_runs"]
            ],
        }
    )


def freeze_comparator(
    protocol: dict[str, Any],
    expected_protocol_sha256: str,
    admission: dict[str, Any],
    *,
    kind: str,
    sample_count: int,
    starting_input: dict[str, Any],
) -> dict[str, Any]:
    """Predeclare an isolated replay comparator sharing product-run controls."""
    controls = _controls(admission)
    rebuilt = freeze_protocol(
        admission,
        case_sha256=protocol["case_sha256"],
        starting_state_sha256=protocol["starting_state_sha256"],
        access_sha256=protocol["access_sha256"],
        arms=list(protocol["arms"]),
        seeds=protocol["seeds"],
        reviewer_seed=protocol["reviewer_seed"],
        version=protocol["version"],
    )
    if (
        protocol.get("sha256") != expected_protocol_sha256
        or rebuilt != protocol
        or kind not in ("unaided_single_model", "independent_sampling")
        or type(sample_count) is not int
        or not 1 <= sample_count <= controls["hard_budget"]["call_limit"]
        or (kind == "unaided_single_model" and sample_count != 1)
        or (kind == "independent_sampling" and sample_count < 2)
        or not isinstance(starting_input, dict)
        or starting_input != scientific_starting_input(admission)
    ):
        raise ValueError("Invalid or unmatched offline comparator")
    body = {
        "version": VERSION,
        "protocol_sha256": expected_protocol_sha256,
        "kind": kind,
        "sample_count": sample_count,
        "input_sha256": rq.freeze(starting_input),
        "model": admission["model"],
        "effort": admission["reasoning_effort"],
        "hard_budget": deepcopy(controls["hard_budget"]),
        "external_access_verified": False,
        "confirmatory_eligible": False,
    }
    return {**body, "sha256": rq.freeze(body)}


def replay_comparator(
    plan: dict[str, Any],
    expected_plan_sha256: str,
    starting_input: dict[str, Any],
    samples: list[dict[str, Any]],
) -> dict[str, Any]:
    """Replay recorded samples under the same hard budget, no cross-sample feedback."""
    if (
        plan.get("sha256") != expected_plan_sha256
        or rq.freeze({key: value for key, value in plan.items() if key != "sha256"})
        != expected_plan_sha256
        or plan["version"] != VERSION
        or plan["input_sha256"] != rq.freeze(starting_input)
        or not isinstance(samples, list)
        or len(samples) != plan["sample_count"]
    ):
        raise ValueError("Changed comparator or missing sample")
    budget = plan["hard_budget"]
    ledger = new_ledger(
        call_limit=budget["call_limit"],
        input_token_limit=budget["input_token_limit"],
        output_tokens_per_call=budget["output_tokens_per_call"],
        cost_limit_usd=budget["cost_limit_usd"],
        input_price_per_million=budget["input_price_per_million"],
        output_price_per_million=budget["output_price_per_million"],
    )
    import json

    request_body = json.dumps(
        {
            "input": starting_input,
            "model": plan["model"],
            "effort": plan["effort"],
            "output_limit": budget["output_tokens_per_call"],
        },
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()
    seen: set[str] = set()
    outputs = []
    for sample in samples:
        identifier = sample.get("receipt_id")
        inp, out = sample.get("input_tokens"), sample.get("output_tokens")
        if (
            not isinstance(identifier, str)
            or not identifier
            or identifier in seen
            or sample.get("input_sha256") != plan["input_sha256"]
            or sample.get("model") != plan["model"]
            or sample.get("effort") != plan["effort"]
            or type(inp) is not int
            or type(out) is not int
            or inp < 0
            or not 0 <= out <= budget["output_tokens_per_call"]
            or not isinstance(sample.get("output"), str)
        ):
            raise ValueError("Unmatched, duplicate or unmetered recorded sample")
        seen.add(identifier)
        reserve_before_dispatch(ledger, call_id=identifier, request_body=request_body)
        settle_after_response(ledger, call_id=identifier, input_tokens=inp, output_tokens=out)
        outputs.append({"receipt_id": identifier, "output": sample["output"]})
    return {
        "plan_sha256": expected_plan_sha256,
        "outputs": outputs,
        "accounted_bounds": totals(ledger),
        "ledger": ledger,
        "confirmatory_eligible": False,
        "qualification": "Recorded samples only; no synthesis, provider dispatch or live RQ result.",
    }
