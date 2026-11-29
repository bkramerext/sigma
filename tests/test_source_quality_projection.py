"""Provider-free passive source projection fixtures."""

from __future__ import annotations

import base64
import hashlib
import json
import zlib
from copy import deepcopy
from typing import Any

from sigma import research_source_projection as projection
from sigma import research_source_quality as quality


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def source(text: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": "source-one",
        "status": "retrieved",
        "retrieval_status": "retrieved",
        "content_sha256": _sha(text),
        "excerpt_sha256": _sha(text),
        "excerpt": text,
        "extraction_quality": {"state": "adequate", "reason": "no_known_extraction_defect"},
        "incomplete_extract": False,
        "retrieved_at": "2026-01-01T00:00:00+00:00",
        **extra,
    }


def saved_session(session_id: str, row: dict[str, Any]) -> dict[str, Any]:
    passage = quality.query_passages(row, "mathematical")[0]
    context = {
        "strategy": {"id": "strategy"},
        "cycle": 1,
        "retrieved_source_passages": [passage],
    }
    record: dict[str, Any] = {
        "id": session_id,
        "supplied_evidence_compilation": {"sources": [row]},
        "optional_external_evidence": [],
    }
    claim: dict[str, Any] = {
        "epistemic_status": "deduction",
        "basis_passage_ids": [passage["id"]],
        "claimed_inspected_passage_ids": [passage["id"]],
    }
    claim["passage_basis"] = quality.claim_basis(claim, context, record=record)
    body = {
        "input": json.dumps(context),
        "text": {"format": {"name": "research_investigator"}},
    }
    encoded = json.dumps(body).encode()
    record["steps"] = [
        {
            "id": "step-one",
            "strategy_id": "strategy",
            "cycle": 1,
            "role": "investigator",
            "status": "completed",
            "output": {"reasoning_steps": [claim]},
            "provider_input_audit": {
                "kind": "exact_provider_request_body",
                "version": 1,
                "status": "provider_response_received",
                "encoding": "zlib+base64-json",
                "request_body_sha256": hashlib.sha256(encoded).hexdigest(),
                "request_body_bytes": len(encoded),
                "request_body_compressed": base64.b64encode(zlib.compress(encoded)).decode(),
            },
        }
    ]
    return record


def test_source_quality_view() -> None:
    first = saved_session("session-a", source("A mathematical premise."))
    second = saved_session(
        "session-b",
        source(
            "A different mathematical premise.",
            incomplete_extract=True,
            extraction_quality={"state": "partial", "reason": "known_incomplete_extract"},
        ),
    )
    original = deepcopy([first, second])
    view = projection.source_quality_view([second, first])
    assert [first, second] == original
    assert view == projection.source_quality_view([first, second])
    assert view["coverage_status"] == "recorded"
    left, right = view["rows"]
    assert left["source_id"] == right["source_id"]
    assert left["content_sha256"] != right["content_sha256"]
    for row in (left, right):
        assert row["audit_coverage"] == "complete"
        assert len(row["supplied_passage_ids"]) == 1
        assert row["supplied_passage_ids"] == row["cited_passage_ids"]
        assert row["cited_passage_ids"] == row["claimed_inspected_passage_ids"]
        assert row["inspection_status"] == "model_reported"
        assert row["independently_verified"] is False
        assert row["publication_date"] is None
        assert "excerpt" not in row and "request_body" not in row
    assert right["extraction_state"] == "partial"
    assert right["document_remainder_status"] == "unavailable_in_saved_extract"
    for damage in ("digest", "missing", "retracted", "conflicting", "rejected", "wrong_slot"):
        altered = deepcopy(first)
        step = altered["steps"][0]
        saved = altered["supplied_evidence_compilation"]["sources"]
        if damage == "digest":
            step["provider_input_audit"]["request_body_sha256"] = "0" * 64
        elif damage == "missing":
            step.pop("provider_input_audit")
        elif damage == "retracted":
            saved[0]["retracted"] = True
        elif damage == "conflicting":
            saved.append({**saved[0], "excerpt": "contradiction"})
        elif damage == "rejected":
            step["status"] = "failed"
        elif damage == "wrong_slot":
            step["cycle"] = 2
        result = projection.source_quality_view([altered], 1)
        assert result["coverage_status"] == "partial", damage
        assert result["unavailable_session_count"] == 1
        for row in result["rows"]:
            assert not row["cited_passage_ids"], damage
            assert not row["claimed_inspected_passage_ids"], damage
            assert not row["independently_verified"]
        if damage in ("retracted", "conflicting"):
            assert result["rows"][0]["current_use_status"] == damage
    legacy = {
        "id": "legacy",
        "uploaded_project_evidence": [
            {"id": "unknown"},
            {
                "id": "headings",
                "status": "unavailable",
                "retrieval_status": "retrieved",
                "extraction_quality": {"state": "inadequate", "reason": "headings_only"},
            },
        ],
    }
    rows = projection.source_quality_view([legacy])["rows"]
    assert rows[0]["extraction_state"] == "unknown"
    assert rows[0]["supplied_passage_ids"] is None
    assert rows[1]["retrieval_status"] == "retrieved"
    assert rows[1]["extraction_state"] == "inadequate"
    many = {"id": "many", "uploaded_project_evidence": [{"id": f"row-{i}"} for i in range(140)]}
    bounded = projection.source_quality_view([many])
    assert len(bounded["rows"]) == projection.MAX_ROWS
    assert bounded["omitted_row_count"] == 140 - projection.MAX_ROWS
    assert bounded["coverage_status"] == "partial"
    print("PASS passive exact saved source-quality projection, corruption and omissions")


if __name__ == "__main__":
    test_source_quality_view()
