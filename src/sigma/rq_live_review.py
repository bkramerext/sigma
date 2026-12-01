"""Private bounded-live human review; never dispatch or synthesize a review."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from sigma import rq_benchmarks as rq
from sigma import rq_experiment_packets as packets
from sigma import rq_local_empirical as local

Record = dict[str, Any]
VERSION = "rq-live-blind-review-v1"
ALLOCATION = "rq-live-review-allocation-v1"


def _require(ok: bool) -> None:
    if not ok:
        raise ValueError("Private live review rejected")


def review_allocation_digest(
    protocol_sha256: str, treatment_slot_id: str, reviewer_id: str, position: str
) -> str:
    _require(position in {"primary", "secondary"})
    return rq.freeze(
        {
            "version": ALLOCATION,
            "protocol_sha256": protocol_sha256,
            "treatment_slot_id": treatment_slot_id,
            "reviewer_id": reviewer_id,
            "position": position,
        }
    )


def validate_review_allocations(protocol: Record, review_plan: Record) -> Record:
    """Rebuild allocation commitments, covering all arms of each secondary block."""
    slots = protocol["slots"]
    possible = {}
    for slot in slots:
        for reviewer in review_plan["reviewers"]:
            for position in ("primary", "secondary"):
                digest = review_allocation_digest(
                    protocol["sha256"], slot["slot_id"], reviewer, position
                )
                possible[digest] = (slot["slot_id"], reviewer, position)
    assigned: Record = {slot["slot_id"]: {} for slot in slots}
    for review_slot, row in review_plan["slots"].items():
        _require(row["binding_sha256"] in possible)
        treatment, reviewer, position = possible[row["binding_sha256"]]
        _require(reviewer == row["reviewer_id"] and position not in assigned[treatment])
        assigned[treatment][position] = {
            "review_slot_id": review_slot,
            "binding_sha256": row["binding_sha256"],
            "reviewer_id": reviewer,
        }
    blocks: dict[tuple[Any, ...], tuple[tuple[str, str], ...]] = {}
    for slot in slots:
        rows = assigned[slot["slot_id"]]
        _require("primary" in rows)
        if "secondary" in rows:
            _require(rows["primary"]["reviewer_id"] != rows["secondary"]["reviewer_id"])
        key = (slot["case_key"], slot["block"], slot.get("contrast"))
        positions = tuple((position, rows[position]["reviewer_id"]) for position in sorted(rows))
        _require(blocks.setdefault(key, positions) == positions)
    _require(any("secondary" in row for row in assigned.values()))
    return assigned


# Operational fields are never visible. Unknown nested scientific structures
# fail closed rather than quietly losing content needed for adjudication.
_ID_FIELDS = {
    "id",
    "project_id",
    "obligation_id",
    "attempt_id",
    "strategy_id",
    "source_artifact_id",
    "artifact_id",
    "finding_id",
    "passage_id",
    "step_id",
    "basis_artifact_ids",
    "basis_passage_ids",
    "retracted_by_artifact_ids",
    "retracted_cross_strategy_source_artifact_ids",
    "dependency_ids",
    "sha256",
    "session_id",
    "source_session_id",
    "source_artifact_ids",
    "selection_key",
    "source_obligation_id",
    "source_strategy_id",
    "source_attempt_id",
    "source_step_id",
    "source_session_ids",
    "source_step_ids",
    "source_attempt_ids",
    "legacy_obligation_id",
    "equivalence_key",
    "alias_ids",
    "depends_on",
    "basis_step_ids",
    "disposition_source_artifact_id",
    "prior_session_failure_attempt_ids",
    "research_artifact_id",
}
_SCI_FIELDS = (
    packets._ARTIFACT_FIELDS
    | packets._ROLE_FIELDS
    | _ID_FIELDS
    | {
        "objective",
        "desired_outcomes",
        "prior_findings",
        "prior_obligations",
        "prior_failures",
        "strategies",
        "title",
        "approach",
        "initial_question",
        "research_method_sources",
        "uploaded_project_evidence",
        "sources",
        "approved_continuations",
        "initial_question_provenance",
        "primary",
        "source",
        "proof_obligations",
        "remaining_obligations",
        "unresolved_objections",
        "assumptions_reviewed",
        "solution_claim",
        "objective_retracted",
        "text",
        "question",
        "answer",
        "status",
        "state",
        "reason",
        "description",
        "statement",
        "summary",
        "content",
        "result",
        "kind",
        "relation",
        "source_readiness",
        "claim_status",
        "verification",
        "verdict",
        "rationale",
        "extract_truncated_fields",
        "text_complete",
        "sha256",
        "version",
        "mode",
        "branch",
        "retrieval_summary",
        "retrieved",
        "unavailable",
        "advisory",
        "selection_reason",
        "attempted_at",
        "session_number",
        "strategy_title",
        "cycle",
        "role",
        "failure_kind",
        "attempt_status",
        "provider_status",
        "error_code",
        "source_kind",
        "question_source",
        "source_session_number",
        "source_cycle",
        "source_artifact_ids",
        "source_session_ids",
        "source_step_ids",
        "source_attempt_ids",
        "sequence",
        "coordinator_decision",
        "next_question",
        "number",
        "epistemic_status",
        "argument",
        "review",
        "disposition",
        "objection",
        "step_number",
        "source_field",
        "original_in_context",
        "independently_verified",
        "scope_assumptions",
        "first_observed_at",
        "last_observed_at",
        "kind_reason",
        "importance",
        "level",
        "dependency_rationale",
        "reported_status",
        "justification_status",
        "source_refs",
        "source_artifact_count",
        "source_artifact_ids_omitted_count",
        "source_refs_omitted_count",
        "source_step_ids_omitted_count",
        "basis_artifact_ids_omitted_count",
        "basis_step_ids_omitted_count",
        "claim_is_conditional",
        "objective_status",
        "supporting_cycles",
        "strategy_contribution",
        "contribution_rationale",
        "cross_strategy_relations",
        "peer_handoff_reviews",
        "human_guidance_reviews",
        "computational_citations",
        "assessment",
        "stop_reason",
        "model_assessment",
        "model_stop_reason",
        "model_remaining_obligations",
        "python_code",
        "sage_code",
    }
)
# Deliberately reject path-like or UUID-like scientific prose for manual
# custody review. This is not a general PII detector or a guarantee of blinding.
_PRIVATE_TEXT = re.compile(
    r"(?i)(?:file://|(?:^|\s)(?:/Users/|/home/|/tmp/|/private/|/mnt/|"
    r"/var/|[A-Z]:\\)|\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b)"
)


def _opaque(seed: str, value: str) -> str:
    return rq.freeze({"blind": seed, "identity": value})[:32]


def _scientific(value: Any, blind: str, field: str = "") -> Any:
    if field in _ID_FIELDS:
        if value is None or value == "":
            return None
        if isinstance(value, list):
            return [_scientific(item, blind, field) for item in value]
        _require(isinstance(value, str) and bool(value))
        return _opaque(blind, value)
    if isinstance(value, dict):
        _require(set(value) <= _SCI_FIELDS)
        return {key: _scientific(item, blind, key) for key, item in value.items()}
    if isinstance(value, list):
        return [_scientific(item, blind) for item in value]
    if isinstance(value, str):
        _require(_PRIVATE_TEXT.search(value) is None)
    return value


# Actual role output includes the fields below in addition to legacy review fields.
# Retain scientific obligations, caveats and retractions rather than dropping them.
_ROLE_SCIENCE = packets._ROLE_FIELDS | {
    "claim_is_conditional",
    "objective_status",
    "supporting_cycles",
    "strategy_contribution",
    "contribution_rationale",
    "cross_strategy_relations",
    "retracted_cross_strategy_source_artifact_ids",
    "proof_obligations",
    "remaining_obligations",
    "unresolved_objections",
    "assumptions_reviewed",
    "solution_claim",
    "objective_retracted",
    "next_question",
    "prior_session_failure_attempt_ids",
    "computational_citations",
}


def _comparator_text(output: Record) -> list[str]:
    """Retain every actual visible output_text part, never reasoner metadata."""
    texts = []
    _require(output["status"] == "completed" and isinstance(output["output"], list))
    for item in output["output"]:
        if item.get("type") == "reasoning":
            continue
        _require(item.get("type") == "message" and item.get("role") == "assistant")
        _require(isinstance(item.get("content"), list))
        for part in item["content"]:
            _require(
                part.get("type") == "output_text"
                and isinstance(part.get("text"), str)
                and bool(part["text"].strip())
                and not part.get("annotations")
            )
            texts.append(part["text"])
    _require(bool(texts))
    return texts


def _build_packet(terminal: Record, starting: Record, case: Record, reviewer_seed: int) -> Record:
    """Project an already validated terminal binder result, not a public entrypoint."""
    binding, output = terminal["binding"], terminal["private_output"]
    _require(
        binding["version"] == "rq-live-terminal-review-input-v1"
        and binding["review_eligible"] is True
        and binding["scientific_result_accepted"] is False
        and binding["case_sha256"] == case["sha256"]
        and rq.freeze({"output": output}) == binding["output_sha256"]
        and starting["objective"] == case["objective"]
    )
    blind = rq.freeze({"seed": reviewer_seed, "terminal": binding["sha256"]})
    evidence = []
    pairs: Record = {}
    raw_ids: Record = {}
    if "artifacts" in output:
        from sigma.rq_interval_oracle import _committed_pair, _withdrawn

        replay = rq.replay_output(output)
        for identifier in replay["finding_ids"]:
            finding, investigator, skeptic, _ = _committed_pair(output, identifier)
            ids = [_opaque(blind, row["id"]) for row in (finding, investigator, skeptic)]
            _require(len(set(ids)) == 3)
            raw_ids.update(
                {
                    identity: row["id"]
                    for row, identity in zip((finding, investigator, skeptic), ids, strict=True)
                }
            )
            # Only the explicit scientific fields, no operational metadata.
            withdrawn = _withdrawn(output, finding, skeptic)
            for row, identity in zip((finding, investigator, skeptic), ids, strict=True):
                source = row if row is finding else row["output"]
                # The committed pair validator has already checked the exact saved
                # role outputs. Export each accepted role once, not the duplicated
                # artifact copies containing coordinator scheduling metadata.
                fields = (
                    packets._ARTIFACT_FIELDS - {"investigator_output", "skeptic_output"}
                    if row is finding
                    else _ROLE_SCIENCE
                )
                science = {key: item for key, item in source.items() if key in fields}
                _require(bool(science))
                evidence.append(
                    {
                        "id": identity,
                        "scientific": _scientific(science, blind),
                        "withdrawn": withdrawn,
                    }
                )
            pairs[ids[0]] = {
                "ids": ids,
                "withdrawn": withdrawn,
            }
    else:
        text = _comparator_text(output)
        identifier = _opaque(blind, "complete-response")
        evidence.append({"id": identifier, "scientific": _scientific(text, blind)})
        pairs[identifier] = {"ids": [identifier], "withdrawn": False}
    _require(len({row["id"] for row in evidence}) == len(evidence) and bool(evidence))
    criteria = [
        {"id": _opaque(blind, row["id"]), "criterion": _scientific(row["criterion"], blind)}
        for row in case["advances"]
    ]
    _require(len({row["id"] for row in criteria}) == len(criteria))
    packet = {
        "version": VERSION,
        "blind_id": blind,
        "objective": _scientific(case["objective"], blind),
        "starting": _scientific(starting, blind),
        "criteria": criteria,
        "evidence": evidence,
        "evidence_groups": list(pairs.values()),
        "rubric": rq.RUBRIC_VERSION,
    }
    packets._bounded(packet)
    return {
        "packet": packet,
        "private_binding": {
            "terminal_sha256": binding["sha256"],
            "output_sha256": binding["output_sha256"],
            "packet_sha256": rq.freeze(packet),
            "case_sha256": case["sha256"],
            "evidence_groups": pairs,
            "raw_evidence_ids": raw_ids,
            "criterion_ids": {
                visible["id"]: original["id"]
                for visible, original in zip(criteria, case["advances"], strict=True)
            },
        },
    }


def rebuild_live_packet(
    directory: Path, *, expected_result_sha256: str, expected_authorization_sha256: str
) -> Record:
    """Rebuild private packet from actual terminal evidence and canonical manifest."""
    from sigma.rq_live_calibration import bind_terminal_live_result

    terminal = bind_terminal_live_result(
        directory,
        expected_result_sha256=expected_result_sha256,
        expected_authorization_sha256=expected_authorization_sha256,
    )
    manifest, artifacts = local.load_authorization(
        directory.parent,
        Path(__file__).resolve().parents[2],
        "authorization.json",
        expected_authorization_sha256,
    )
    local.validate_protocol(manifest, artifacts)
    protocol = artifacts["protocol"]
    validate_review_allocations(protocol, artifacts["review_plan"])
    slot = next(row for row in protocol["slots"] if row["slot_id"] == directory.name)
    case = artifacts["cases"][slot["case_key"]]
    starting = terminal["private_starting_input"]
    _require(
        rq.freeze(starting)
        == terminal["binding"]["starting_state_sha256"]
        == case["starting_state_sha256"]
    )
    _require(
        rq.freeze(
            {
                "methodology": starting["research_method_sources"],
                "uploaded": starting["uploaded_project_evidence"],
            }
        )
        == case["source_snapshot_sha256"]
    )
    return _build_packet(terminal, starting, case, protocol["reviewer_seed"])


def export_live_packet(
    directory: Path,
    *,
    expected_result_sha256: str,
    expected_authorization_sha256: str,
    independently_approved_packet_sha256: str,
) -> Record:
    """Release visible content only after independent completeness/privacy review."""
    envelope = rebuild_live_packet(
        directory,
        expected_result_sha256=expected_result_sha256,
        expected_authorization_sha256=expected_authorization_sha256,
    )
    _require(envelope["private_binding"]["packet_sha256"] == independently_approved_packet_sha256)
    return envelope["packet"]


def _evaluate_review(
    envelope: Record, review: Record, reviewer_id: str, total_tokens: int | None
) -> Record:
    packet, private = envelope["packet"], envelope["private_binding"]
    _require(
        set(review) == {"version", "reviewer_id", "packet_sha256", "assessments"}
        and review["version"] == VERSION
        and review["reviewer_id"] == reviewer_id
        and review["packet_sha256"] == private["packet_sha256"] == rq.freeze(packet)
        and isinstance(review["assessments"], list)
    )
    criteria = set(private["criterion_ids"])
    evidence = {row["id"] for row in packet["evidence"]}
    rows: Record = {}
    for row in review["assessments"]:
        identifier = row["finding_id"]
        _require(
            identifier in criteria
            and identifier not in rows
            and row["reviewer_id"] == reviewer_id
            and row["reviewer_kind"] == "human"
            and row["reviewed_packet_sha256"] == private["packet_sha256"]
            and rq._assessment(row, evidence)
            and len(row["evidence_ids"]) == len(set(row["evidence_ids"]))
            and row.get("advance_verdict") in {"supported", "unsupported", "unknown"}
        )
        verdict = row["advance_verdict"]
        unknown = any(row[key] == "unknown" for key in ("kind", "rigor", "importance", "alignment"))
        qualifies = (
            row["kind"] in {"new", "refinement", "correction"}
            and row["rigor"] == "supported"
            and row["importance"] == "material"
            and row["alignment"] == "objective"
        )
        _require(verdict == "unknown" or (not unknown and qualifies == (verdict == "supported")))
        if verdict == "supported":
            references = set(row["evidence_ids"])
            available = {
                item
                for group in private["evidence_groups"].values()
                if not group["withdrawn"]
                for item in group["ids"]
            }
            _require(
                references <= available
                and any(
                    set(group["ids"]) <= references
                    for group in private["evidence_groups"].values()
                    if not group["withdrawn"]
                )
            )
        rows[identifier] = row
    evaluation = rq.evaluate(
        list(rows.values()), finding_ids=criteria, evidence_ids=evidence, total_tokens=total_tokens
    )
    verdicts = {key: rows[key]["advance_verdict"] if key in rows else "unknown" for key in criteria}
    complete = all(value != "unknown" for value in verdicts.values())
    return {
        "reviewer_id": reviewer_id,
        "packet_sha256": private["packet_sha256"],
        "case_sha256": private["case_sha256"],
        "evaluation": evaluation,
        "verdicts": verdicts,
        "full_success": all(value == "supported" for value in verdicts.values())
        if complete
        else None,
        "validity_regression": None,  # Cannot infer validity from advance count.
        "advance_count": sum(value == "supported" for value in verdicts.values())
        if complete
        else None,
        "reviewer_identity_authenticated": False,
        "scientific_result_accepted": False,
    }


def _validity(review: Record, evidence: set[str]) -> bool | None:
    """Explicit independent judgment, separate from number of advances."""
    value = review["validity"]
    _require(
        isinstance(value, dict)
        and set(value) == {"verdict", "rationale", "evidence_ids"}
        and value["verdict"] in {"valid", "regression", "unknown"}
        and isinstance(value["rationale"], str)
        and bool(value["rationale"].strip())
        and isinstance(value["evidence_ids"], list)
        and all(isinstance(item, str) and item in evidence for item in value["evidence_ids"])
        and len(value["evidence_ids"]) == len(set(value["evidence_ids"]))
        and (value["verdict"] == "unknown" or bool(value["evidence_ids"]))
    )
    return None if value["verdict"] == "unknown" else value["verdict"] == "regression"


def evaluate_bound_science(
    envelope: Record,
    review: Record,
    reviewer_id: str,
    total_tokens: int | None,
    *,
    case: Record,
    actual_output: Record,
) -> Record:
    """Use existing adjudicator for committed pairs, separate actual one-shot evidence."""
    from sigma.rq_case_adjudication import adjudicate

    packet, private = envelope["packet"], envelope["private_binding"]
    _require(
        set(review) == {"version", "reviewer_id", "packet_sha256", "assessments", "validity"}
        and review["version"] == VERSION
        and review["reviewer_id"] == reviewer_id
        and review["packet_sha256"] == private["packet_sha256"] == rq.freeze(packet)
        and private["case_sha256"] == case["sha256"]
        and private["output_sha256"] == rq.freeze({"output": actual_output})
        and isinstance(review["assessments"], list)
    )
    visible = {row["id"] for row in packet["evidence"]}
    validity = _validity(review, visible)
    if "artifacts" not in actual_output:
        evaluated = _evaluate_review(
            envelope,
            {key: value for key, value in review.items() if key != "validity"},
            reviewer_id,
            total_tokens,
        )
        return {
            **evaluated,
            "adjudication": {
                "distinct_expert_adjudicated_advances": evaluated["advance_count"],
                "adjudication_complete": evaluated["advance_count"] is not None,
                "case_sha256": case["sha256"],
                "reviewer_identity_authenticated": False,
                "holdout_custody_verified": False,
            },
            "verified_review": None,  # There is no paired finding/step inventory.
            "validity_regression": validity,
            "full_success": (
                evaluated["full_success"]
                if validity is False
                else False
                if validity is True
                else None
            ),
        }

    # Translate only exact opaque IDs derived from the terminal record.
    # Never construct fake accepted steps for comparator responses.
    groups = private["evidence_groups"]
    raw = private["raw_evidence_ids"]
    criteria = private["criterion_ids"]
    rows = []
    seen: set[str] = set()
    for row in review["assessments"]:
        identifier = row["finding_id"]
        advance = row.get("advance_id")
        _require(
            identifier in groups
            and identifier not in seen
            and row["reviewer_id"] == reviewer_id
            and row["reviewer_kind"] == "human"
            and row["reviewed_packet_sha256"] == private["packet_sha256"]
            and rq._assessment(row, visible)
            and len(row["evidence_ids"]) == len(set(row["evidence_ids"]))
            and (advance is None or advance in criteria)
        )
        seen.add(identifier)
        rows.append(
            {
                **row,
                "finding_id": raw[identifier],
                "advance_id": criteria[advance] if advance is not None else None,
                "reviewed_case_sha256": case["sha256"],
                "evidence_ids": [raw[item] for item in row["evidence_ids"]],
            }
        )
    verified_review = {
        "evaluation": rq.evaluate(
            rows,
            finding_ids={raw[item] for item in groups},
            evidence_ids=set(raw.values()),
            total_tokens=total_tokens,
        )
    }
    scientific = adjudicate(case, actual_output, verified_review)
    count = scientific["distinct_expert_adjudicated_advances"]
    supported = {
        row["advance_id"]
        for row in rows
        if scientific["status_by_finding"].get(row["finding_id"]) == "supported"
    }
    verdicts = {
        blind: (
            "supported"
            if original in supported
            else "unsupported"
            if count is not None
            else "unknown"
        )
        for blind, original in criteria.items()
    }
    return {
        "reviewer_id": reviewer_id,
        "packet_sha256": private["packet_sha256"],
        "case_sha256": case["sha256"],
        "evaluation": verified_review["evaluation"],
        "verified_review": verified_review,
        "adjudication": scientific,
        "verdicts": verdicts,
        "advance_count": count,
        "full_success": (
            count == len(criteria)
            if count is not None and validity is False
            else False
            if validity is True
            else None
        ),
        "validity_regression": validity,
        "reviewer_identity_authenticated": False,
        "scientific_result_accepted": False,
    }


def review_agreement(primary: Record, secondary: Record) -> Record:
    """Retain disagreement and missingness; never infer a consensus verdict."""
    _require(
        primary["reviewer_id"] != secondary["reviewer_id"]
        and primary["packet_sha256"] == secondary["packet_sha256"]
        and primary["case_sha256"] == secondary["case_sha256"]
        and set(primary["verdicts"]) == set(secondary["verdicts"])
    )
    agreed = disagreed = missing = 0
    for identifier, left in primary["verdicts"].items():
        right = secondary["verdicts"][identifier]
        if "unknown" in (left, right):
            missing += 1
        elif left == right:
            agreed += 1
        else:
            disagreed += 1
    return {
        "agreed": agreed,
        "disagreed": disagreed,
        "missing_or_unknown": missing,
        "agreement": agreed / (agreed + disagreed) if agreed + disagreed else None,
        "validity_agreement": (
            primary["validity_regression"] == secondary["validity_regression"]
            if primary["validity_regression"] is not None
            and secondary["validity_regression"] is not None
            else None
        ),
        "adjudication_required": bool(
            disagreed
            or missing
            or primary["validity_regression"] is None
            or secondary["validity_regression"] is None
            or primary["validity_regression"] != secondary["validity_regression"]
        ),
    }


def _review_context(
    directory: Path,
    expected_result_sha256: str,
    expected_authorization_sha256: str,
    approved_packet_sha256: str,
    position: str,
) -> tuple[Record, Record, Record, Record]:
    envelope = rebuild_live_packet(
        directory,
        expected_result_sha256=expected_result_sha256,
        expected_authorization_sha256=expected_authorization_sha256,
    )
    _require(envelope["private_binding"]["packet_sha256"] == approved_packet_sha256)
    manifest, artifacts = local.load_authorization(
        directory.parent,
        Path(__file__).resolve().parents[2],
        "authorization.json",
        expected_authorization_sha256,
    )
    local.validate_protocol(manifest, artifacts)
    allocations = validate_review_allocations(artifacts["protocol"], artifacts["review_plan"])
    assignment = allocations[directory.name][position]
    plan = artifacts["campaign"]
    slot = next(row for row in plan["slots"] if row["slot_id"] == assignment["review_slot_id"])
    _require(slot["kind"] == "review" and slot["binding_sha256"] == assignment["binding_sha256"])
    return envelope, manifest, plan, {**assignment, "limits": slot["limits"]}


def claim_live_review(
    directory: Path,
    *,
    expected_result_sha256: str,
    expected_authorization_sha256: str,
    independently_approved_packet_sha256: str,
    position: str,
) -> Record:
    """Consume the preassigned human review slot, before review work."""
    from sigma import rq_campaign_budget as campaign
    from sigma.research_budget import new_ledger

    envelope, manifest, plan, assignment = _review_context(
        directory,
        expected_result_sha256,
        expected_authorization_sha256,
        independently_approved_packet_sha256,
        position,
    )
    ledger = new_ledger(**assignment["limits"], strict_output_cap=True)
    campaign.claim_slot(
        directory.parent / "campaign-journal.json",
        plan,
        manifest["campaign_sha256"],
        assignment["review_slot_id"],
        assignment["binding_sha256"],
        ledger,
    )
    # Only this packet goes to the human reviewer, not the allocation.
    return envelope["packet"]


def _read_or_import_live_review(
    directory: Path,
    *,
    expected_result_sha256: str,
    expected_authorization_sha256: str,
    independently_approved_packet_sha256: str,
    position: str,
    review_name: str,
    expected_review_sha256: str,
    attestation_name: str,
    expected_attestation_sha256: str,
    settle: bool,
) -> Record:
    """Bind actual private human output and zero-provider declaration.

    Expected hashes are independently retained after authenticating the
    reviewer and consent outside SIGMA. This code verifies bytes and exact
    preregistered assignments, not signatures, personal identity or human fees.
    Never auto-claim or settle absent/forged review evidence.
    """
    from sigma import rq_campaign_budget as campaign
    from sigma.research_budget import new_ledger
    from sigma.rq_live_calibration import bind_terminal_live_result

    envelope, manifest, plan, assignment = _review_context(
        directory,
        expected_result_sha256,
        expected_authorization_sha256,
        independently_approved_packet_sha256,
        position,
    )
    raw = local.read_artifact(directory, review_name, expected_review_sha256)
    attestation = local.read_artifact(directory, attestation_name, expected_attestation_sha256)
    _require(review_name != attestation_name)
    review, proof = local._json(raw), local._json(attestation)
    _require(
        proof
        == {
            "version": "rq-human-review-zero-provider-v1",
            "slot_id": assignment["review_slot_id"],
            "binding_sha256": assignment["binding_sha256"],
            "reviewer_id": assignment["reviewer_id"],
            "review_sha256": hashlib.sha256(raw).hexdigest(),
            "provider_calls": 0,
            "provider_input_tokens": 0,
            "provider_output_tokens": 0,
            "provider_cost_nanos": 0,
        }
    )
    # bool is not an integer declaration for the zero-provider ledger.
    _require(
        all(
            type(proof[key]) is int
            for key in (
                "provider_calls",
                "provider_input_tokens",
                "provider_output_tokens",
                "provider_cost_nanos",
            )
        )
    )
    terminal = bind_terminal_live_result(
        directory,
        expected_result_sha256=expected_result_sha256,
        expected_authorization_sha256=expected_authorization_sha256,
    )
    _require(terminal["binding"]["sha256"] == envelope["private_binding"]["terminal_sha256"])
    manifest_again, artifacts = local.load_authorization(
        directory.parent,
        Path(__file__).resolve().parents[2],
        "authorization.json",
        expected_authorization_sha256,
    )
    _require(manifest_again == manifest)
    slot = next(row for row in artifacts["protocol"]["slots"] if row["slot_id"] == directory.name)
    case = artifacts["cases"][slot["case_key"]]
    tokens = terminal["binding"]["accounting"]["reported_tokens"]
    evaluated = evaluate_bound_science(
        envelope,
        review,
        assignment["reviewer_id"],
        tokens,
        case=case,
        actual_output=terminal["private_output"],
    )
    ledger = new_ledger(**assignment["limits"], strict_output_cap=True)
    # GREEN enforces exact active preclaim, frozen ordering and one settlement.
    journal = directory.parent / "campaign-journal.json"
    if settle:
        accounted = campaign.reconcile_human_review(
            journal,
            plan,
            manifest["campaign_sha256"],
            assignment["review_slot_id"],
            assignment["binding_sha256"],
            ledger,
            attestation_bytes=attestation,
            expected_attestation_sha256=expected_attestation_sha256,
            review_bytes=raw,
            expected_review_sha256=expected_review_sha256,
            expected_reviewer_id=assignment["reviewer_id"],
        )
    else:
        accounted = campaign.read_reconciled_human_review(
            journal,
            plan,
            manifest["campaign_sha256"],
            assignment["review_slot_id"],
            assignment["binding_sha256"],
            ledger,
            attestation_bytes=attestation,
            expected_attestation_sha256=expected_attestation_sha256,
            review_bytes=raw,
            expected_review_sha256=expected_review_sha256,
            expected_reviewer_id=assignment["reviewer_id"],
        )
    return {
        **evaluated,
        "terminal_binding": terminal["binding"],
        "terminal_sha256": terminal["binding"]["sha256"],
        "review_sha256": expected_review_sha256,
        "attestation_sha256": expected_attestation_sha256,
        "review_allocation_sha256": assignment["binding_sha256"],
        "review_position": position,
        "review_accounting": accounted,
        "receipt_custody_authenticated": False,
    }


def import_live_review(directory: Path, **kwargs: Any) -> Record:
    """Settle an already claimed human review slot against actual retained bytes."""
    return _read_or_import_live_review(directory, settle=True, **kwargs)


def read_live_review(directory: Path, **kwargs: Any) -> Record:
    """Rebuild and verify a settled review without changing the campaign journal."""
    return _read_or_import_live_review(directory, settle=False, **kwargs)
