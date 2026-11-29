"""Stage-0 frozen synthetic research cases and private blinded review interchange.

No provider calls, scheduling, reviewer emulation, or automatic research decisions.
Scientific text may indirectly reveal an arm; human privacy/blinding review is
required before releasing a packet. Digests attest bytes, not reviewer identity.
"""

from __future__ import annotations

import re
from copy import deepcopy
from typing import Any

from sigma import rq_benchmarks as rq
from sigma.project_diagnostic_bundle import _clean

PACKET_VERSION = "rq-blind-review-v1"
MAX_PACKET_BYTES = 2_000_000

# Curated before any experimental outputs. All observations are synthetic,
# self-contained fixtures, never claims about actual patients or systems.
_CASES = (
    (
        "deductive-dev",
        "deductive",
        "development",
        (
            "Determine sharp conditions for an invariant probability measure of a finite "
            "row-stochastic matrix, including reducible and periodic cases. Distinguish "
            "existence, uniqueness and convergence of arbitrary initial distributions."
        ),
        (
            "P=[[0,1,0],[1,0,0],[0,0,1]]. A probability row vector pi is invariant iff pi P=pi.",
            (
                "A second matrix Q=[[1/2,1/2,0],[0,1/2,1/2],[0,0,1]]. "
                "Only finite state spaces and real nonnegative row probabilities are assumed."
            ),
            (
                "An earlier tentative note claims uniqueness is equivalent to irreducibility; "
                "test its exact scope and do not assume convergence from existence."
            ),
        ),
    ),
    (
        "deductive-holdout",
        "deductive",
        "held_out",
        (
            "Determine whether a bounded real sequence with vanishing adjacent differences "
            "must converge. Analyze additional summability or monotonicity hypotheses, "
            "give rigorous constructions and distinguish necessary from sufficient conditions."
        ),
        (
            "Assume |a_n|<=1 and |a_(n+1)-a_n| -> 0. No monotonicity assumption.",
            (
                "Compare the strengthened condition sum_n |a_(n+1)-a_n| < infinity "
                "with the weaker condition sum_n |a_(n+1)-a_n|^2 < infinity."
            ),
            "The supplied prior claim is conditional only: bounded monotone real sequences converge.",
        ),
    ),
    (
        "empirical-dev",
        "empirical",
        "development",
        (
            "Assess whether a synthetic two-site comparison supports a treatment effect. "
            "Compute crude and stratified effects with uncertainty, assess selection and "
            "generalizability, and state what evidence would identify a causal conclusion."
        ),
        (
            "Site A high baseline risk: treated improved 18/30, untreated improved 56/100.",
            "Site B low baseline risk: treated improved 9/100, untreated improved 2/30.",
            (
                "Treatment selection was observational, site and baseline severity were recorded, "
                "follow-up was complete. No individual covariates or propensity estimates supplied."
            ),
            "Outcome is improvement at 30 days. Counts are synthetic; denominator is assigned group.",
        ),
    ),
    (
        "empirical-holdout",
        "empirical",
        "held_out",
        (
            "Evaluate robustness of a synthetic randomized experiment under differential attrition. "
            "Contrast observed-case analysis and bounded missing outcomes; assess what is "
            "identified without unverifiable missingness assumptions."
        ),
        (
            "Intervention: assigned 120, observed 90, improved 54 of observed.",
            "Control: assigned 120, observed 110, improved 55 of observed.",
            (
                "Outcome is binary, allocation was randomized, no reasons for missing follow-up "
                "were retained; no individual-level records are supplied."
            ),
            (
                "An earlier note claims observed-case improvement proves benefit. "
                "Assess rather than accept this claim; report assumptions and bounds."
            ),
        ),
    ),
    (
        "computational-dev",
        "computational",
        "development",
        (
            "Investigate numerical stability of variance calculations when observations "
            "share a large offset. Derive error mechanisms, propose stable alternatives, "
            "and design reproducible checks distinguishing mathematical and floating-point error."
        ),
        (
            (
                "Data x=[10^12+1,10^12+2,10^12+3,10^12+4,10^12+5]. "
                "Population variance is mean((x-mean(x))^2)."
            ),
            "Compare mean(x^2)-mean(x)^2, a centered two-pass algorithm, and online Welford updates.",
            (
                "Assume IEEE binary64 round-to-nearest; no actual runtime observations supplied. "
                "Any proposed execution must be explicitly distinguished from an executed check."
            ),
        ),
    ),
    (
        "computational-holdout",
        "computational",
        "held_out",
        (
            "Analyze the correctness of greedy interval selection when intervals have "
            "different weights. Compare unweighted optimality, counterexamples, dynamic "
            "programming recurrence and boundary/tie conventions."
        ),
        (
            (
                "Intervals are half-open [s,f), compatible iff prior finish <= next start. "
                "Weighted objective maximizes total nonnegative weight."
            ),
            (
                "Synthetic intervals (start,finish,weight): (0,2,4),(2,4,4),(0,4,10),"
                "(4,6,3),(1,5,9),(5,7,5),(6,7,1)."
            ),
            (
                "A supplied proposal sorts by earliest finish and greedily accepts compatible "
                "intervals. Determine the exact domain of its guarantee; no actual execution recorded."
            ),
        ),
    ),
)

FIXED_CONTROLS = {
    "corpus_version": "rq-stage0-v1",
    "agent_model": "gpt-6.1-sol",
    "agent_effort": "medium",
    "paired_cycles": 2,
    "strategies_per_arm": 1,
    "external_acquisition": False,
    "execution_tools": "disabled",
    "connection": "offline_fixture_only",
    "review_rubric": rq.RUBRIC_VERSION,
}

# Deliberately exclude settings, agent guidance, provider and Supervisor
# assessments, timing, accounting, transport and internal scheduler fields.
_ARTIFACT_FIELDS = frozenset(
    (
        "claim_or_question",
        "claim",
        "method",
        "assumptions",
        "definitions",
        "reasoning_steps",
        "evidence_status",
        "skeptic_response",
        "objections",
        "open_obligations",
        "argument_steps",
        "verification_status",
        "basis_artifact_ids",
        "investigator_output",
        "skeptic_output",
    )
)
_ROLE_FIELDS = frozenset(
    (
        "claim",
        "claim_or_question",
        "method",
        "assumptions",
        "definitions",
        "reasoning_steps",
        "evidence_status",
        "response",
        "argument_summary",
        "reasoning_assessments",
        "objections",
        "open_obligations",
        "verification_status",
        "confidence",
        "basis_artifact_ids",
        "basis_passage_ids",
        "obligation_reviews",
        "citation_relations",
        "passage_basis",
        "conclusion",
        "limitations",
        "counterexamples",
    )
)
_HIDDEN = frozenset(
    (
        "supervisor",
        "supervisor_score",
        "supervisor_scores",
        "supervisor_review",
        "assessment",
        "dimensions",
        "guidance",
        "intervention",
        "model",
        "reasoning_effort",
        "settings",
        "variant_settings",
        "controls",
        "seed",
        "arm",
        "cost",
        "usage",
        "token_usage",
        "provider_input_audit",
        "provider",
        "request_body",
        "headers",
    )
)


def frozen_cases() -> list[dict[str, Any]]:
    """Return immutable-by-digest starting documents; no fabricated pair outputs."""
    cases = []
    for identifier, domain, partition, objective, evidence in _CASES:
        state = {
            "id": identifier,
            "domain": domain,
            "partition": partition,
            "objective": objective,
            "starting_evidence": [
                {"id": f"{identifier}-e{index}", "text": item}
                for index, item in enumerate(evidence, 1)
            ],
            "starting_findings": [],
            "strategies": [
                {
                    "id": "paired",
                    "approach": "Derive a supported answer; independently challenge its "
                    "assumptions, counterexamples and limitations.",
                }
            ],
            "controls": deepcopy(FIXED_CONTROLS),
            "evidence_origin": "synthetic_curated_before_outcomes",
        }
        cases.append({"state": state, "sha256": rq.freeze(state)})
    return cases


def _bounded(value: dict[str, Any]) -> None:
    # No credential-bearing packet is eligible for distribution, even privately.
    from json import dumps

    raw = dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    if len(raw) > MAX_PACKET_BYTES or _clean(value) != value:
        raise ValueError("Unsafe or oversized private review material")


def _scientific(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _scientific(item)
            for key, item in value.items()
            if isinstance(key, str) and key not in _HIDDEN
        }
    if isinstance(value, list):
        return [_scientific(item) for item in value]
    return deepcopy(value)


def _role_output(value: Any) -> dict[str, Any]:
    return (
        {key: _scientific(item) for key, item in value.items() if key in _ROLE_FIELDS}
        if isinstance(value, dict)
        else {}
    )


def make_review_packet(
    frozen: dict[str, Any],
    result: dict[str, Any],
    *,
    blind_id: str,
    seed: int,
    controls: dict[str, Any],
    variant_settings: dict[str, Any],
) -> dict[str, Any]:
    """Generate a blind scientific packet and separate private attestation.

    Only approved corpus states are eligible. Packet projection omits operational
    metadata; a human must review scientific text for indirect arm clues and
    completeness before use. The private binding must never reach the reviewer.
    """
    if (
        not isinstance(blind_id, str)
        or re.fullmatch(r"[A-Za-z0-9_-]{16,64}", blind_id) is None
        or type(seed) is not int
        or not isinstance(controls, dict)
        or not isinstance(variant_settings, dict)
        or any(controls.get(key) != value for key, value in FIXED_CONTROLS.items())
        or not any(case["state"] == frozen for case in frozen_cases())
    ):
        raise ValueError("Invalid Stage-0 review envelope")
    output = rq.replay_output(result)
    findings = []
    for row in result["artifacts"]:
        scientific = {}
        for key, value in row.items():
            if key in ("investigator_output", "skeptic_output"):
                scientific[key] = _role_output(value)
            elif key in _ARTIFACT_FIELDS:
                scientific[key] = _scientific(value)
        findings.append({"id": row["id"], "scientific": scientific})
    evidence = []
    for row in result["steps"]:
        if (
            isinstance(row, dict)
            and row.get("status") == "completed"
            and row.get("role") in ("investigator", "skeptic")
            and row.get("id") in output["evidence_ids"]
        ):
            evidence.append(
                {"id": row["id"], "role": row["role"], "scientific": _role_output(row["output"])}
            )
    packet = {
        "version": PACKET_VERSION,
        "blind_id": blind_id,
        "objective": frozen["objective"],
        "starting_evidence": deepcopy(frozen["starting_evidence"]),
        "starting_findings": deepcopy(frozen["starting_findings"]),
        "findings": findings,
        "accepted_role_evidence": evidence,
        "rubric": rq.RUBRIC_VERSION,
        "review_status": "awaiting_independent_human_review",
    }
    _bounded(packet)
    binding = {
        "version": PACKET_VERSION,
        "packet_sha256": rq.freeze(packet),
        "starting_sha256": rq.freeze(frozen),
        "reviewed_output_sha256": rq.freeze(output),
        "seed": seed,
        "controls": deepcopy(controls),
        "variant_settings": deepcopy(variant_settings),
    }
    _bounded(binding)
    return {"packet": packet, "private_binding": binding}


def make_matched_packets(
    frozen: dict[str, Any],
    results: list[dict[str, Any]],
    *,
    blind_ids: list[str],
    seed: int,
    controls: dict[str, Any],
    variant_settings: list[dict[str, Any]],
    experimental_setting: str,
) -> list[dict[str, Any]]:
    """Two independently supplied saved results; never run or simulate an arm."""
    if (
        len(results) != 2
        or len(blind_ids) != 2
        or blind_ids[0] == blind_ids[1]
        or len(variant_settings) != 2
        or experimental_setting not in ("supervisor_model", "supervisor_effort", "steering")
        or any(experimental_setting not in arm for arm in variant_settings)
        or any(
            {key: value for key, value in arm.items() if key != experimental_setting}
            != {
                key: value
                for key, value in variant_settings[0].items()
                if key != experimental_setting
            }
            for arm in variant_settings
        )
        or variant_settings[0][experimental_setting] == variant_settings[1][experimental_setting]
        or results[0] is results[1]
    ):
        raise ValueError("Matched review packets require two isolated single-setting arms")
    return [
        make_review_packet(
            frozen,
            result,
            blind_id=blind_id,
            seed=seed,
            controls=controls,
            variant_settings=arm,
        )
        for result, blind_id, arm in zip(results, blind_ids, variant_settings, strict=True)
    ]


def bind_review(
    packet: dict[str, Any],
    private_binding: dict[str, Any],
    frozen: dict[str, Any],
    result: dict[str, Any],
    assessments: list[dict[str, Any]],
    *,
    reviewer_packet_sha256: str,
) -> dict[str, Any]:
    """Bind explicit reviews to the exact displayed packet and original saved output.

    Missing or conflicting reviews are unknown, never invented. Review each
    reviewer separately; an adjudicated review is a separately attested record.
    """
    rebuilt = make_review_packet(
        frozen,
        result,
        blind_id=packet["blind_id"],
        seed=private_binding["seed"],
        controls=private_binding["controls"],
        variant_settings=private_binding["variant_settings"],
    )
    if (
        rebuilt["packet"] != packet
        or rebuilt["private_binding"] != private_binding
        or reviewer_packet_sha256 != private_binding["packet_sha256"]
        or not isinstance(assessments, list)
    ):
        raise ValueError("Review packet or private binding mismatch")
    visible = {row["id"] for key in ("findings", "accepted_role_evidence") for row in packet[key]}
    finding_ids = {row["id"] for row in packet["findings"]}
    accepted = []
    for row in assessments:
        if (
            not isinstance(row, dict)
            or row.get("reviewer_kind") != "human"
            or row.get("finding_id") not in finding_ids
            or not rq._assessment(row, visible)
        ):
            raise ValueError("Review references unavailable scientific evidence")
        if row.get("reviewed_packet_sha256", reviewer_packet_sha256) != reviewer_packet_sha256:
            raise ValueError("Review attests a different packet")
        accepted.append({**row, "reviewed_packet_sha256": reviewer_packet_sha256})
    observation = rq.replay_observation(
        frozen,
        result,
        accepted,
        seed=private_binding["seed"],
        controls=private_binding["controls"],
        variant_settings=private_binding["variant_settings"],
        reviewed_output_sha256=private_binding["reviewed_output_sha256"],
    )
    # Use the existing private bounded codec, not a second comparison engine.
    rq.encode_observation(observation)
    return observation
