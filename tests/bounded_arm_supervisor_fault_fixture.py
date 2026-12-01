"""Real saved Supervisor settlement fault probes for integrated bounded-arm tests.

Each scenario consumes a fresh synthetic claimed slot at a completed I/S pair,
with the Supervisor not yet run. The caller supplies its normal offline
transport and credential setup; never use a live credential or private data.
"""

from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from typing import Any
from unittest.mock import patch

import httpx
from provider_replay import synthetic_transport

from sigma import chat
from sigma import research_sessions as sessions
from sigma.research_budget import settle_after_response
from sigma.rq_bounded_admission import validate_saved_arm


async def assert_supervisor_fault_denied(
    path: str,
    session_id: str,
    strategy_id: str,
    cycle: int,
    scenario: str,
    credential: dict[str, Any],
    config: dict[str, Any],
) -> None:
    """Exercise the actual caller, saved ledger and HTTP boundary, not a fake validator."""
    assert scenario in {"purpose", "duplicate", "unrepresentable"}
    original = sessions._read(path, session_id)
    marker = validate_saved_arm(original, path)
    assert original["status"] == "running"
    assert not any(
        item.get("strategy_id") == strategy_id and item.get("cycle") == cycle
        for item in original.get("supervisor_reviews", [])
    )
    previous_ids = {row["call_id"] for row in original["hard_budget_ledger"]["calls"]}
    previous_rows = deepcopy(original["hard_budget_ledger"]["calls"])
    baseline_tokens = int(original.get("tokens_reserved") or 0)
    baseline_cost = float(original.get("estimated_cost_reserved_usd") or 0)
    if scenario == "duplicate":
        assert baseline_tokens > 0, "Fixture must retain a genuine concurrent sibling hold"
        assert any(row["status"] == "reserved" for row in previous_rows)
    seen: list[str] = []
    injected: dict[str, Any] = {}
    real_respond = chat.respond

    def current():
        record = sessions._read(path, session_id)
        ledger = record["hard_budget_ledger"]
        own = [row for row in ledger["calls"] if row["call_id"] not in previous_ids]
        assert len(own) == 1
        return record, ledger, own[0]

    async def before_response(**kwargs):
        if scenario == "purpose":
            record, _, own = current()
            assert own["status"] == "reserved" and own["purpose"] == "supervisor"
            own["purpose"] = "role"
            injected.update(
                row=deepcopy(own),
                tokens=record["tokens_reserved"],
                cost=record.get("estimated_cost_reserved_usd"),
            )
            sessions._save(path, record)
        return await real_respond(**kwargs)

    def transport(request: httpx.Request) -> httpx.Response:
        assert scenario != "purpose", "Corrupt reservation reached transport"
        record, ledger, own = current()
        call_id = own["call_id"]
        assert own["status"] == "reserved" and own["purpose"] == "supervisor"
        assert record["supervisor_reviews"][-1]["attempt_status"] == "dispatched_unknown"
        assert json.loads(request.content)["max_output_tokens"] == own["output_token_reservation"]
        seen.append(call_id)
        usage = {"input_tokens": 1, "output_tokens": 1}
        if scenario == "duplicate":
            # Simulate an already committed settlement at the receipt boundary.
            # Release this exact call's mirror once; the genuine sibling holds remain.
            settle_after_response(ledger, call_id=call_id, **usage)
            record["tokens_reserved"] = baseline_tokens
            record["estimated_cost_reserved_usd"] = baseline_cost
            sessions._save(path, record)
        else:
            # A JSON integer, not NaN or an invalid token type. Actual strict
            # settlement cannot represent the charge and must retain liability.
            usage["input_tokens"] = 10**400
        injected.update(
            row=deepcopy(own),
            tokens=record["tokens_reserved"],
            cost=record.get("estimated_cost_reserved_usd"),
        )
        assessment = {
            "assessment": "Otherwise valid synthetic process observation.",
            "dimensions": dict.fromkeys(
                (
                    "objective_alignment",
                    "originality",
                    "substantive_advancement",
                    "evidence_validation",
                    "research_health",
                ),
                4.0,
            ),
            "action": "continue",
            "recipient": None,
            "guidance": "",
            "breakthrough_candidate": False,
            "breakthrough_detail": "",
        }
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "model": original["model"],
                "output_text": json.dumps(assessment),
                "usage": usage,
            },
        )

    with (
        synthetic_transport(credential, config, transport),
        patch.object(chat, "respond", side_effect=before_response),
        patch.object(chat, "models", side_effect=AssertionError("Unexpected discovery")),
    ):
        await sessions._portfolio_supervisor_call(
            session_id, path, strategy_id, cycle, asyncio.Lock()
        )

    final, ledger, own = current()
    assert final["matched_arm_admission"] == marker
    assert injected, "Fault seam did not execute"
    assert [row for row in ledger["calls"] if row["call_id"] in previous_ids] == previous_rows
    review = next(item for item in final["supervisor_reviews"] if item["id"] == own["call_id"])
    assert not review.get("assessment") and not review.get("original_process_proposal")
    assert review["status"] != "completed"
    assert final["tokens_reserved"] == injected["tokens"]
    assert final.get("estimated_cost_reserved_usd") == injected["cost"]
    if scenario == "purpose":
        assert review["failure_stage"] == "dispatch_fence"
        assert review["failure_kind"] == "dispatch_denied"
        assert review["settlement_failure_kind"] == "strict_budget_integrity"
        assert review["provider_response_observed"] is False
        assert not seen
        assert own["purpose"] == "role"
        assert own["status"] in {"reserved", "unknown"}
        assert review["attempt_status"] != "settled"
        assert ledger.get("blocked_reason") or ledger.get("strict_integrity_error")
    elif scenario == "duplicate":
        assert review["failure_stage"] == "settlement"
        assert review["failure_kind"] == "strict_budget_integrity"
        assert review["settlement_failure_kind"] == "strict_budget_integrity"
        assert review["provider_response_observed"] is True
        assert seen == [own["call_id"]]
        assert own == injected["row"]
        assert own["status"] == "settled"
        assert final["tokens_reserved"] == baseline_tokens
    else:
        assert review["failure_stage"] == "reserved_usage"
        assert review["failure_kind"] == "budget_exceeded"
        assert review["settlement_failure_kind"] == "budget_exceeded"
        assert review["provider_response_observed"] is True
        assert seen == [own["call_id"]]
        assert own["status"] == "unknown"
        assert own["reported_input_tokens"] == 10**400
        assert own["cost_bound_usd"] == injected["row"]["cost_bound_usd"]
        assert ledger.get("strict_integrity_error")
        assert review["attempt_status"] == "unknown"
