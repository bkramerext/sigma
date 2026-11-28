"""Provider-free regressions for passive research economics."""

import hashlib
import json
from typing import Any

from sigma import research_metrics


def run() -> None:
    def step(identifier: str, role: str, strategy: str, items: list[str]) -> dict[str, Any]:
        body = {
            "model": "fixture",
            "instructions": "Investigate",
            "input": json.dumps({"prior_artifacts": items, "objective": "α"}, ensure_ascii=False),
            "text": {"format": {"schema": {"type": "object"}}},
        }
        raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
        return {
            "id": identifier,
            "role": role,
            "strategy_id": strategy,
            "cycle": 1,
            "status": "completed",
            "token_usage_status": "reported",
            "token_usage": {
                "input_tokens": 101,
                "output_tokens": 50,
                "cached_input_tokens": 20,
                "reasoning_tokens": 10,
            },
            "_observed_audit_integrity": True,
            "provider_input_audit": {
                "version": 1,
                "kind": "exact_provider_request_body",
                "status": "provider_response_received",
                "encoding": "zlib+base64-json",
                "request_body_sha256": hashlib.sha256(raw).hexdigest(),
                "request_body_bytes": len(raw),
                "request_body": body,
            },
            "model": "fixture",
        }

    first = step("a", "investigator", "one", ["old", "old"])
    later = step("b", "investigator", "one", ["old", "changed"])
    peer = step("c", "skeptic", "one", ["old"])
    other = step("d", "investigator", "two", ["old"])
    failed = {
        "id": "e",
        "role": "investigator",
        "strategy_id": "one",
        "cycle": 1,
        "status": "interrupted",
        "resume_sequence": 2,
    }
    rows = [first, later, peer, other, failed]
    projected = research_metrics.project(
        {},
        rows,
        rows,
        inventory_complete=True,
        unrecorded_attempts=0,
        estimate_cost=lambda model, usage: 0.1,
    )
    assert projected["session"]["input_tokens"] == {
        "reported_attempts": 4,
        "known_subtotal": 404,
        "total": None,
    }
    assert projected["session"]["reasoning_tokens"]["known_subtotal"] == 40
    assert projected["session"]["api_rate_equivalent_usd"]["total"] is None
    assert projected["strategies"][1]["input_tokens"]["total"] == 101
    a, b, c, d, e = projected["attempts"]
    assert a["context_reuse"]["byte_weights"]["duplicate_within_request"] > 0
    assert b["context_reuse"]["byte_weights"]["repeated"] > 0
    assert b["context_reuse"]["byte_weights"]["new"] > 0
    assert "repeated" not in c["context_reuse"]["byte_weights"]
    assert "repeated" not in d["context_reuse"]["byte_weights"]
    for item in (a, b, c, d):
        assert sum(item["context_allocation"]["estimated_input_tokens"].values()) == 101
        assert sum(item["context_reuse"]["estimated_input_tokens"].values()) == 101
    assert e["context_allocation"] is None
    assert e["input_tokens"] is None
    assert "changed" not in json.dumps(projected)
    assert "Investigate" not in json.dumps(projected)
    malformed = step("f", "investigator", "one", ["new"])
    malformed["token_usage"]["reasoning_tokens"] = 51
    malformed["provider_input_audit"]["request_body_bytes"] += 1
    observed = research_metrics.project(
        {},
        [failed, malformed, later],
        [malformed, later],
        inventory_complete=True,
        unrecorded_attempts=0,
        estimate_cost=lambda model, usage: None,
    )
    assert observed["attempts"][1]["reasoning_tokens"] is None
    assert observed["attempts"][1]["context_allocation"] is None
    assert "new" not in observed["attempts"][2]["context_reuse"]["byte_weights"]
    scores = research_metrics.supervisor_timeline(
        [
            {
                "role": "supervisor",
                "status": "completed",
                "assessment": {"dimensions": {"objective_alignment": 10, "originality": True}},
            },
            {"role": "supervisor", "status": "failed"},
        ]
    )
    assert scores[0]["scores"]["objective_alignment"] == 10
    assert scores[0]["scores"]["originality"] is None
    assert all(value is None for value in scores[1]["scores"].values())


if __name__ == "__main__":
    run()
    print("PASS research measurement")
