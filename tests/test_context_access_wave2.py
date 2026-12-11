"""Provider-free Wave 2 context allocation contracts."""

import asyncio
import hashlib
import hmac
import json
import os
import sys
from copy import deepcopy
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx

from sigma import research_sessions as sessions
from sigma.research_context_access import (
    attach_current_peer,
    deduplicate_dispatch_notes,
    ledger_history_requests,
    pool_dispatch_notes,
    reconcile_retrieval_results,
    resolve_dispatch_source_excerpt,
    role_retrieval_requests,
    select_requested_history,
)


def run() -> None:
    peer = {"response": "Substantive independent argument. " * 8_500, "objections": ["x", "x+"]}
    record = {
        "strategy_id": "s",
        "artifacts": [{"id": "a", "strategy_id": "s", "skeptic_output": peer}],
    }
    context = {"context_manifest": {"sources": []}, "prior_artifacts": []}
    attach_current_peer(context, record, "investigator", 2)
    assert context["previous_skeptic_output"] == peer
    original = deepcopy(context)
    assert not sessions.compact_dispatch_context(context, limit=10_000)
    assert context["previous_skeptic_output"] == original["previous_skeptic_output"]
    assert record["artifacts"][0]["skeptic_output"] == peer

    investigation = {"claim": "Claim", "method": "Long derivation " * 20_000}
    review = {
        "context_manifest": {"sources": []},
        "investigator_output": investigation,
        "investigator_step_id": "accepted-step",
    }
    attach_current_peer(review, record, "skeptic", 2)
    assert not sessions.compact_dispatch_context(review, limit=10_000)
    assert review["investigator_output"] == investigation
    assert review["current_peer_access"]["status"] == "complete_saved_output_supplied"

    artifacts = [
        {
            "id": "old",
            "claim_or_question": "spectral curvature boundary",
            "assumptions": ["x", "x", "x+"],
        },
        *[{"id": f"new-{i}", "claim_or_question": "unrelated arithmetic"} for i in range(30)],
    ]
    selected, _ = sessions._select_context_artifacts(
        artifacts, "investigator", None, [], query="spectral curvature boundary"
    )
    assert "old" in {row["id"] for row in selected}
    notes = {"prior_artifacts": selected, "context_manifest": {}}
    deduplicate_dispatch_notes(notes)
    assert next(row for row in selected if row["id"] == "old")["assumptions"] == ["x", "x+"]
    assert artifacts[0]["assumptions"] == ["x", "x", "x+"]

    request = {"requested_by": "skeptic", "kind": "historical_artifact", "target": "old"}
    rows, results = select_requested_history(
        [request, {**request, "target": "unknown"}, {**request, "kind": "external_evidence"}],
        [("own", artifacts[0])],
        unavailable_history=False,
    )
    assert results[0]["status"] == "selected_for_dispatch"
    assert results[1]["status"] == "not_found_or_inaccessible"
    assert results[2]["status"] == "external_service_unavailable"
    assert rows[0][1]["assumptions"] == artifacts[0]["assumptions"]
    retrieved = {
        "prior_artifacts": [rows[0][1]],
        "context_retrieval_results": results,
    }
    reconcile_retrieval_results(retrieved)
    assert results[0]["status"] == "selected_for_dispatch"
    retrieved["prior_artifacts"] = [
        {"id": "old", "evidence_availability": "pointer_only_original_not_supplied"}
    ]
    reconcile_retrieval_results(retrieved)
    assert results[0]["status"] == "omitted_dispatch_budget"
    partial = {**artifacts[0], "evidence_availability": "pointer_only_original_not_supplied"}
    rows, outcomes = select_requested_history(
        [request], [("own", partial)], unavailable_history=False
    )
    assert not rows and outcomes[0]["status"] == "saved_original_not_available"
    rows, outcomes = select_requested_history(
        [request], [("own", artifacts[0]), ("prior", artifacts[0])], unavailable_history=False
    )
    assert not rows and outcomes[0]["status"] == "ambiguous_saved_identity"

    # Reproduce the observed 100–150 KB originals with synthetic mathematics,
    # including large derived reviews and repeated reasoning. Never commit a
    # private project export or treat the bounded representation as closure.
    large_rows = [
        {
            "id": f"large-{index}",
            "strategy_id": "s",
            "claim_or_question": "A mathematical claim",
            "method": "Test the boundary.",
            "investigator_output": {
                "claim": "A mathematical claim",
                "method": "Test the boundary.",
                "reasoning_steps": [
                    {"argument": "Original derivation λ \\" * 500, "title": "Step"}
                    for _ in range(12)
                ],
            },
            "skeptic_output": {"response": "The argument has limitations."},
            "objective_review": {"details": "Duplicate administrative review" * 2000},
        }
        for index in range(4)
    ]
    frozen = deepcopy(large_rows)
    requests = [{**request, "target": row["id"]} for row in large_rows]
    selected, outcomes = select_requested_history(
        requests, [("own", row) for row in large_rows], unavailable_history=False
    )
    assert len(selected) == len(outcomes) == 4
    assert all(row["status"] == "selected_for_dispatch" for row in outcomes)
    assert all(row["representation"] == "bounded_saved_extract" for row in outcomes)
    assert sum(len(json.dumps(row, ensure_ascii=False).encode()) for _, row in selected) <= 96_000
    assert large_rows == frozen
    retrieved = {
        "prior_artifacts": [row for _, row in selected],
        "context_retrieval_results": outcomes,
    }
    reconcile_retrieval_results(retrieved)
    assert all(row["status"] == "selected_for_dispatch" for row in outcomes)
    from sigma.research_evidence_catalog import build_catalog

    catalog = build_catalog(retrieved)
    assert all(
        source["availability"] == "extract" and not source["closure_argument"]
        for source in catalog["own"].values()
    )
    # Routine context pressure cannot discard an explicit request while
    # hard-budget headroom remains; a strict pass still can.
    pressure = {
        "current_peer_access": {},
        "context_manifest": {"sources": []},
        "prior_artifacts": [selected[0][1], {"id": "routine", "method": "x" * 12000}],
    }
    sessions.compact_dispatch_context(pressure, limit=5000, preserve_requested=True)
    assert pressure["prior_artifacts"][0]["retrieval_requested"] is True
    assert pressure["prior_artifacts"][1]["evidence_availability"] == (
        "pointer_only_original_not_supplied"
    )
    sessions.compact_dispatch_context(pressure, limit=5000)
    assert pressure["prior_artifacts"][0]["evidence_availability"] == (
        "pointer_only_original_not_supplied"
    )

    causal = {
        "id": "session",
        "strategy_id": "s",
        "pending_investigation": {"context_requests": [request]},
        "artifacts": [
            {
                "id": "previous",
                "strategy_id": "s",
                "sequence": 1,
                "skeptic_output": {"context_requests": [request]},
            }
        ],
    }
    first = role_retrieval_requests(causal, "skeptic", 2)
    assert first == role_retrieval_requests(deepcopy(causal), "skeptic", 2)
    assert first[0]["destination_cycle"] == 2
    following = role_retrieval_requests(causal, "investigator", 2)
    assert following[0]["request_id"] != first[0]["request_id"]
    assert not role_retrieval_requests(causal, "investigator", 3)
    carried = [row for row in first if row.get("paired_replay")]
    assert len(carried) == 1
    assert carried[0]["request_id"] == following[0]["request_id"]
    assert carried[0]["destination_role"] == "skeptic"

    late = (
        "distinctive "
        + "generic arithmetic " * 1750
        + "boundary "
        + "generic arithmetic " * 1750
        + "witness "
        + "generic arithmetic " * 3500
        + "distinctive λ boundary witness"
    )
    history = {
        "id": "late",
        "strategy_id": "s",
        "session_id": "session",
        "method": "Generic arithmetic",
        "investigator_output": {
            "claim": "A finite check",
            "reasoning_steps": [{"argument": late}],
        },
    }
    query = {"kind": "historical_query", "target": "distinctive boundary witness"}
    rows, outcomes = select_requested_history(
        [query], [("own", history)], unavailable_history=False
    )
    assert outcomes[0]["status"] == "selected_for_dispatch"
    assert outcomes[0]["representation"] == "bounded_saved_extract"
    span = outcomes[0]["span"]
    assert span["source_path"] == ["investigator_output", "reasoning_steps", 0, "argument"]
    assert span["start_character"] > 16000
    extract = rows[0][1]["investigator_output"]["reasoning_steps"][0]["argument"]
    assert extract == late[span["start_character"] : span["end_character"]]
    assert "distinctive λ boundary witness" in extract
    shared, shared_outcomes = select_requested_history(
        [
            {"kind": "historical_artifact", "target": "late"},
            {"kind": "historical_artifact", "target": "absent"},
            query,
            query,
        ],
        [("own", history)],
        unavailable_history=False,
    )
    assert len(shared) == 1
    assert [row["status"] for row in shared_outcomes] == [
        "selected_for_dispatch",
        "not_found_or_inaccessible",
        "selected_for_dispatch",
        "selected_for_dispatch",
    ]
    assert shared_outcomes[2]["span"] == span
    assert shared_outcomes[3]["span"] == span
    assert shared[0][1]["investigator_output"]["reasoning_steps"][0]["argument"] == extract
    # A later query match cannot silently replace the source previously
    # bound to this causal request on the Investigator wire.
    competitor = {**history, "id": "earlier-sorting-competitor"}
    _, bound_outcomes = select_requested_history(
        [{**query, "_bound_artifact_id": "late"}],
        [("own", competitor), ("own", history)],
        unavailable_history=False,
    )
    assert bound_outcomes[0]["artifact_id"] == "late"
    assert "_bound_artifact_id" not in bound_outcomes[0]
    supplied = {"prior_artifacts": [rows[0][1]], "context_retrieval_results": outcomes}
    reconcile_retrieval_results(supplied)
    assert outcomes[0]["status"] == "selected_for_dispatch"
    supplied["prior_artifacts"][0]["investigator_output"]["reasoning_steps"][0]["argument"] = (
        extract.replace("witness", "changed")
    )
    reconcile_retrieval_results(supplied)
    assert outcomes[0]["status"] == "omitted_dispatch_budget"

    authority = {
        "research_context_version": 3,
        "project_id": "p",
        "strategy_id": "s",
        "id": "session",
    }
    obligation = {
        "obligation_id": "obligation",
        "status": "unresolved",
        "source_artifact_availability": "pointer_only_original_not_supplied",
        "source_artifact_ids": ["late", "foreign"],
        "source_refs": [
            {
                "project_id": "p",
                "strategy_id": owner,
                "session_id": "session",
                "artifact_id": identifier,
            }
            for owner, identifier in (("s", "late"), ("other", "foreign"))
        ],
    }
    ledger_context = {"obligation_ledger": [obligation]}
    left = ledger_history_requests(authority, ledger_context, [], "investigator", 2)
    right = ledger_history_requests(authority, ledger_context, [], "skeptic", 2)
    assert len(left) == len(right) == 1
    assert left[0]["target"] == "late"
    assert right[0]["request_id"] == left[0]["request_id"]
    assert right[0]["paired_replay"] is True
    assert not ledger_history_requests(authority, ledger_context, left, "skeptic", 2)

    record = {"mode": "api_key", "model": "gpt-6.1-sol", "reasoning_effort": "high"}
    payload = sessions._role_request_payload(record, "investigator", {"problem": 'λ"\\'})
    encoded = sessions._serialized_role_request(payload)
    # The private gateway forwards its decoded payload using httpx json=.
    # Compare the actual encoder, without making a network request.
    worker_payload = sessions._role_request_payload(
        {**record, "mode": "chatgpt"}, "investigator", {"problem": 'λ漢字"\\'}
    )
    assert httpx.Request(
        "POST", "https://example.invalid", json=worker_payload
    ).content == sessions._serialized_role_request(worker_payload)
    audit = sessions._role_input_audit(record, "investigator", {"problem": 'λ"\\'}, None)
    assert audit["request_body_bytes"] == len(encoded)
    assert audit["request_body_byte_limit"] >= len(encoded)
    # Same scientific schema and safeguards, less repeated procedural prose.
    # The profile is frozen in the session record, not injected by context.
    base_context = {
        "current_peer_access": {},
        "scheduler_version": 2,
        "research_method_version": sessions.RESEARCH_METHOD_VERSION,
        "session_settings": {"supervisor_mode": "light"},
    }
    prior_record = {**record, "agent_role_policy_version": 2}
    lean_record = {
        **prior_record,
        "research_instruction_profile": sessions.LEAN_INSTRUCTION_PROFILE,
    }
    for role in ("investigator", "skeptic"):
        old = sessions._role_request_payload(prior_record, role, base_context)
        lean = sessions._role_request_payload(lean_record, role, base_context)
        assert len(lean["instructions"].encode()) < 0.85 * len(old["instructions"].encode())
        assert lean["text"] == old["text"]
        assert lean["input"] == old["input"]
        assert "independent substantive ideas" in lean["instructions"]
        assert "without manufacturing objections" in lean["instructions"]
        assert "unchanged obligations" in lean["instructions"]
        assert "Never treat absence" in lean["instructions"]
        assert "inspect every selected source" not in lean["instructions"]
        assert "Address every supplied intervention" not in lean["instructions"]
        supplied = {
            **base_context,
            "approved_continuation": {"sources": [{"artifact_id": "a", "artifact": {"id": "a"}}]},
            "human_guidance": [{"intervention_id": "h"}],
            "prior_session_failure_attempt_ids": ["f"],
        }
        prompt = sessions._role_request_payload(lean_record, role, supplied)["instructions"]
        assert "inspect every selected source" in prompt
        assert "Address every supplied intervention" in prompt
        assert "Never infer or invent attempt IDs" in prompt
        assert "SHA-256 of exact displayed stdout/stderr" in prompt
        assert (
            sessions._role_request_payload(
                prior_record, role, {**base_context, "research_instruction_profile": "lean-v1"}
            )["instructions"]
            == old["instructions"]
        )
    legacy_schema = payload["text"]["format"]["schema"]
    assert "context_requests" not in legacy_schema["properties"]
    updated = sessions._role_request_payload(
        record, "investigator", {"problem": "small", "current_peer_access": {}}
    )
    assert "context_requests" in updated["text"]["format"]["schema"]["properties"]
    with patch.object(sessions, "MAX_AGENT_DISPATCH_HEADROOM_BYTES", 100):
        try:
            sessions._role_request_payload(
                record, "investigator", {"problem": "small", "current_peer_access": {}}
            )
        except sessions.ResearchContextLimitError as exc:
            assert "including instructions and schema" in str(exc)
        else:
            raise AssertionError("The serialized request envelope exceeded its guard")
    assert "continuation_reviews" not in updated["text"]["format"]["schema"]["properties"]
    assert "human_guidance_reviews" not in updated["text"]["format"]["schema"]["properties"]

    # Exercise the production context assembler, catalog and serialized request.
    history = [
        {
            "id": f"history-{i}",
            "strategy_id": "s",
            "sequence": i,
            "claim_or_question": f"Saved mathematical finding {i}",
            "method": "Exact method " * 400,
        }
        for i in range(1, 20)
    ]
    history[-1]["skeptic_output"] = {
        "response": "Complete next research proposal. " * 250,
        "context_requests": [{"kind": "historical_artifact", "target": "history-1"}],
    }
    live = {
        **record,
        "id": "session",
        "strategy_id": "s",
        "strategy_title": "Mathematical approach",
        "strategy_text": "Investigate a boundary",
        "current_question": "Test the newest candidate",
        "problem": "Establish the scope of the theorem.",
        "research_context_version": 3,
        "scheduler_version": 2,
        "session_number": 2,
        "artifacts": history,
        "prior_session_findings": [],
        "prior_session_failures": [],
        "prior_session_obligations": [],
        "strategy_snapshot": [],
    }
    with patch.object(sessions, "MAX_CONTEXT_ARTIFACTS", 4):
        first = sessions._agent_context(live, "investigator", 20)
        assert first["previous_skeptic_output"] == history[-1]["skeptic_output"]
        assert first["context_retrieval_results"][0]["status"] == "selected_for_dispatch"
        assert "history-1" in first["context_artifact_ids"]
        assert first["context_manifest"]["final_evidence_selection"]["own"]["extract"]["count"] > 0
        assert "history-1" not in first["context_manifest"]["final_evidence_selection"]["own"].get(
            "omitted", {}
        ).get("ids", [])
        audit = sessions._role_input_audit(live, "investigator", first, None)
        assert audit["context_retrieval_outcomes"][0]["request_id"]
        assert "target" not in audit["context_retrieval_outcomes"][0]
        assert sessions._agent_context(deepcopy(live), "investigator", 20) == first
        changed = deepcopy(live)
        changed["artifacts"][0]["method"] = "A materially different saved version."
        changed["steps"] = [
            {
                "strategy_id": "s",
                "role": "investigator",
                "cycle": 20,
                "provider_input_audit": audit,
            }
        ]
        unavailable_audit = deepcopy(audit)
        unavailable_result = unavailable_audit["context_retrieval_outcomes"][0]
        unavailable_result.pop("source_digest")
        unavailable_result["status"] = "history_unavailable"
        changed["steps"].insert(
            0, {**changed["steps"][0], "provider_input_audit": unavailable_audit}
        )
        first_available = deepcopy(live)
        first_available["steps"] = changed["steps"][:1]
        assert (
            sessions._agent_context(first_available, "investigator", 20)[
                "context_retrieval_results"
            ][0]["status"]
            == "selected_for_dispatch"
        )
        retry = sessions._agent_context(changed, "investigator", 20)
        assert retry["context_retrieval_results"][0]["status"] == (
            "source_changed_since_previous_attempt"
        )

    live["pending_investigation"] = {
        "claim": "A scoped claim",
        "method": "A complete current method.",
        "reasoning_steps": [{"argument": "Full derivation. " * 2500}],
        "python_code": "x = 1",
    }
    live["steps"] = [
        {"id": "accepted-step", "role": "investigator", "cycle": 20, "strategy_id": "s"}
    ]
    skeptic_context = sessions._agent_context(live, "skeptic", 20)
    assert skeptic_context["investigator_output"] == live["pending_investigation"]
    assert skeptic_context["current_peer_access"]["status"] == "complete_saved_output_supplied"
    assert skeptic_context["current_peer_access"]["step_citable"] is True
    assert sessions._role_input_audit(live, "skeptic", skeptic_context, None)["request_body_bytes"]
    # Actual wire pressure: optional history gives way to the entire peer,
    # including Unicode/escaped material and exact request accounting.
    pressure = deepcopy(live)
    pressure["artifacts"][-1]["skeptic_output"]["response"] = 'λ"\\' * 2_500
    pressure["artifacts"][-1]["skeptic_output"]["context_requests"] = []
    baseline = sessions._agent_context(pressure, "investigator", 20)
    baseline_audit = sessions._role_input_audit(pressure, "investigator", baseline, None)
    bound = baseline_audit["request_body_bytes"] - 4_000
    with patch.object(sessions, "MAX_AGENT_DISPATCH_HEADROOM_BYTES", bound):
        smaller = sessions._agent_context(pressure, "investigator", 20)
        assert smaller["previous_skeptic_output"] == baseline["previous_skeptic_output"]
        smaller_audit = sessions._role_input_audit(pressure, "investigator", smaller, None)
        assert smaller_audit["request_body_bytes"] <= bound
    with patch.object(sessions, "MAX_AGENT_DISPATCH_HEADROOM_BYTES", 1_000):
        try:
            sessions._agent_context(pressure, "investigator", 20)
        except sessions.ResearchContextLimitError:
            pass
        else:
            raise AssertionError("Unfit protected peer must fail before dispatch")

    # This runs against PURPLE's actual service after integration, not a
    # fabricated provider response or live acquisition.
    if find_spec("sigma.research_source_quality") is not None:
        from hashlib import sha256

        quality = import_module("sigma.research_source_quality")
        source_text = "The saved spectral boundary is a conditional mathematical claim."
        frozen = deepcopy(live)
        frozen["optional_external_evidence"] = [
            {
                "id": "saved-source",
                "status": "retrieved",
                "excerpt": source_text,
                "excerpt_sha256": sha256(source_text.encode()).hexdigest(),
                "content_sha256": "a" * 64,
            }
        ]
        frozen["artifacts"][-1]["skeptic_output"]["context_requests"] = [
            {"kind": "external_evidence", "target": "spectral boundary"}
        ]
        supplied = sessions._agent_context(frozen, "investigator", 20)
        passage = supplied["retrieved_source_passages"][0]
        assert supplied["context_retrieval_results"][0]["status"] == "available"
        assert quality.passage_permissions(supplied, record=frozen) == {passage["id"]}
        supplied_audit = sessions._role_input_audit(frozen, "investigator", supplied, None)
        with patch.object(
            sessions,
            "MAX_AGENT_DISPATCH_HEADROOM_BYTES",
            supplied_audit["request_body_bytes"] - 2000,
        ):
            compacted = sessions._agent_context(frozen, "investigator", 20)
        assert quality.passage_permissions(compacted, record=frozen) == {passage["id"]}
        assert not quality.passage_permissions(supplied)
        request_target = (
            f"source-extract:{passage['source_id']}:{passage['content_sha256']}:"
            f"{passage['extract_sha256']}:0"
        )
        extract = deepcopy(frozen)
        extract["artifacts"][-1]["skeptic_output"]["context_requests"] = [
            {"kind": "external_evidence", "target": request_target}
        ]
        extract_context = sessions._agent_context(extract, "investigator", 20)
        extract_result = extract_context["context_retrieval_results"][0]
        assert extract_result["status"] == "available"
        assert extract_result["source_access"]["extract_sha256"] == passage["extract_sha256"]
        cited: dict[str, Any] = {
            "basis_passage_ids": [passage["id"]],
            "claimed_inspected_passage_ids": [passage["id"]],
        }
        sessions._validate_role_passage_basis(cited, supplied, frozen)
        assert cited["passage_basis"]["inspection_status"] == "model_reported"
        assert cited["passage_basis"]["independently_verified"] is False
        try:
            sessions._validate_role_passage_basis(
                {"claimed_inspected_passage_ids": [passage["id"]]}, supplied, frozen
            )
        except sessions.ProjectError:
            pass
        else:
            raise AssertionError("Inspection without a cited and supplied passage was accepted")
        assert (
            quality.claim_basis({"basis_passage_ids": [passage["id"]]}, supplied, record=frozen)[
                "inspection_status"
            ]
            == "unknown"
        )
        tampered = deepcopy(supplied)
        tampered["retrieved_source_passages"][0]["text"] = "untrusted substitution"
        reconcile_retrieval_results(tampered, record=frozen)
        assert not tampered["retrieved_source_passages"]
        assert tampered["context_retrieval_results"][0]["status"] == ("omitted_or_invalid_passage")
        changed_source = deepcopy(frozen)
        changed_text = source_text + " A new version."
        changed_source["optional_external_evidence"][0].update(
            excerpt=changed_text,
            excerpt_sha256=sha256(changed_text.encode()).hexdigest(),
            content_sha256="b" * 64,
        )
        first_missing = deepcopy(supplied_audit)
        first_missing_result = first_missing["context_retrieval_outcomes"][0]
        first_missing_result.pop("source_digest")
        first_missing_result.update(status="missing", passage_ids=[])
        changed_source["steps"] = [
            {
                "strategy_id": "s",
                "role": "investigator",
                "cycle": 20,
                "provider_input_audit": observed_audit,
            }
            for observed_audit in (first_missing, supplied_audit)
        ]
        rejected = sessions._agent_context(changed_source, "investigator", 20)
        assert rejected["context_retrieval_results"][0]["status"] == (
            "source_changed_since_previous_attempt"
        )
        assert not rejected.get("retrieved_source_passages")
    # Stable components are comparable offline; this does not assert a cache hit.
    stable_context = {"problem": "one", "current_peer_access": {}}
    first_audit = sessions._role_input_audit(record, "investigator", stable_context, None)
    second_audit = sessions._role_input_audit(
        record, "investigator", {**stable_context, "problem": "two"}, None
    )
    assert first_audit["request_body_sha256"] != second_audit["request_body_sha256"]
    assert (
        first_audit["stable_instruction_schema_sha256"]
        == second_audit["stable_instruction_schema_sha256"]
    )
    duplicate = {"id": "source", "excerpt": "A definition."}
    notes = {
        "context_manifest": {},
        "uploaded_project_evidence": [duplicate, deepcopy(duplicate), {**duplicate, "id": "other"}],
    }
    deduplicate_dispatch_notes(notes)
    assert len(notes["uploaded_project_evidence"]) == 2
    assert notes["context_manifest"]["exact_duplicate_source_rows_removed"] == 1
    shared = ("An exact derived mathematical assumption, independently attributed. " * 3).strip()
    pooled = deepcopy(live)
    pooled["artifacts"][0]["assumptions"] = [shared]
    pooled["artifacts"][-2]["assumptions"] = [shared, shared + " distinct"]
    pooled["artifacts"][-1]["skeptic_output"]["context_requests"] = []
    from hashlib import sha256 as source_sha256

    excerpt = "A separately attributed exact evidence excerpt. " * 12
    pooled["uploaded_project_evidence"] = [
        {"id": "source-a", "excerpt": excerpt, "sha256": "a" * 64},
        {"id": "source-b", "excerpt": excerpt + "distinct", "sha256": "b" * 64},
    ]
    pooled["research_method_sources"] = {
        "sources": [
            {
                "id": "method-a",
                "url": "https://example.invalid/method",
                "retrieval": {
                    "status": "retrieved",
                    "excerpt": excerpt,
                    "excerpt_sha256": source_sha256(excerpt.encode()).hexdigest(),
                    "content_sha256": "c" * 64,
                },
            }
        ]
    }
    with patch.object(sessions, "MAX_CONTEXT_ARTIFACTS", 30):
        packet = sessions._agent_context(pooled, "investigator", 20)
    assert shared in packet.get("dispatch_note_text_pool", {}).values()
    assert packet["previous_skeptic_output"] == pooled["artifacts"][-1]["skeptic_output"]
    assert "history-1" in packet["context_artifact_ids"]
    assert "history-18" in packet["context_artifact_ids"]
    assert pooled["artifacts"][0]["assumptions"] == [shared]
    upload = packet["uploaded_project_evidence"][0]
    method = packet["methodology_source_material"][0]
    assert upload["id"] == "source-a" and method["id"] == "method-a"
    assert upload["excerpt"] == method["retrieval"]["excerpt"]
    assert resolve_dispatch_source_excerpt(packet, upload["excerpt"]) == excerpt
    assert packet["uploaded_project_evidence"][1]["excerpt"] == excerpt + "distinct"
    assert pooled["uploaded_project_evidence"][0]["excerpt"] == excerpt
    assert method["retrieval"]["content_sha256"] == "c" * 64
    pooled_audit = sessions._role_input_audit(pooled, "investigator", packet, None)
    assert (
        pooled_audit["final_dispatch_inventory"]["prior_artifacts"]["entries"]["history-1"][
            "status"
        ]
        == "extract"
    )
    assert "context_requests" in sessions._potential_truncation_fields(
        "investigator",
        {"context_requests": [{"kind": "historical_query", "target": "one"}] * 2},
        context_version=3,
    )
    _test_parked_history_recheck(live)
    _test_peer_restoration(live)
    _test_final_note_pool()
    if find_spec("sigma.research_source_quality") is not None:
        _test_trusted_passage_pool(live)
        _test_paired_cited_passages(live)
    asyncio.run(_test_personal_gateway_wire(live))
    _run_paired_acceptance()
    asyncio.run(_test_optional_preflight(live))
    print("PASS Wave 2 context peer protection, relevance, retrieval and wire guard")


def _test_parked_history_recheck(live: dict[str, Any]) -> None:
    """A silent pair must retain every exact earlier blocked causal dependency."""
    record = deepcopy(live)
    record["project_id"] = "project"
    record["adaptive_schedule_version"] = "adaptive-schedule-v1"
    record["turns_per_round"] = 3
    record["research_round_limit"] = 9
    targets = ["newly-available", "second-available"]
    record["artifacts"][-1]["skeptic_output"]["context_requests"] = [
        {"kind": "historical_artifact", "target": target} for target in targets
    ]
    basis_context = sessions._agent_context(record, "investigator", 20)
    blocked = basis_context["context_retrieval_results"]
    assert len(blocked) == 2
    assert all(row["status"] == "not_found_or_inaccessible" for row in blocked)
    assert all(row["dependency_outcome"] == "absent_or_inaccessible" for row in blocked)
    audit = sessions._role_input_audit(record, "investigator", basis_context, None)
    audit["status"] = "provider_response_received"
    skeptic_context = sessions._agent_context(record, "skeptic", 20)
    skeptic_audit = sessions._role_input_audit(record, "skeptic", skeptic_context, None)
    skeptic_audit["status"] = "provider_response_received"
    record["steps"] = [
        {
            "id": f"{prefix}20",
            "role": role,
            "cycle": 20,
            "strategy_id": "s",
            "status": "completed",
            "provider_input_audit": saved,
        }
        for prefix, role, saved in (
            ("i", "investigator", audit),
            ("s", "skeptic", skeptic_audit),
        )
    ]
    record["artifacts"].append(
        {
            "id": "pair20",
            "strategy_id": "s",
            "project_id": "project",
            "session_id": record["id"],
            "strategy_cycle": 20,
            "sequence": 20,
            "skeptic_output": {"response": "The required evidence is still absent."},
            "iteration_checkpoint": {
                "investigator_step_id": "i20",
                "skeptic_step_id": "s20",
            },
        }
    )
    for prefix, role in (("i", "investigator"), ("s", "skeptic")):
        silent = sessions._agent_context(record, role, 21)
        assert not silent.get("context_retrieval_results")
        saved = sessions._role_input_audit(record, role, silent, None)
        saved["status"] = "provider_response_received"
        record["steps"].append(
            {
                "id": f"{prefix}21",
                "role": role,
                "cycle": 21,
                "strategy_id": "s",
                "status": "completed",
                "provider_input_audit": saved,
            }
        )
    record["artifacts"].append(
        {
            "id": "pair21",
            "strategy_id": "s",
            "sequence": 21,
            "skeptic_output": {"response": "The old prerequisites remain unresolved."},
        }
    )
    conditions = sorted(
        (
            {
                "dependency_id": row["dependency_key"],
                "condition_fingerprint": row["condition_fingerprint"],
                "description": "Changed saved evidence",
            }
            for row in blocked
        ),
        key=lambda row: row["dependency_id"],
    )
    record["strategy_runs"] = [
        {
            "strategy_id": "s",
            "adaptive_schedule": {
                "state": "parked",
                "cycle": 21,
                "basis_step_ids": ["i21", "s21"],
                "reopening": conditions[0],
                "reopening_dependencies": conditions,
            },
        }
    ]
    missing = sessions._agent_context(record, "investigator", 22)
    outcomes = missing["context_retrieval_results"]
    assert len(outcomes) == 2
    assert all(row["dependency_recheck"] is True and row["origin_cycle"] == 19 for row in outcomes)
    assert {row["request_id"] for row in outcomes} == {row["request_id"] for row in blocked}
    assert {row["condition_fingerprint"] for row in outcomes} == {
        row["condition_fingerprint"] for row in blocked
    }
    for target in targets:
        record["artifacts"].insert(
            0,
            {
                "id": target,
                "strategy_id": "s",
                "project_id": "project",
                "session_id": record["id"],
                "sequence": 0,
                "method": f"An exact saved finite arithmetic witness: {target}.",
            },
        )
    recovered = sessions._agent_context(record, "investigator", 22)
    delivered = recovered["context_retrieval_results"]
    assert len(delivered) == 2
    assert all(row["status"] == "selected_for_dispatch" for row in delivered)
    assert {row["dependency_key"] for row in delivered} == {
        row["dependency_key"] for row in blocked
    }
    assert not {row["condition_fingerprint"] for row in delivered}.intersection(
        row["condition_fingerprint"] for row in blocked
    )
    assert {
        row["id"] for row in recovered["prior_artifacts"] if row.get("retrieval_requested")
    } == set(targets)
    restarted = json.loads(json.dumps(record))
    assert sessions._agent_context(restarted, "investigator", 22) == recovered
    record["strategy_runs"][0]["adaptive_schedule"]["state"] = "reopened"
    wire = sessions._agent_context(record, "investigator", 22)
    assert wire["context_retrieval_results"] == delivered
    receipt = sessions._role_input_audit(record, "investigator", wire, None)
    receipt["status"] = "provider_response_received"
    sessions._expand_role_input_audit(receipt)
    serialized = receipt["request_body"]["input"]
    if isinstance(serialized, list):
        serialized = serialized[0]["content"]
    assert json.loads(serialized)["context_retrieval_results"] == delivered
    record["steps"].append(
        {
            "id": "i22",
            "role": "investigator",
            "cycle": 22,
            "strategy_id": "s",
            "status": "completed",
            "provider_input_audit": receipt,
        }
    )
    paired = sessions._agent_context(record, "skeptic", 22)
    assert {
        (row["dependency_key"], row["source_digest"], row["condition_fingerprint"])
        for row in paired["context_retrieval_results"]
    } == {
        (row["dependency_key"], row["source_digest"], row["condition_fingerprint"])
        for row in delivered
    }
    with patch("sigma.research_context_access.MAX_HISTORY_REQUESTS", 1):
        constrained = sessions._agent_context(record, "investigator", 22)
    assert [row["status"] for row in constrained["context_retrieval_results"]] == [
        "selected_for_dispatch",
        "omitted_request_budget",
    ]
    corrupt = deepcopy(record)
    for step in corrupt["steps"][:2]:
        step["provider_input_audit"]["request_body_compressed"] = "invalid"
    assert not role_retrieval_requests(
        corrupt, "investigator", 22, decode_audit=sessions._expand_role_input_audit
    )
    corrupt_context = sessions._agent_context(corrupt, "investigator", 22)
    unavailable = corrupt_context["context_manifest"]["historical_dependency_recheck"]
    assert unavailable["status"] == "no_authorized_saved_historical_request"
    assert unavailable["unresolved_count"] == 2
    foreign = deepcopy(record)
    foreign["project_id"] = "foreign"
    assert not role_retrieval_requests(
        foreign, "investigator", 22, decode_audit=sessions._expand_role_input_audit
    )


def _test_peer_restoration(live: dict[str, Any]) -> None:
    original = deepcopy(live)
    original["project_id"] = "project"
    original["turns_per_round"] = 3
    original["research_round_limit"] = 9
    branch = {
        "strategy_id": "s",
        "strategy_title": "Own strategy",
        "strategy_text": "Investigate the scope.",
        "current_question": "Review the evidence.",
        "pending_investigation": live["pending_investigation"],
    }
    peer_branch = {"strategy_id": "peer"}
    original["strategy_runs"] = [branch, peer_branch]
    peer = {
        "id": "peer-older",
        "project_id": "project",
        "session_id": original["id"],
        "strategy_id": "peer",
        "sequence": 1,
        "claim_or_question": "An exact independent peer claim",
        "method": "A constructive proof attempt.",
        "investigator_output": {
            "claim": "A peer claim",
            "method": "Full original method.",
            "reasoning_steps": [{"argument": "Complete peer derivation."}],
        },
        "skeptic_output": {"response": "Complete peer critique."},
    }
    latest = {**deepcopy(peer), "id": "peer-latest", "sequence": 2}
    previous = deepcopy(original)
    previous["artifacts"] = [*previous["artifacts"][:-1], peer, latest]
    with patch.object(sessions, "MAX_PEER_CONTEXT_ARTIFACTS", 1):
        origin = sessions._portfolio_context(previous, branch, "skeptic", 19)
        assert "peer-older" in origin["context_manifest"]["omitted_peer_evidence"]["artifact_ids"]
        audit = sessions._role_input_audit(previous, "skeptic", origin, None)
        original["artifacts"][-1]["skeptic_output"]["context_requests"] = [
            {"kind": "peer_artifact", "target": "peer-older"}
        ]
        original["artifacts"].extend([peer, latest])
        original["steps"] = [
            {
                "id": "origin-skeptic",
                "strategy_id": "s",
                "role": "skeptic",
                "cycle": 19,
                "status": "completed",
                "provider_input_audit": audit,
            }
        ]
        branch["pending_investigation"] = None
        result = sessions._portfolio_context(original, branch, "investigator", 20)
        assert result["context_retrieval_results"][0]["status"] == "selected_for_dispatch"
        assert result["evidence_catalog"]["peer"]["peer-older"]["availability"] == "complete"
        assert result["evidence_catalog"]["peer"]["peer-older"]["closure_argument"]
        restored = next(
            row for row in result["other_strategy_evidence"] if row["artifact_id"] == "peer-older"
        )
        assert restored["investigator_output"] == peer["investigator_output"]
        assert restored["skeptic_output"] == peer["skeptic_output"]
        assert "peer-older" not in result["context_artifact_ids"]
        resumed = sessions._portfolio_context(deepcopy(original), branch, "investigator", 20)
        assert resumed == result
        # The paired Skeptic independently receives the same exact peer
        # argument even if its Investigator makes no new retrieval request.
        paired_record = deepcopy(original)
        investigator_audit = sessions._role_input_audit(paired_record, "investigator", result, None)
        investigator_audit["status"] = "provider_response_received"
        paired_record["steps"].append(
            {
                "id": "paired-investigator",
                "strategy_id": "s",
                "role": "investigator",
                "cycle": 20,
                "status": "completed",
                "provider_input_audit": investigator_audit,
            }
        )
        paired_branch = {**branch, "pending_investigation": live["pending_investigation"]}
        paired_context = sessions._portfolio_context(paired_record, paired_branch, "skeptic", 20)
        paired_result = paired_context["context_retrieval_results"][0]
        assert paired_result["status"] == "selected_for_dispatch"
        assert paired_result["request_id"] == result["context_retrieval_results"][0]["request_id"]
        paired_peer = next(
            row
            for row in paired_context["other_strategy_evidence"]
            if row["artifact_id"] == "peer-older"
        )
        assert paired_peer["investigator_output"] == peer["investigator_output"]
        assert paired_peer["skeptic_output"] == peer["skeptic_output"]
        # The exact historical dependency can be unavailable to only one role.
        with patch("sigma.research_context_access.MAX_HISTORY_RESULT_BYTES", 1):
            constrained = sessions._portfolio_context(paired_record, paired_branch, "skeptic", 20)
        assert constrained["context_retrieval_results"][0]["status"] == "omitted_result_budget"
        assert not any(
            row.get("retrieval_requested") and row.get("artifact_id") == "peer-older"
            for row in constrained["other_strategy_evidence"]
        )
        changed = deepcopy(original)
        changed["artifacts"][-2]["investigator_output"]["method"] = "Changed source version."
        stale = sessions._portfolio_context(changed, branch, "investigator", 20)
        assert stale["context_retrieval_results"][0]["status"] == "peer_source_changed"
        retracted = deepcopy(original)
        retracted["artifacts"][-2]["retracted_by_artifact_ids"] = ["peer-latest"]
        denied = sessions._portfolio_context(retracted, branch, "investigator", 20)
        assert denied["context_retrieval_results"][0]["status"] == "peer_retracted_or_incomplete"
        wrong = deepcopy(original)
        wrong["artifacts"][-2]["strategy_id"] = "unapproved"
        denied = sessions._portfolio_context(wrong, branch, "investigator", 20)
        assert denied["context_retrieval_results"][0]["status"] == "peer_missing_or_inaccessible"
        unknown = deepcopy(original)
        unknown["artifacts"][18]["skeptic_output"]["context_requests"][0]["target"] = "unknown"
        denied = sessions._portfolio_context(unknown, branch, "investigator", 20)
        assert denied["context_retrieval_results"][0]["status"] == "peer_scope_denied"


async def _test_optional_preflight(live: dict[str, Any]) -> None:
    from sigma import research_supplied_evidence

    saved = deepcopy(live)
    saved.update(
        {
            "project_id": "project",
            "status": "running",
            "cycle_limit": 21,
            "strategy_runs": [
                {
                    "strategy_id": "s",
                    "cycle": 19,
                    "status": "running",
                    "current_question": "Find source material.",
                }
            ],
        }
    )
    saved["artifacts"][-1]["skeptic_output"]["context_requests"] = [
        {"kind": "external_evidence", "target": "https://example.invalid/source"}
    ]
    saved["steps"] = []
    lock = asyncio.Lock()
    order: list[str] = []

    async def service(*args: Any, port: research_supplied_evidence.EvidenceIOPort) -> None:
        assert not lock.locked()
        assert isinstance(port, research_supplied_evidence.EvidenceIOPort)
        assert port.read is sessions._read
        assert port.save is sessions._save
        assert port.resolve_requests is sessions.role_retrieval_requests
        order.append("advisory")

    async def auth() -> None:
        assert order == ["advisory"]
        raise RuntimeError("offline stop before provider")

    with (
        patch.object(sessions, "_read", side_effect=lambda *_: deepcopy(saved)),
        patch.object(sessions, "_portfolio_context", return_value={}),
        patch.object(sessions, "_snapshot", return_value=(object(), None)),
        patch.object(sessions, "_same_session_project", return_value=True),
        patch.object(sessions, "auth_context", new=AsyncMock(side_effect=auth)),
        patch.object(
            research_supplied_evidence,
            "service_optional_role_evidence",
            new=AsyncMock(side_effect=service),
            create=True,
        ) as adapter,
    ):
        try:
            await sessions._portfolio_role_call(
                "session", "unused", "s", "investigator", 20, asyncio.Semaphore(1), lock
            )
        except sessions.ProjectError as exc:
            assert "offline stop before provider" in str(exc)
        else:
            raise AssertionError("Offline preflight did not stop")
        adapter.assert_awaited_once_with(
            "unused", "session", "s", "investigator", 20, lock, port=sessions._evidence_io_port()
        )

    if hasattr(research_supplied_evidence, "service_optional_role_evidence"):
        # Combined-tree test: invoke the real adapter from the actual scheduler,
        # but deny authority and stop before credential/provider access.
        def save(_path: str, record: dict[str, Any]) -> None:
            saved.clear()
            saved.update(deepcopy(record))

        with (
            patch.object(sessions, "_read", side_effect=lambda *_: deepcopy(saved)),
            patch.object(sessions, "_save", side_effect=save),
            patch.object(sessions, "_portfolio_context", return_value={}),
            patch.object(sessions, "_snapshot", return_value=(object(), None)),
            patch.object(sessions, "_same_session_project", return_value=True),
            patch.object(research_supplied_evidence, "_optional_authority", return_value=None),
            patch.object(research_supplied_evidence, "acquire_external_evidence") as acquisition,
            patch.object(
                sessions, "auth_context", new=AsyncMock(side_effect=RuntimeError("offline stop"))
            ),
        ):
            for _ in range(2):
                try:
                    await sessions._portfolio_role_call(
                        "session", "unused", "s", "investigator", 20, asyncio.Semaphore(1), lock
                    )
                except sessions.ProjectError:
                    pass
            acquisition.assert_not_called()
            outcomes = saved["optional_external_evidence_requests"]
            assert len(outcomes) == 1
            assert outcomes[0]["status"] == "unavailable"
            assert outcomes[0]["reason"] == "trusted_authority_unavailable"


def _test_final_note_pool() -> None:
    """New portfolio rows join the pool without rewriting any saved original."""
    text = "Define a boundary with an explicit ordered domain and excluded endpoint. " * 3
    original = {
        "id": "old",
        "claim_or_question": "First derivation",
        "assumptions": [text],
        "definitions": [text, text + " Distinct endpoint."],
    }
    context: dict[str, Any] = {"context_manifest": {}, "prior_artifacts": [deepcopy(original)]}
    pool_dispatch_notes(context)
    context["other_strategy_evidence"] = [
        {"artifact_id": "peer", "claim_or_question": "Second derivation", "definitions": [text]}
    ]
    pool_dispatch_notes(context)
    assert list(context["dispatch_note_text_pool"].values()) == [text]
    alias = context["prior_artifacts"][0]["assumptions"][0]
    assert context["other_strategy_evidence"][0]["definitions"] == [alias]
    assert context["prior_artifacts"][0]["definitions"] == [alias, text + " Distinct endpoint."]
    assert original["assumptions"] == [text]


def _test_trusted_passage_pool(live: dict[str, Any]) -> None:
    """Actual trusted sources with equal bytes, distinct IDs and distinct source versions."""
    quality = import_module("sigma.research_source_quality")
    record = deepcopy(live)
    text = "Define the spectral interval with an explicit endpoint and a fixed orientation. " * 4
    digest = hashlib.sha256(text.encode()).hexdigest()
    record["optional_external_evidence"] = [
        {
            "id": identifier,
            "status": "retrieved",
            "excerpt": text,
            "excerpt_sha256": digest,
            "content_sha256": version,
        }
        for identifier, version in (("source-one", "a" * 64), ("source-two", "b" * 64))
    ]
    record["uploaded_project_evidence"] = [
        {"id": "near", "excerpt": text + " Distinct orientation.", "sha256": "c" * 64}
    ]
    record["artifacts"][-1]["skeptic_output"]["context_requests"] = [
        {
            "kind": "external_evidence",
            "target": f"source-extract:{row['id']}:{row['content_sha256']}:{digest}:0",
        }
        for row in record["optional_external_evidence"]
    ]
    before = deepcopy(record)
    context = sessions._agent_context(record, "investigator", 20)
    passages = context["retrieved_source_passages"]
    assert len(passages) == 2
    assert {row["source_id"] for row in passages} == {"source-one", "source-two"}
    assert {row["content_sha256"] for row in passages} == {"a" * 64, "b" * 64}
    ids = {row["id"] for row in passages}
    assert len(ids) == 2 and quality.passage_permissions(context, record=record) == ids
    alias = passages[0]["text"]
    assert isinstance(alias, dict) and set(alias) == {"$sigma_source_text"}
    assert all(row["text"] == row["context"] == alias for row in passages)
    assert resolve_dispatch_source_excerpt(context, alias) == text
    assert context["uploaded_project_evidence"][0]["excerpt"] == text + " Distinct orientation."
    assert context["previous_skeptic_output"] == before["artifacts"][-1]["skeptic_output"]
    assert record == before
    audit = sessions._role_input_audit(record, "investigator", context, None)
    sessions._expand_role_input_audit(audit)
    wire = json.loads(audit["request_body"]["input"])
    assert quality.passage_permissions(wire, record=record) == ids
    for identifier in ids:
        basis = quality.claim_basis({"basis_passage_ids": [identifier]}, wire, record=record)
        assert basis["cited_passage_ids"] == [identifier]
        assert basis["independently_verified"] is False
    tampered = deepcopy(wire)
    tampered["dispatch_source_text_pool"][alias["$sigma_source_text"]] = text + " changed"
    assert not quality.passage_permissions(tampered, record=record)
    dangling = deepcopy(wire)
    dangling.pop("dispatch_source_text_pool")
    assert not quality.passage_permissions(dangling, record=record)
    assert not quality.passage_permissions(wire)
    print("PASS trusted final-wire passage aliases retain independent source/version permission")


def _test_paired_cited_passages(live: dict[str, Any]) -> None:
    """Reproduce the two observed missing-span shapes on the exact role wire."""
    quality = import_module("sigma.research_source_quality")
    record = deepcopy(live)
    excerpt = (
        "opening sharedpremise ".ljust(1600, "a")
        + "middle sharedpremise ".ljust(1600, "b")
        + "final premise ".ljust(1600, "c")
        + "footer ".ljust(88, "d")
    )
    digest = hashlib.sha256(excerpt.encode()).hexdigest()
    source = {
        "id": "synthetic-document",
        "status": "retrieved",
        "excerpt": excerpt,
        "excerpt_sha256": digest,
        "content_sha256": "a" * 64,
    }
    record["uploaded_project_evidence"] = [source]
    record["current_question"] = "footer"
    prefix = f"source-extract:synthetic-document:{'a' * 64}:{digest}:"
    record["artifacts"][-1]["skeptic_output"]["context_requests"] = [
        {"kind": "external_evidence", "target": prefix + "0"},
        {"kind": "external_evidence", "target": prefix + "1600"},
    ]
    record["artifacts"][-1]["investigator_output"] = {
        "context_requests": [{"kind": "external_evidence", "target": prefix + "3200"}]
    }
    record["steps"] = []
    # Force the normal large-corpus pointer/seed policy on this small fixture,
    # without inflating real production budgets or storing a private document.
    with patch.object(sessions, "_large_source_corpus", return_value=True):
        investigator = sessions._agent_context(record, "investigator", 20)
        audit = sessions._role_input_audit(record, "investigator", investigator, None)
        audit["status"] = "provider_response_received"
        decoded = deepcopy(audit)
        sessions._expand_role_input_audit(decoded)
        wire = json.loads(decoded["request_body"]["input"])
        passages = {
            row["id"]: row for row in wire["retrieved_source_passages"] if row["start"] < 4800
        }
        # All substantive spans were actually on the Investigator wire.
        assert {row["start"] for row in passages.values()} == {0, 1600, 3200}
        record["steps"] = [
            {
                "id": "paired-i",
                "strategy_id": "s",
                "role": "investigator",
                "cycle": 20,
                "status": "completed",
                "provider_input_audit": audit,
            }
        ]
        record["pending_investigation"] = {
            "claim": "A conditional premise",
            "method": "Inspect exact saved evidence.",
            "reasoning_steps": [{"basis_passage_ids": list(passages)}],
        }
        # With no restoration, the paired role would see only the footer.
        with patch.object(sessions, "restore_paired_cited_passages"):
            original = sessions._agent_context(record, "skeptic", 20)
        assert {row["start"] for row in original["retrieved_source_passages"]} == {4800}
        before = deepcopy(record)
        skeptic = sessions._agent_context(record, "skeptic", 20)
        assert record == before
        actual = sessions._role_input_audit(record, "skeptic", skeptic, None)
        sessions._expand_role_input_audit(actual)
        body = sessions._serialized_role_request(actual["request_body"])
        assert hashlib.sha256(body).hexdigest() == actual["request_body_sha256"]
        received = json.loads(actual["request_body"]["input"])
        assert set(passages) <= quality.passage_permissions(received, record=record)
        assert all(
            row["status"] == "selected_for_dispatch"
            for row in received["paired_investigator_passage_access"]
        )
        for row in received["retrieved_source_passages"]:
            if row["id"] in passages:
                prior = passages[row["id"]]
                assert row["passage_sha256"] == prior["passage_sha256"]
                assert resolve_dispatch_source_excerpt(received, row["text"]) == (
                    resolve_dispatch_source_excerpt(wire, prior["text"])
                )
        # The second observed case has no newly selected span at all.
        one = deepcopy(record)
        opening = next(row["id"] for row in passages.values() if row["start"] == 0)
        one["pending_investigation"]["reasoning_steps"][0]["basis_passage_ids"] = [opening]
        with (
            patch.object(sessions, "_seed_large_source_passages"),
            patch.object(sessions, "restore_paired_cited_passages"),
        ):
            absent = sessions._agent_context(one, "skeptic", 20)
        assert not absent.get("retrieved_source_passages")
        with patch.object(sessions, "_seed_large_source_passages"):
            recovered = sessions._agent_context(one, "skeptic", 20)
        restored_audit = sessions._role_input_audit(one, "skeptic", recovered, None)
        sessions._expand_role_input_audit(restored_audit)
        restored_wire = json.loads(restored_audit["request_body"]["input"])
        assert quality.passage_permissions(restored_wire, record=one) == {opening}
        # No independent authorization after the source has been retracted.
        denied = deepcopy(record)
        denied["uploaded_project_evidence"][0]["retracted"] = True
        inaccessible = sessions._agent_context(denied, "skeptic", 20)
        assert not quality.passage_permissions(inaccessible, record=denied)
        assert all(
            row["status"] != "selected_for_dispatch"
            for row in inaccessible["paired_investigator_passage_access"]
        )
        missing = deepcopy(record)
        missing["steps"][0]["provider_input_audit"] = {}
        unavailable = sessions._agent_context(missing, "skeptic", 20)
        assert all(
            row["status"] == "investigator_wire_unavailable"
            for row in unavailable["paired_investigator_passage_access"]
        )
        assert not set(passages) & quality.passage_permissions(unavailable, record=missing)
        # Under real pressure, routine history goes first. If a cited
        # premise must then give way, retain independent counterevidence and
        # both kinds of explicit Skeptic inspection request.
        literal_rows = [
            {
                **row,
                "text": resolve_dispatch_source_excerpt(received, row["text"]),
                "context": resolve_dispatch_source_excerpt(received, row["context"]),
            }
            for row in received["retrieved_source_passages"]
            if row["id"] == opening or row["start"] == 4800
        ]
        footer = next(row["id"] for row in literal_rows if row["start"] == 4800)
        adverse = {
            "id": "counterexample",
            "coordinator_decision": "stop_decisive_counterexample",
            "method": "Independent contrary derivation " * 200,
        }
        requested = {
            "id": "skeptic-request",
            "retrieval_requested": True,
            "method": "Independent requested analysis " * 200,
        }
        balanced = {
            "current_peer_access": {"role": "investigator"},
            "context_manifest": {"sources": []},
            "prior_artifacts": [
                {"id": "routine", "method": "Routine history " * 500},
                adverse,
                requested,
            ],
            "retrieved_source_passages": literal_rows,
            "paired_investigator_passage_access": [
                {"passage_id": opening, "status": "selected_for_dispatch"}
            ],
            "context_retrieval_results": [{"status": "available", "passage_ids": [footer]}],
        }
        target = sessions._json_bytes(balanced) - 9000
        assert sessions.compact_dispatch_context(balanced, limit=target)
        assert balanced["prior_artifacts"][0]["evidence_availability"] == (
            "pointer_only_original_not_supplied"
        )
        assert balanced["prior_artifacts"][1:] == [adverse, requested]
        assert quality.passage_permissions(balanced, record=record) == {footer}
        assert balanced["context_retrieval_results"][0]["status"] == "available"
        assert balanced["paired_investigator_passage_access"][0]["status"] == (
            "omitted_dispatch_budget"
        )
        # Strict final compaction can still omit citations, but must say so.
        pressure = deepcopy(skeptic)
        sessions.compact_dispatch_context(pressure, limit=1)
        reconcile_retrieval_results(pressure, record=record)
        assert not set(passages) & quality.passage_permissions(pressure, record=record)
        assert all(
            row["status"] == "omitted_dispatch_budget"
            for row in pressure["paired_investigator_passage_access"]
        )
    print("PASS paired cited source passages on exact serialized role wire")


async def _test_personal_gateway_wire(live: dict[str, Any]) -> None:
    """Actual backend RPC and worker HTTP endpoint with strictly fake upstream."""
    import time

    from provider_replay import deny_network

    from sigma import ai_store, chatgpt_auth, cloud_auth, personal_inference

    record = deepcopy(live)
    record["mode"] = "chatgpt"
    record["problem"] = 'Distinguish λ, 漢字 and "quoted" \\ mathematical boundaries.'
    record["artifacts"][-1]["skeptic_output"]["response"] = 'λ漢字"\\' * 2500
    record["artifacts"][-1]["skeptic_output"]["context_requests"] = []
    baseline = sessions._agent_context(record, "investigator", 20)
    baseline_audit = sessions._role_input_audit(record, "investigator", baseline, None)
    bound = baseline_audit["request_body_bytes"] - 2000
    with patch.object(sessions, "MAX_AGENT_DISPATCH_HEADROOM_BYTES", bound):
        context = sessions._agent_context(record, "investigator", 20)
        audit = sessions._role_input_audit(record, "investigator", context, None)
        payload = sessions._role_request_payload(record, "investigator", context)
    assert context["previous_skeptic_output"] == baseline["previous_skeptic_output"]
    assert payload["text"]["format"]["strict"] is True
    assert audit["request_body_bytes"] <= bound
    assert audit["request_body_byte_limit"] == bound
    assert httpx.__version__ == "0.28.1"
    assert len(payload["text"]["format"]["schema"]["properties"]) > 5

    root = Path(__file__).resolve().parents[1] / "auth-poc"
    account_id = "fixture-personal-account"
    binding = hashlib.sha256(account_id.encode()).hexdigest()
    workspace, seed = "b" * 32, "c" * 64
    principal = cloud_auth.Principal("synthetic-subject", "fixture@example.test", "member")
    env = {
        "SIGMA_AUTH_POC_LAB": "1",
        "SIGMA_PERSONAL_SHARED_VAULT": "1",
        "SIGMA_PERSONAL_SHARED_MODE": "1",
        "SIGMA_AUTH_POC_RPC_SEED": seed,
    }
    with patch.dict(os.environ, env), patch.object(sys, "path", [str(root), *sys.path]):
        gateway = import_module("model_gateway")
    actual_bodies: list[bytes] = []
    rpc_bodies: list[bytes] = []
    real_client = httpx.AsyncClient

    class RecordingRPC(httpx.ASGITransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/response":
                rpc_bodies.append(await request.aread())
            return await super().handle_async_request(request)

    async def upstream(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.openai.com/v1/responses"
        assert request.headers["content-type"] == "application/json"
        assert request.headers["authorization"] == "Bearer synthetic-private-token"
        raw = await request.aread()
        actual_bodies.append(raw)
        assert len(raw) == audit["request_body_bytes"]
        assert hashlib.sha256(raw).hexdigest() == audit["request_body_sha256"]
        assert json.loads(raw) == payload
        assert "漢字".encode() in raw
        return httpx.Response(200, content=b"data: [DONE]\\n\\n")

    def client_factory(**kwargs: Any) -> httpx.AsyncClient:
        if "transport" not in kwargs:
            kwargs["transport"] = httpx.MockTransport(upstream)
        return real_client(**kwargs)

    account = {
        "status": "verified",
        "binding": binding,
        "models": [record["model"]],
        "account_label": "Fixture account",
    }
    raw_response = {"status": "completed", "model": record["model"], "output": []}
    with (
        TemporaryDirectory(prefix="sigma-personal-wire-vault-") as vault_temp,
        deny_network(),
        patch.dict(
            os.environ,
            {
                **env,
                "SIGMA_PERSONAL_SHARED_WORKSPACES": str(Path(vault_temp) / "workspaces"),
                "SIGMA_PERSONAL_SHARED_RECORDS": str(Path(vault_temp) / "records"),
                "SIGMA_PERSONAL_SHARED_KEY_FILE": str(Path(vault_temp) / "master-key"),
            },
        ),
        ai_store.use_directory(Path(vault_temp) / "workspaces" / workspace),
        patch.object(personal_inference, "_current_principal", return_value=principal),
        patch.object(personal_inference, "_socket", new=AsyncMock(return_value="unused.sock")),
        patch.object(personal_inference.personal_browser, "_principal", return_value=principal),
        patch.object(
            personal_inference.personal_browser, "sign_in_preview_enabled", return_value=True
        ),
        patch.object(
            personal_inference.personal_browser,
            "_workspace_id",
            new=AsyncMock(return_value=workspace),
        ),
        patch.object(
            gateway,
            "_verified_account",
            new=AsyncMock(return_value=(account, "synthetic-private-token")),
        ),
        patch.object(gateway.plan_stream, "completed", new=AsyncMock(return_value=raw_response)),
        patch.object(
            httpx, "AsyncHTTPTransport", side_effect=lambda **_: RecordingRPC(app=gateway.app)
        ),
        patch.object(httpx, "AsyncClient", side_effect=client_factory),
    ):
        ai_store.directory().mkdir(mode=0o700, parents=True)
        (Path(vault_temp) / "records").mkdir(mode=0o700)
        key_file = Path(vault_temp) / "master-key"
        key_file.write_bytes(os.urandom(32))
        key_file.chmod(0o600)
        async with ai_store.transaction() as state:
            state["active"] = account_id
            state["accounts"][account_id] = {
                "access_token": "synthetic-private-token",
                "plan_authorized": True,
                "scopes": sorted(chatgpt_auth.PLAN_SCOPES),
                "expires_at": time.time() + 3600,
            }
        result = await personal_inference.respond(
            payload, expected_binding=binding, request_id="d" * 32
        )
        assert result == raw_response
        assert len(rpc_bodies) == len(actual_bodies) == 1
        assert len(rpc_bodies[0]) > len(actual_bodies[0])
        assert json.loads(rpc_bodies[0])["payload"] == payload
        assert len(rpc_bodies[0]) <= gateway.MAX_RPC_BYTES
        # The client rejects oversized RPC envelopes before posting them.
        oversized = {**payload, "input": "x" * (gateway.MAX_RPC_BYTES + 1)}
        try:
            await personal_inference.respond(
                oversized, expected_binding=binding, request_id="e" * 32
            )
        except personal_inference.PersonalInferenceUnavailable:
            pass
        else:
            raise AssertionError("Oversized Personal RPC was sent")
        assert len(rpc_bodies) == len(actual_bodies) == 1
        # Independently verify the real worker's streaming request-size gate.
        key = hmac.digest(bytes.fromhex(seed), workspace.encode(), "sha256").hex()
        async with real_client(
            transport=httpx.ASGITransport(app=gateway.app), base_url="http://private-worker"
        ) as client:
            rejected = await client.post(
                "/v1/response",
                content=b"x" * (gateway.MAX_RPC_BYTES + 1),
                headers={"X-Sigma-Workspace": workspace, "X-Sigma-Worker-Key": key},
            )
        assert rejected.status_code == 413 and len(actual_bodies) == 1
        with patch.object(sessions, "MAX_AGENT_DISPATCH_HEADROOM_BYTES", 1000):
            try:
                sessions._role_request_payload(record, "investigator", context)
            except sessions.ResearchContextLimitError:
                pass
            else:
                raise AssertionError("Final provider wire guard was bypassed")
        assert len(actual_bodies) == 1
    print("PASS real Personal HTTP RPC and worker upstream exact UTF-8 audit/size gates")


async def _paired_acceptance(path: Path) -> None:
    """Actual paired scheduler: substantial arguments, independent dispute and retrieval/resume."""
    from uuid import uuid4

    from provider_replay import ReplayMismatch, synthetic_transport
    from research_sessions_part1 import investigation, provider_response, setup, skeptic, wait_for

    view, strategy, credential, config = await setup(path)
    sessions.save_limits(
        str(path),
        {
            **sessions.NEW_DEFAULT_LIMITS,
            "research_rounds": 1,
            "turns_per_round": 3,
            "model_calls": 8,
        },
    )
    # Exact arithmetic examples are distinct, meaningful checks, not padding.
    # Saved pair projections repeat reviewed reasoning and summary in multiple
    # fields. Leave room for that representation under the separate retrieval cap
    # while still exercising substantial (>6 kB) accepted outputs in both roles.
    argument = "For positive integers, n(n+1) is positive and even. "
    argument += " ".join(
        f"For n={n}, the factors are {n} and {n + 1}; their product {n * (n + 1)} "
        f"equals twice {n * (n + 1) // 2}, a positive integer. This verifies the bounded case."
        for n in range(1, 53)
    )
    review = "The universal nonnegative-domain claim fails at n=0: 0 times 1 is 0. "
    review += " ".join(
        f"At n={n}, the exact product {n * (n + 1)} is even since it equals "
        f"2 times {n * (n + 1) // 2}; this finite check does not remove the zero endpoint."
        for n in range(1, 56)
    )
    summary = "The positive-domain consequence is distinct from its false extension to zero. "
    summary += " ".join(
        f"For n={n}, the product {n * (n + 1)} is positive and even; "
        "the check supports only the explicitly tested positive-domain example."
        for n in range(1, 36)
    )
    assert 6000 < len(argument) <= 12_000
    assert 6000 < len(review) <= 12_000
    assert 4000 < len(summary) <= 12_000
    first_artifact = ""
    seen: list[tuple[int, str, str]] = []
    contexts: dict[tuple[int, str], dict[str, Any]] = {}
    pause_boundary = asyncio.Event()
    resume_boundary = asyncio.Event()
    real_call = sessions._portfolio_role_call

    async def ordered_call(
        session_id: str,
        saved_path: str,
        strategy_id: str,
        role: str,
        cycle: int,
        semaphore: asyncio.Semaphore,
        state_lock: asyncio.Lock,
    ) -> Any:
        if role == "investigator" and cycle == 3 and not resume_boundary.is_set():
            pause_boundary.set()
            await resume_boundary.wait()
        return await real_call(
            session_id, saved_path, strategy_id, role, cycle, semaphore, state_lock
        )

    def retrieval(context: dict[str, Any], origin: str) -> list[dict[str, Any]]:
        return [
            row
            for row in context.get("context_retrieval_results", [])
            if row["requested_by"] == origin
        ]

    async def fixture_response(request: httpx.Request) -> httpx.Response:
        nonlocal first_artifact
        payload = json.loads(request.content)
        context = json.loads(payload["input"])
        cycle = context["cycle"]
        role = payload["text"]["format"]["name"].removeprefix("research_")
        assert context["evidence_catalog"] == sessions.build_catalog(context)
        assert payload["max_output_tokens"] == sessions.MODEL_OUTPUT_LIMITS[payload["model"]]
        seen.append((cycle, role, hashlib.sha256(request.content).hexdigest()))
        if len(seen) == 1:
            assert (cycle, role) == (1, "investigator")
            return httpx.Response(
                200,
                json={
                    "status": "incomplete",
                    "incomplete_details": {"reason": "max_output_tokens"},
                    "usage": {"input_tokens": 120, "output_tokens": 4000},
                    "output": [
                        {
                            "type": "message",
                            "content": [
                                {
                                    "type": "output_text",
                                    "text": '{"claim":"UNACCEPTED CLIPPED FIXTURE',
                                }
                            ],
                        }
                    ],
                },
            )
        contexts[cycle, role] = deepcopy(context)
        if role == "investigator":
            output = investigation(cycle)
            if cycle == 1:
                assert context["retry_after_clipped_response"] is True
                output["claim"] = "Positive product boundary: n(n+1)>0 for every nonnegative n."
                output["reasoning_steps"][0]["argument"] = argument
                output["method"] = "Positive product boundary: derive the local arithmetic."
            elif cycle == 2:
                assert context["previous_skeptic_output"]["response"] == review
                results = retrieval(context, "skeptic")
                statuses = [row["status"] for row in results]
                expected = ["selected_for_dispatch", "not_found_or_inaccessible"]
                assert statuses == expected, statuses
                first_artifact = results[0]["artifact_id"]
                original = next(
                    row for row in context["prior_artifacts"] if row["id"] == first_artifact
                )
                assert original["investigator_output"]["reasoning_steps"][0]["argument"] == argument
                assert original["skeptic_output"]["response"] == review
                oversized = {**original, "method": "x" * 48_001}
                denied_rows, denied_results = select_requested_history(
                    [{"kind": "historical_artifact", "target": first_artifact}],
                    [("own", oversized)],
                    unavailable_history=False,
                )
                assert denied_results[0]["status"] == "selected_for_dispatch"
                assert denied_results[0]["representation"] == "bounded_saved_extract"
                assert denied_rows[0][1]["extract_complete"] is False
                assert denied_rows[0][1]["method"] != oversized["method"]
                output["claim"] = (
                    "A conditional result requires an unavailable independent premise."
                )
                output["context_requests"] = [
                    {"kind": "historical_artifact", "target": first_artifact},
                    {"kind": "historical_artifact", "target": "unavailable-fixture-artifact"},
                ]
            else:
                assert cycle == 3 and first_artifact
                assert context["previous_skeptic_output"]["response"] == (
                    "The independent premise is unavailable; this is not a counterexample."
                )
                results = retrieval(context, "skeptic")
                assert results[0]["artifact_id"] == first_artifact
                assert results[0]["status"] == "selected_for_dispatch"
        else:
            assert role == "skeptic"
            output = skeptic(cycle)
            assert context["current_peer_access"]["status"] == "complete_saved_output_supplied"
            assert context["peer_input_access"]["status"] == "saved_exact_peer_input"
            assert context["peer_input_access"]["inspection"] == "unknown"
            if cycle == 1:
                assert context["investigator_output"]["reasoning_steps"][0]["argument"] == argument
                assert context["peer_input_access"]["retrieval_status_counts"] == {}
                output["response"] = review
                output["argument_summary"] = summary
                output["reasoning_assessments"][0].update(
                    disposition="challenged",
                    rationale="The explicit zero endpoint refutes the universal extension.",
                    objection="n=0 has product 0, not a positive product.",
                )
                output["objections"] = ["The claimed nonnegative domain includes zero."]
                output["verification_status"] = "incomplete"
                output["context_requests"] = [
                    {"kind": "historical_query", "target": "positive product boundary"},
                    {"kind": "historical_artifact", "target": "unavailable-fixture-artifact"},
                ]
            elif cycle == 2:
                results = retrieval(context, "investigator")
                statuses = [row["status"] for row in results]
                expected = ["selected_for_dispatch", "not_found_or_inaccessible"]
                assert statuses == expected, statuses
                assert results[0]["artifact_id"] == first_artifact
                carried = [row for row in retrieval(context, "skeptic") if row.get("paired_replay")]
                assert [row["status"] for row in carried] == expected
                investigator_requests = retrieval(contexts[2, "investigator"], "skeptic")
                assert [row["request_id"] for row in carried] == [
                    row["request_id"] for row in investigator_requests
                ]
                assert carried[0]["source_digest"] == investigator_requests[0]["source_digest"]
                paired_original = next(
                    row for row in context["prior_artifacts"] if row["id"] == first_artifact
                )
                assert paired_original["investigator_output"]["reasoning_steps"][0]["argument"] == (
                    argument
                )
                assert paired_original["skeptic_output"]["response"] == review
                assert context["peer_input_access"]["retrieval_status_counts"] == {
                    "selected_for_dispatch": 1,
                    "not_found_or_inaccessible": 1,
                }
                output["response"] = (
                    "The independent premise is unavailable; this is not a counterexample."
                )
                output["reasoning_assessments"][0].update(
                    disposition="unresolved",
                    rationale="The requested premise was not supplied; do not infer its negation.",
                    objection="An independent supporting premise is not available.",
                )
                output["objections"] = ["The independent premise remains unverified."]
                output["verification_status"] = "incomplete"
                output["context_requests"] = [
                    {"kind": "historical_artifact", "target": first_artifact}
                ]
        raw = provider_response(output)
        if cycle == 1:
            raw["usage"]["output_tokens"] = 3500
        return httpx.Response(200, json=raw)

    async def handler(request: httpx.Request) -> httpx.Response:
        # The scheduler legitimately catches provider errors; make a failed
        # fixture assertion sticky and identify its exact location rather
        # than reporting a misleading pause-barrier timeout.
        try:
            return await fixture_response(request)
        except (AssertionError, KeyError, StopIteration, TypeError) as exc:
            import traceback

            raise ReplayMismatch(
                f"Paired acceptance receipt {len(seen)}: {traceback.format_exc()}"
            ) from exc

    with (
        synthetic_transport(credential, config, handler),
        patch.object(sessions, "_portfolio_role_call", side_effect=ordered_call),
    ):
        # Paired project admission without flat Session Settings has no
        # Supervisor reviews. Flat steering "none" is observation-only, not
        # disabled. The clipped first receipt exhausts the original six-call
        # ceiling before the last pair; explicitly authorize one replacement
        # via the real protocol repair path, not an enlarged hidden allowance.
        started = await sessions.start_session(
            str(path),
            strategy.id,
            str(uuid4()),
            view.project.id,
            credential["identity"],
        )
        session_id = started["id"]
        admitted = sessions._read(str(path), session_id)
        assert admitted["cycle_limit"] == 3 and admitted["call_limit"] == 6
        assert admitted["supervisor_ceiling_calls"] == 0
        exhausted = await wait_for(path, session_id)
        assert exhausted["status"] == "ended", exhausted["message"]
        checkpoint = sessions._read(str(path), session_id)
        assert checkpoint["calls_used"] == len(seen) == 5
        assert len(checkpoint["artifacts"]) == 2
        assert not checkpoint["supervisor_reviews"], checkpoint["supervisor_reviews"]
        await sessions.control_session(str(path), session_id, "repair", additional_calls=1)
        # Fail at the actual terminal reason, not 30 seconds later when a
        # branch has already ended or rejected an output.
        for _ in range(3000):
            if pause_boundary.is_set():
                break
            saved = sessions._read(str(path), session_id)
            if saved["status"] in {"ended", "failed", "stopped", "paused", "completed"}:
                branches = [
                    (row.get("status"), row.get("reason")) for row in saved.get("strategy_runs", [])
                ]
                steps = [
                    (row.get("cycle"), row.get("role"), row.get("status"), row.get("error"))
                    for row in saved.get("steps", [])
                ]
                raise AssertionError(
                    f"Paired fixture ended before barrier: {saved['message']}; "
                    f"branches={branches}; steps={steps}; receipts={len(seen)}"
                )
            await asyncio.sleep(0.01)
        assert pause_boundary.is_set(), "Paired scheduler did not reach persisted pause boundary"
        before = sessions._read(str(path), session_id)
        assert before["research_context_version"] == 3
        assert len(before["artifacts"]) == 2 and len(seen) == 5
        assert before["artifacts"][0]["id"] == first_artifact
        assert before["artifacts"] == checkpoint["artifacts"]
        assert before["call_limit"] == 7
        assert before["call_limit_adjustments"][-1]["additional_calls"] == 1
        await sessions.control_session(str(path), session_id, "pause")
        paused = await wait_for(path, session_id)
        assert paused["status"] == "paused" and len(seen) == 5
        resume_boundary.set()
        await sessions.control_session(str(path), session_id, "resume")
        finished = await wait_for(path, session_id)
    assert finished["status"] == "ended", finished["message"]
    final = sessions._read(str(path), session_id)
    assert len(final["artifacts"]) == 3
    assert not final["supervisor_reviews"], final["supervisor_reviews"]
    assert final["supervisor_ceiling_calls"] == 0
    assert final["calls_used"] == final["call_limit"] == 7
    assert final["artifacts"][:2] == before["artifacts"]
    assert [(cycle, role) for cycle, role, _ in seen] == [
        (1, "investigator"),
        (1, "investigator"),
        (1, "skeptic"),
        (2, "investigator"),
        (2, "skeptic"),
        (3, "investigator"),
        (3, "skeptic"),
    ]
    assert [row["provider_input_audit"]["request_body_sha256"] for row in final["steps"]] == [
        digest for _, _, digest in seen
    ]
    assert final["steps"][0]["status"] == "incomplete"
    assert "UNACCEPTED CLIPPED FIXTURE" in final["steps"][0]["partial_output"]
    assert "UNACCEPTED CLIPPED FIXTURE" not in json.dumps(final["artifacts"])
    first = final["artifacts"][0]
    assert first["investigator_output"]["reasoning_steps"][0]["argument"] == argument
    assert first["skeptic_output"]["response"] == review
    assert first["skeptic_output"]["argument_summary"] == summary
    assert first["skeptic_output"]["reasoning_assessments"][0]["disposition"] == "challenged"
    second = final["artifacts"][1]
    assert second["skeptic_output"]["reasoning_assessments"][0]["disposition"] == "unresolved"
    assert "context_requests" in final["steps"][2]["potential_truncation_fields"]
    assert contexts[3, "investigator"]["peer_input_access"]["status"] == "saved_exact_peer_input"
    assert first["id"] != second["id"]
    print(
        "PASS paired historical retrieval/resume, independent disagreement, substantial output and clipping"
    )

    # Export the actual finished synthetic project, import under an independent
    # identity, and exercise both real role wires against the copied original.
    from sigma import project_bundle

    destination = path.with_name("paired-import.json")
    bundle = json.loads(project_bundle.encode(path))
    project_bundle.import_independent_bundle(bundle, destination)
    imported_records, unavailable = sessions.read_session_snapshot(str(destination))
    assert unavailable == 0 and len(imported_records) == 1
    imported = imported_records[0]
    assert imported["project_id"] != final["project_id"]
    assert imported["id"] != final["id"]
    copied = imported["artifacts"][0]
    assert copied["id"] == first_artifact
    assert copied["session_id"] == imported["id"]
    assert copied["investigator_output"]["reasoning_steps"][0]["argument"] == argument
    assert copied["skeptic_output"]["response"] == review
    sessions.save_limits(
        str(destination),
        {
            **sessions.NEW_DEFAULT_LIMITS,
            "research_rounds": 1,
            "turns_per_round": 2,
            "model_calls": 4,
        },
    )
    receipts: dict[tuple[int, str], tuple[dict[str, Any], bytes]] = {}

    async def imported_response(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        context = json.loads(payload["input"])
        cycle = context["cycle"]
        role = payload["text"]["format"]["name"].removeprefix("research_")
        receipts[cycle, role] = (context, request.content)
        if role == "investigator":
            output = investigation(cycle)
        else:
            output = skeptic(cycle)
            if cycle == 1:
                output["context_requests"] = [
                    {"kind": "historical_artifact", "target": first_artifact}
                ]
        return httpx.Response(200, json=provider_response(output))

    with synthetic_transport(credential, config, imported_response):
        started = await sessions.start_session(
            str(destination),
            strategy.id,
            str(uuid4()),
            imported["project_id"],
            credential["identity"],
        )
        await wait_for(destination, started["id"])
    copied_run = sessions._read(str(destination), started["id"])
    assert copied_run["status"] == "ended", copied_run["message"]
    assert len(receipts) == 4
    observed = []
    for role in ("investigator", "skeptic"):
        context, body = receipts[2, role]
        result = next(
            row for row in context["context_retrieval_results"] if row["target"] == first_artifact
        )
        assert result["status"] == "selected_for_dispatch"
        assert result["source_session_id"] == imported["id"]
        restored = next(
            row for row in context["prior_session_findings"] if row["id"] == first_artifact
        )
        assert restored["investigator_output"]["reasoning_steps"][0]["argument"] == argument
        assert restored["skeptic_output"]["response"] == review
        step = next(row for row in copied_run["steps"] if row["cycle"] == 2 and row["role"] == role)
        assert (
            step["provider_input_audit"]["request_body_sha256"] == hashlib.sha256(body).hexdigest()
        )
        observed.append((result["request_id"], result["source_digest"]))
    assert observed[0] == observed[1]
    assert sessions._read(str(path), session_id)["artifacts"] == final["artifacts"]
    print("PASS historical evidence export/import and independently captured paired role wires")


def _run_paired_acceptance() -> None:
    with TemporaryDirectory(prefix="sigma-blue-paired-acceptance-") as directory:
        root = Path(directory)
        for name in ("state", "projects", "auth"):
            (root / name).mkdir(mode=0o700)
        with patch.dict(
            os.environ,
            {
                "SIGMA_STATE_DIR": str(root / "state"),
                "SIGMA_PROJECTS_ROOT": str(root / "projects"),
                "SIGMA_AUTH_HOME": str(root / "auth"),
                "SIGMA_CLOUD_AUTH_ENABLED": "false",
                "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
            },
        ):
            asyncio.run(_paired_acceptance(root / "projects" / "paired.sigma"))
