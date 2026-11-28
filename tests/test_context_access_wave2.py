"""Provider-free Wave 2 context allocation contracts."""

from copy import deepcopy
from unittest.mock import patch

from sigma import research_sessions as sessions
from sigma.research_context_access import (
    attach_current_peer,
    deduplicate_dispatch_notes,
    reconcile_retrieval_results,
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

    record = {"mode": "api_key", "model": "gpt-6.1-sol", "reasoning_effort": "high"}
    payload = sessions._role_request_payload(record, "investigator", {"problem": 'λ"\\'})
    encoded = sessions._serialized_role_request(payload)
    audit = sessions._role_input_audit(record, "investigator", {"problem": 'λ"\\'}, None)
    assert audit["request_body_bytes"] == len(encoded)
    assert audit["request_body_byte_limit"] >= len(encoded)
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
    print("PASS Wave 2 context peer protection, relevance, retrieval and wire guard")
