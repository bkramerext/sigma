"""Combined bounded-arm acceptance fixture, using the production worker and HTTP wire.

The admission adapter is supplied by the production bounded-arm test once its
public entrypoint is available. The fixture never creates a registry claim or
manufactures a positive admission by editing a saved record.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx
from provider_replay import ReplayMismatch, request_digest
from research_sessions_part1 import investigation, provider_response, skeptic
from test_research_iteration_contracts import SUPERVISOR_RESPONSE

from sigma.research_budget import totals

Record = dict[str, Any]
Reader = Callable[[], Record]
Validator = Callable[[Record], Mapping[str, Any]]


@dataclass(frozen=True, slots=True)
class ObservedWire:
    call_id: str
    purpose: str
    digest: str
    body_bytes: int
    cap: int
    input_tokens: int
    output_tokens: int


@dataclass(slots=True)
class BoundedWireFixture:
    """Inspect persisted reservations at the actual mock HTTP transport."""

    read: Reader
    validate: Validator
    overrun_purpose: str | None = None
    observations: list[ObservedWire] = field(default_factory=list)

    def _require(self, condition: bool, detail: str) -> None:
        if not condition:
            raise ReplayMismatch(detail)

    def _observe(self, request: httpx.Request) -> tuple[ObservedWire, Record]:
        digest = request_digest(request)
        payload = json.loads(request.content)
        record = self.read()
        marker = self.validate(record)
        ledger = record["hard_budget_ledger"]
        cap = payload.get("max_output_tokens")
        name = (payload.get("text") or {}).get("format", {}).get("name")
        purposes = {
            "research_investigator": "investigator",
            "research_skeptic": "skeptic",
            "administrative_obligation_curation": "obligation_curation",
            None: "supervisor",
        }
        self._require(name in purposes, "Unexpected bounded-arm provider route")
        purpose = purposes[name]
        self._require(
            ledger.get("strict_output_cap") is True
            and not ledger.get("strict_integrity_error")
            and not ledger.get("blocked_reason"),
            "Transport reached after a budget fence",
        )
        self._require(
            payload.get("model") == marker["model"]
            and payload.get("reasoning", {}).get("effort") == marker["reasoning_effort"]
            and type(cap) is int
            and 1 <= cap <= marker["limits"]["output_tokens_per_call"],
            "Actual wire disagrees with frozen model, effort or output ceiling",
        )
        used = {item.call_id for item in self.observations}
        rows = [
            row
            for row in ledger["calls"]
            if row["status"] == "reserved"
            and row["call_id"] not in used
            and row.get("request_body_bytes") == len(request.content)
            and row.get("output_token_reservation") == cap
        ]
        # The role wire may be attached to the accepted/pending step audit;
        # Supervisor and curation retain the corresponding request journal.
        def has_digest(row: Record) -> bool:
            candidates = [row]
            for item in record.get("steps", []):
                if item.get("id") == row["call_id"]:
                    candidates.append(item.get("provider_input_audit") or {})
            for item in record.get("obligation_curation_attempts", []):
                if item.get("request_id") == row["call_id"]:
                    candidates.append(item)
            return any(item.get("request_body_sha256") == digest for item in candidates)

        rows = [row for row in rows if has_digest(row)]
        self._require(len(rows) == 1, "No unique persisted exact-wire reservation")
        row = rows[0]
        limits = marker["limits"]
        minimum_cost = (
            row["input_token_bound"] * limits["input_price_per_million"]
            + cap * limits["output_price_per_million"]
        ) / 1_000_000
        self._require(
            row["input_token_bound"] >= len(request.content)
            and row["cost_bound_usd"] >= minimum_cost,
            "Underheld request reservation",
        )
        used_or_held = totals(ledger)
        self._require(
            used_or_held["calls_including_unknown"] <= limits["call_limit"]
            and used_or_held["input_tokens_used_or_reserved"] <= limits["input_token_limit"]
            and used_or_held["cost_usd_used_or_reserved"] <= limits["cost_limit_usd"],
            "Authoritative aggregate reservation exceeds declared arm limits",
        )
        if "total_output_token_limit" in limits:
            self._require(
                used_or_held["output_tokens_used_or_reserved"] <= limits["total_output_token_limit"],
                "Authoritative aggregate output reservation exceeds declared ceiling",
            )
        output_tokens = cap + 1 if purpose == self.overrun_purpose else min(5, cap)
        observation = ObservedWire(
            row["call_id"], purpose, digest, len(request.content), cap, 10, output_tokens
        )
        self.observations.append(observation)
        return observation, payload

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        observation, payload = self._observe(request)
        purpose = observation.purpose
        if purpose == "supervisor":
            raw = {"status": "completed", "output_text": SUPERVISOR_RESPONSE}
        else:
            context = payload["input"]
            if isinstance(context, list):
                context = context[0]["content"]
            context = json.loads(context)
            if purpose == "obligation_curation":
                output = {
                    "base_revision": context["base_revision"],
                    "groups": [],
                    "attention": [],
                }
            else:
                cycle = context["cycle"]
                output = investigation(cycle) if purpose == "investigator" else skeptic(cycle)
                if "adaptive_iteration" in context:
                    output["next_opportunities"] = []
                    if purpose == "skeptic":
                        output["prior_opportunity_outcome"] = None
                if "context_retrieval_results" in context:
                    output["context_requests"] = []
                if purpose == "investigator":
                    # A proposal is not authorization to execute a tool.
                    output["python_code"] = "print('bounded fixture must not execute')"
                    self._require(
                        not context.get("execution_tools"),
                        "Bounded arm exposed external execution tools",
                    )
            raw = provider_response(output)
        raw["usage"] = {
            "input_tokens": observation.input_tokens,
            "output_tokens": observation.output_tokens,
        }
        return httpx.Response(200, json=raw)

    def assert_accounted(self, expected: set[str], *, overrun: bool = False) -> None:
        """Require actual purposes and actual charge, not merely an ended status."""
        record = self.read()
        ledger = record["hard_budget_ledger"]
        assert expected <= {item.purpose for item in self.observations}
        assert len({item.call_id for item in self.observations}) == len(self.observations)
        rows = {item["call_id"]: item for item in ledger["calls"]}
        for item in self.observations:
            row = rows[item.call_id]
            assert row["status"] == "settled"
            assert row["input_tokens"] == item.input_tokens
            assert row["output_tokens"] == item.output_tokens
            assert row["request_body_bytes"] == item.body_bytes
            assert row["output_token_reservation"] == item.cap
            minimum_cost = (
                item.input_tokens * ledger["input_price_per_million"]
                + item.output_tokens * ledger["output_price_per_million"]
            ) / 1_000_000
            assert row["cost_bound_usd"] >= minimum_cost
        assert set(rows) == {item.call_id for item in self.observations}
        if overrun:
            assert ledger.get("strict_integrity_error")
            assert ledger.get("blocked_reason")
            assert self.observations[-1].output_tokens > self.observations[-1].cap
        else:
            assert not ledger.get("strict_integrity_error")


async def assert_resume_does_not_replay(
    fixture: BoundedWireFixture,
    resume: Callable[[], Awaitable[Any]],
    wait: Callable[[], Awaitable[Any]],
    rejected: type[Exception],
) -> None:
    """Invoke actual Resume and preserve its durable known-overrun charge."""
    before = json.loads(json.dumps(fixture.read()["hard_budget_ledger"]))
    observations = tuple(fixture.observations)
    try:
        await resume()
    except rejected:
        pass
    else:
        await wait()
    after = fixture.read()["hard_budget_ledger"]
    assert after["calls"] == before["calls"]
    assert after["strict_integrity_error"] == before["strict_integrity_error"]
    assert tuple(fixture.observations) == observations
