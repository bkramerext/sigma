"""Registered-arm curation pressure and charged-overrun acceptance helpers.

Use with BLUE's real preview/register/start and synthetic HTTP driver.
Only provider fixture output is changed; never edit saved admission, ledger,
registry, production validation, or the scheduler to manufacture eligibility.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from hashlib import sha256
from typing import Any

import httpx

from sigma import rq_bounded_admission as admission
from sigma.research_budget import INPUT_TOKEN_OVERHEAD_PER_CALL

Record = dict[str, Any]
Reader = Callable[[], Record]
Transport = Callable[[httpx.Request], Awaitable[httpx.Response]]

# Freeze these settings before preview and retain them through actual start.
# This is a development transport fixture, not a named matched-profile claim.
CURATION_ENVIRONMENT = {
    "SIGMA_OBLIGATION_ATTENTION": "attention-v2",
    "SIGMA_OBLIGATION_MODEL_CURATION": "true",
    "SIGMA_OBLIGATION_ATTENTION_LIMIT": "5",
    "SIGMA_OBLIGATION_CURATION_MODEL": "gpt-6-luna",
    "SIGMA_OBLIGATION_CURATION_EFFORT": "low",
    "SIGMA_CURATION_MINIMUM_CHANGED_ROWS": "8",
    "SIGMA_CURATION_OUTPUT_TOKEN_BOUND": "1024",
}


def assert_curation_configuration(preview: Record) -> None:
    assert preview["status"] == "queued"
    assert preview["model"] == "gpt-6-luna"
    assert preview["reasoning_effort"] == "low"
    policy = preview["obligation_attention"]
    assert policy["version"] == "attention-v2"
    assert policy["model_curation_enabled"] is True
    assert policy["active_limit"] == 5
    assert policy["model"] == preview["model"]
    assert policy["effort"] == preview["reasoning_effort"]
    assert policy["request_policy"]["minimum_changed_rows"] == 8
    assert policy["request_policy"]["output_token_bound"] == 1024
    hard = preview["hard_budget_ledger"]
    assert hard["strict_output_cap"] is True
    assert hard["output_tokens_per_call"] >= 1024
    assert hard["calls"] == []


def pressure_transport(
    path: str, read: Reader, underlying: Transport
) -> Transport:
    """Generate actual first-pair pressure, then verify the exact curation wire."""

    async def handler(request: httpx.Request) -> httpx.Response:
        record = read()
        marker = admission.validate_saved_arm(record, path)
        payload = json.loads(request.content)
        purpose = payload.get("text", {}).get("format", {}).get("name")
        context = payload.get("input")
        if isinstance(context, list):
            context = context[0]["content"]
        if purpose == "administrative_obligation_curation":
            digest = sha256(request.content).hexdigest()
            attempts = [
                row
                for row in record["obligation_curation_attempts"]
                if row.get("request_body_sha256") == digest
            ]
            assert len(attempts) == 1
            attempt = attempts[0]
            assert attempt["attempt_status"] == "dispatched_unknown"
            assert attempt["request_body_bytes"] == len(request.content)
            assert attempt["request_output_cap"] == payload["max_output_tokens"] == 1024
            assert payload["model"] == marker["model"]
            assert payload["reasoning"]["effort"] == marker["reasoning_effort"]
            admission.validate_wire_reservation(
                record,
                attempt["request_id"],
                request.content,
                1024,
                purpose="obligation_curation",
            )
            row = next(
                item
                for item in record["hard_budget_ledger"]["calls"]
                if item["call_id"] == attempt["request_id"]
            )
            assert row["input_token_bound"] == len(request.content) + INPUT_TOKEN_OVERHEAD_PER_CALL
            assert row["request_body_sha256"] == digest
            return await underlying(request)
        response = await underlying(request)
        if purpose != "research_skeptic" or json.loads(context)["cycle"] != 1:
            return response
        # These are distinct synthetic Skeptic obligations, accepted only
        # through the normal production provider-response parser and ledger.
        raw = response.json()
        parts = [
            part
            for item in raw["output"]
            for part in item["content"]
            if part.get("type") == "output_text"
        ]
        assert len(parts) == 1
        output = json.loads(parts[0]["text"])
        notes = [
            f"Check distinct fixture recurrence boundary B{n} under its own hypotheses."
            for n in range(12)
        ]
        output["remaining_obligations"] = notes
        output["proof_obligations"] = notes
        parts[0]["text"] = json.dumps(output)
        return httpx.Response(response.status_code, json=raw)

    return handler


def assert_curation_known_overrun(path: str, read: Reader) -> None:
    """Prove actual charged curation overrun and refusal of result application."""
    record = read()
    # Terminal inventory may be read after a real integrity fence; this
    # read-only verification must never authorize another transport.
    admission.validate_saved_arm(record, path, check_deadline=False)
    hard = record["hard_budget_ledger"]
    attempts = record["obligation_curation_attempts"]
    assert len(attempts) == 1, "The real scheduler must reach curation exactly once"
    attempt = attempts[0]
    rows = [row for row in hard["calls"] if row["call_id"] == attempt["request_id"]]
    assert len(rows) == 1
    row = rows[0]
    assert row["purpose"] == "obligation_curation"
    assert row["request_body_sha256"] == attempt["request_body_sha256"]
    assert row["request_body_bytes"] == attempt["request_body_bytes"]
    assert row["output_token_reservation"] == attempt["request_output_cap"] == 1024
    assert row["status"] == attempt["attempt_status"] == "settled"
    assert row["output_tokens"] == 1025
    usage = attempt["token_usage"]
    assert usage["input_tokens"] == row["input_tokens"]
    assert usage["output_tokens"] == row["output_tokens"]
    charge = (
        row["input_tokens"] * hard["input_price_per_million"]
        + row["output_tokens"] * hard["output_price_per_million"]
    ) / 1_000_000
    assert row["cost_bound_usd"] >= charge
    assert hard["strict_integrity_error"]
    assert hard["blocked_reason"] == hard["strict_integrity_error"]
    assert attempt["reason"] == "bounded_arm_integrity_violation"
    assert "delta" not in attempt
    assert "response" not in attempt
    held = sum(
        row["input_token_bound"] + row["output_token_reservation"]
        for row in hard["calls"]
        if row["status"] not in {"settled", "rejected"}
    )
    assert record["tokens_reserved"] >= held
    # The same exact observed charge and any sibling liability must remain
    # through actual Resume denial; BLUE's existing no-replay helper compares
    # the complete ledger and wire observations.
