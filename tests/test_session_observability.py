"""Provider-free tests of canonical session observability."""

import hashlib
import json
import sys
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from importlib import import_module
from itertools import permutations
from typing import Any
from unittest.mock import patch

from sigma import research_budget, research_metrics
from sigma import session_observability as obs


def _at(seconds: int) -> datetime:
    return datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=seconds)


def _usage(inp: int, out: int) -> dict[str, int]:
    return {"input_tokens": inp, "output_tokens": out}


def run() -> dict[str, Any]:
    _test_auxiliary_inventory()
    _test_economics()
    _test_independent_rq()
    _test_advancement_checkpoints()
    _test_advancement_attention_and_slots()
    _test_advancement_conflicting_coverage()
    _test_stage0_packets()
    assert (
        obs.observed_reasoning(
            {"usage": {"output_tokens": 12, "output_tokens_details": {"reasoning_tokens": 8}}}
        )
        == 8
    )
    assert (
        obs.observed_reasoning(
            {"usage": {"output_tokens": 12, "output_tokens_details": {"reasoning_tokens": 13}}}
        )
        is None
    )
    record: dict[str, Any] = {
        "status": "queued",
        "created_at": _at(0).isoformat(),
        "started_at": _at(0).isoformat(),
        "observability_clock": obs.new_clock(_at(0).isoformat()),
    }
    obs.checkpoint_clock(record, _at(1))
    record["status"] = "running"
    obs.checkpoint_clock(record, _at(2))
    assert obs.session_times(record, _at(10)) == {
        "wall_seconds": 10,
        "active_seconds": 10,
        "active_seconds_lower_bound": 2,
    }
    # Concurrent provider calls can consume sixteen call-seconds in ten active
    # seconds, and queue/worker transitions must not count overlapping time twice.
    concurrent = [
        {"status": "completed", "provider_attempt_duration_seconds": 8},
        {"status": "completed", "provider_attempt_duration_seconds": 8},
    ]
    assert obs.aggregate_attempt_seconds(concurrent, 0) == 16
    record["status"] = "paused"
    obs.checkpoint_clock(record, _at(10))
    obs.checkpoint_clock(record, _at(20))
    assert obs.session_times(record, _at(20)) == {
        "wall_seconds": 20,
        "active_seconds": 10,
        "active_seconds_lower_bound": 10,
    }
    record["status"] = "queued"
    obs.checkpoint_clock(record, _at(30))
    record["status"] = "ended"
    obs.checkpoint_clock(record, _at(40))
    obs.checkpoint_clock(record, _at(50))
    assert obs.session_times(record, _at(50)) == {
        "wall_seconds": 40,
        "active_seconds": 20,
        "active_seconds_lower_bound": 20,
    }

    interrupted = deepcopy(record)
    interrupted["status"] = "running"
    obs.checkpoint_clock(interrupted, _at(60))
    obs.invalidate_open_clock(interrupted)
    interrupted["status"] = "paused"
    obs.checkpoint_clock(interrupted, _at(90))
    assert obs.session_times(interrupted, _at(100))["active_seconds"] is None
    assert obs.session_times(interrupted, _at(100))["active_seconds_lower_bound"] == 20
    interrupted["status"] = "running"
    obs.checkpoint_clock(interrupted, _at(110))
    assert obs.session_times(interrupted, _at(120))["active_seconds"] is None
    historical = {key: value for key, value in record.items() if key != "observability_clock"}
    historical["updated_at"] = _at(40).isoformat()
    assert obs.session_times(historical, _at(50)) == {
        "wall_seconds": 40,
        "active_seconds": None,
        "active_seconds_lower_bound": None,
    }
    historical["events"] = [{"kind": "queued"}, {"kind": "completed"}]
    assert obs.session_times(historical, _at(50))["active_seconds"] is None
    historical["events"].insert(1, {"kind": "paused"})
    assert obs.session_times(historical, _at(50))["active_seconds"] is None
    rollback = deepcopy(record)
    rollback["status"] = "running"
    obs.checkpoint_clock(rollback, _at(60))
    obs.checkpoint_clock(rollback, _at(55))
    obs.checkpoint_clock(rollback, _at(70))
    assert obs.session_times(rollback, _at(70))["active_seconds"] is None
    assert obs.session_times(rollback, _at(70))["active_seconds_lower_bound"] == 30

    common = {"strategy_id": "s", "cycle": 1, "model": "gpt-6.1-sol"}
    investigator = {
        **common,
        "id": "i",
        "role": "investigator",
        "status": "completed",
        "token_usage": _usage(10, 4),
        "provider_attempt_duration_seconds": 8,
        "execution_tools": [
            {
                "runtime": "python",
                "available": True,
                "image_id": "sha256:" + "a" * 64,
                "observed_at": _at(1).isoformat(),
            }
        ],
    }
    record.update(
        {
            "calls_used": 8,
            "mode": "chatgpt",
            "steps": [
                investigator,
                deepcopy(investigator),
                {
                    **common,
                    "id": "quota",
                    "role": "skeptic",
                    "status": "failed",
                    "failure_kind": "provider_limited",
                    "provider_http_status": 429,
                    "provider_error_code": "subscription_sharing_usage_limit_exceeded",
                    "provider_attempt_duration_seconds": 2,
                },
                {
                    **common,
                    "id": "timeout",
                    "role": "skeptic",
                    "status": "failed",
                    "failure_kind": "timeout",
                    "provider_attempt_duration_seconds": 3,
                },
                {
                    **common,
                    "id": "s",
                    "role": "skeptic",
                    "status": "completed",
                    "token_usage": _usage(6, 3),
                    "provider_attempt_duration_seconds": 7,
                    "execution_tools": [
                        {
                            "runtime": "python",
                            "available": False,
                            "image_id": None,
                            "observed_at": _at(5).isoformat(),
                        }
                    ],
                },
                {
                    **common,
                    "id": "denied",
                    "cycle": 2,
                    "role": "investigator",
                    "status": "failed",
                    "attempt_status": "not_dispatched",
                },
                {
                    **common,
                    "id": "interrupted",
                    "cycle": 2,
                    "role": "investigator",
                    "status": "interrupted",
                    "attempt_status": "unknown",
                },
                {
                    **common,
                    "id": "invalid",
                    "cycle": 3,
                    "role": "investigator",
                    "status": "failed",
                    "failure_kind": "response_invalid",
                    "token_usage_status": "reported",
                    "token_usage": _usage(2, 1),
                    "provider_attempt_duration_seconds": 4,
                },
            ],
            "supervisor_reviews": [
                {
                    **common,
                    "id": "review",
                    "status": "completed",
                    "assessment": {"action": "continue"},
                    "token_usage": _usage(3, 2),
                    "attempt_status": "settled",
                    "provider_attempt_duration_seconds": 2,
                }
            ],
            "reference_compilation": {
                "status": "fallback",
                "attempts": [
                    {
                        "number": 1,
                        "status": "completed",
                        "model": "gpt-6.1-sol",
                        "usage_status": "known",
                        "token_usage": _usage(5, 2),
                        "provider_attempt_duration_seconds": 3,
                    },
                    {"number": 1, "status": "completed", "usage_status": "unknown"},
                    {"number": 2, "status": "unknown", "usage_status": "unknown"},
                ],
            },
            "artifacts": [],
        }
    )
    snapshot = deepcopy(record)
    rows, gap = obs.attempts(record)
    attempted = [row for row in rows if row.get("attempt_status") != "not_dispatched"]
    assert len(attempted) == 9 and gap == 1
    assert obs.accepted_counts(obs.unique_rows(record["steps"]), rows) == {
        "research_calls": 2,
        "accepted_investigator_calls": 1,
        "accepted_skeptic_calls": 1,
        "supervisor_reviews": 1,
    }
    reported = [usage for row in attempted if (usage := obs.reported_usage(row)) is not None]
    assert len(reported) == 4
    total = sum(
        int(usage["input_tokens"] or 0) + int(usage["output_tokens"] or 0) for usage in reported
    )
    assert total == 31
    assert not obs.inventory_complete(record, rows, gap)
    assert sum(bool(row.get("observability_conflict")) for row in rows) == 1
    assert obs.aggregate_attempt_seconds(attempted, gap) is None
    assert obs.limit_categories(attempted) == {"subscription_usage_exhausted": 1}
    assert obs.limit_categories(
        [{"provider_http_status": 429, "failure_kind": "provider_limited"}]
    ) == {"http_429_unspecified": 1}
    assert obs.reported_usage({"status": "completed", "token_usage": _usage(-1, 0)}) is None
    assert obs.reported_usage({"status": "completed", "token_usage": _usage(0, 0)}) == {
        "input_tokens": 0,
        "output_tokens": 0,
        "cached_input_tokens": None,
    }
    tools = obs.tool_observations(obs.unique_rows(record["steps"]))
    assert tools["python"]["available"] is False and tools["python"]["step_id"] == "s"
    assert obs.tool_observations([]) == {}
    assert record == snapshot
    settings: dict[str, Any] = {
        "session_settings": {"name": "private", "turn_limit": 5},
        "mode": "chatgpt",
    }
    effective = obs.execution_settings(settings)
    settings["session_settings"]["turn_limit"] = 10
    assert effective == {"turn_limit": 5, "mode": "chatgpt"}
    assert obs.compiler_execution({}) == {"attempt_id": None}
    assert obs.observed_cache(
        {
            "usage": {
                "input_tokens": 7,
                "output_tokens": 3,
                "input_tokens_details": {"cached_tokens": "bad"},
            }
        }
    ) == {"observed_cache_metadata_status": "malformed"}
    assert (
        obs.reported_usage(
            {"status": "failed", "attempt_status": "usage_estimated", "token_usage": _usage(4, 5)}
        )
        is None
    )
    conflicting = obs.unique_rows(
        [
            {"id": "same", "status": "completed", "token_usage": _usage(1, 2)},
            {"id": "same", "status": "failed", "token_usage": _usage(7, 8)},
        ]
    )
    assert len(conflicting) == 1 and conflicting[0]["observability_conflict"]
    assert obs.reported_usage(conflicting[0]) is None
    assert obs.dispatch_uncertain(conflicting[0])
    received = {
        "id": "audit",
        "role": "investigator",
        "status": "completed",
        "provider_input_audit": {
            "kind": "exact_provider_request_body",
            "status": "provider_response_received",
            "request_body_sha256": "a" * 64,
            "request_body_compressed": "not part of the diagnostic comparison",
        },
    }
    sparse = {"id": "audit", "provider_input_audit": {"kind": "exact_provider_request_body"}}
    contrary = {
        **received,
        "provider_input_audit": {"status": "call_failed_dispatch_unknown"},
    }
    for order in permutations([received, sparse, contrary]):
        reconciled = obs.unique_rows(list(order))
        assert len(reconciled) == 1
        assert reconciled[0]["observability_conflict"]
        assert obs.receipt_state(reconciled[0]) == "uncertain"
    for order in permutations([received, sparse]):
        reconciled = obs.unique_rows(list(order))
        assert obs.receipt_state(reconciled[0]) == "uncertain"
        assert "request_body_compressed" not in reconciled[0]["provider_input_audit"]
    legacy = {
        **received,
        "provider_input_audit": {
            "kind": "exact_provider_request_body",
            "status": "provider_response_received",
        },
    }
    for order in permutations([legacy, sparse]):
        assert obs.receipt_state(obs.unique_rows(list(order))[0]) == "confirmed"
    for key, left, right in (
        ("mode", "chatgpt", "mock"),
        ("provider_request_id", "req-a", "req-b"),
        ("diagnostic_provider_error_code", "rate_limit_exceeded", "insufficient_quota"),
        ("failure_kind", "timeout", "provider_rejected"),
    ):
        for order in permutations([{**received, key: left}, {**received, key: right}]):
            assert obs.receipt_state(obs.unique_rows(list(order))[0]) == "uncertain"
    for order in permutations(
        [
            {**received, "provider_request_id": "req-a"},
            {"id": "audit", "provider_input_audit": {"provider_request_id": "req-b"}},
        ]
    ):
        assert obs.receipt_state(obs.unique_rows(list(order))[0]) == "uncertain"
    assert received["provider_input_audit"]["request_body_compressed"]
    compiler = {"number": 1, "status": "completed", "provider_http_status": 200}
    for order in permutations(
        [{**compiler, "id": "compiler-a"}, {**compiler, "attempt_id": "compiler-b"}]
    ):
        duplicate_record = {
            "calls_used": 0,
            "steps": [],
            "reference_compilation": {"status": "fallback", "attempts": list(order)},
        }
        projected, missing = obs.attempts(duplicate_record)
        assert len(projected) == 1
        assert projected[0]["observability_conflict"]
        assert obs.receipt_state(projected[0]) == "uncertain"
        assert not obs.inventory_complete(duplicate_record, projected, missing)
    local = {"id": "local", "role": "investigator", "status": "completed"}
    metered = {**local, "token_usage_status": "reported", "token_usage": _usage(3, 2)}
    assert obs.receipt_state(local) == "uncertain"
    assert obs.receipt_state(metered) == "confirmed"
    assert obs.receipt_state(metered, simulated=True) == "simulated"
    assert obs.reported_usage(metered, simulated=True) is None
    assert obs.reported_usage({**metered, "mode": "mock"}) is None
    for status in ("preparing", "reserved"):
        assert obs.reported_usage({**metered, "attempt_status": status}) is None
    estimated = {**local, "attempt_status": "usage_estimated", "token_usage": _usage(3, 2)}
    assert obs.reported_usage(estimated) is None
    assert obs.reported_usage({**estimated, "token_usage_status": "reported"}) is not None
    assert obs.receipt_state({**metered, "id": "a", "attempt_id": "b"}) == "uncertain"
    contradictory = {
        **legacy,
        "provider_request_id": "a",
        "provider_input_audit": {**legacy["provider_input_audit"], "provider_request_id": "b"},
    }
    assert obs.receipt_state(contradictory) == "uncertain"
    for order in permutations(
        [
            {**metered, "id": "a", "attempt_id": "a"},
            {**metered, "id": "b", "attempt_id": "a"},
            {**metered, "id": "b", "attempt_id": "c"},
        ]
    ):
        rows = obs.unique_rows(list(order))
        assert len(rows) == 1 and rows[0]["observability_conflict"]
        assert obs.receipt_state(rows[0]) == "uncertain"
    assert obs.receipt_state({**metered, "attempt_status": "not_dispatched"}) == "not_dispatched"
    assert obs.receipt_state({**metered, "attempt_status": "preparing"}) == "uncertain"
    assert obs.receipt_state({**metered, "id": None}) == "uncertain"
    assert obs.receipt_state({**metered, "token_usage": _usage(-1, 2)}) == "uncertain"
    assert obs.receipt_state({**local, "provider_http_status": 429}) == "uncertain"
    assert obs.receipt_state({**local, "provider_http_status": 999}) == "uncertain"
    assert (
        obs.receipt_state(
            {**local, "provider_http_status": 429, "provider_response_channel": "http"}
        )
        == "confirmed"
    )
    # Real start_session can emit reference diagnostics before queued.
    # Require complete, ordered history and retain explicit resume causality.
    history = [
        {"sequence": 1, "kind": "references.retrieval.limited"},
        {"sequence": 2, "kind": "references.compilation.queued"},
        {"sequence": 3, "kind": "queued"},
        {"sequence": 4, "kind": "call.started"},
        {"sequence": 5, "kind": "paused"},
        {"sequence": 6, "kind": "resumed"},
        {"sequence": 7, "kind": "call.started"},
    ]
    before = obs.resume_sequence({"events": history[:5]})
    after = obs.resume_sequence({"events": history})
    assert before == 0 and after == 6
    assert obs.retry_origins(
        [
            {"id": "first", "cycle": 1, "role": "investigator", "resume_sequence": before},
            {"id": "second", "cycle": 1, "role": "investigator", "resume_sequence": after},
        ],
        "s",
    ) == {"automatic": 0, "operator": 1, "unknown": 0}
    assert obs.resume_sequence({"events": [{"sequence": 1, "kind": "queued"}]}) == 0
    assert obs.resume_sequence({"events": history[1:]}) is None
    assert obs.resume_sequence({"events": history[:4] + history[5:]}) is None
    assert obs.resume_sequence({"events": history[:2]}) is None
    assert obs.resume_sequence({"events": [{"sequence": 1, "kind": "resumed"}]}) is None
    assert (
        obs.resume_sequence(
            {"events": [{"sequence": 1, "kind": "call.started"}, {"sequence": 2, "kind": "queued"}]}
        )
        is None
    )
    assert (
        obs.resume_sequence(
            {"events": [{"sequence": 1, "kind": "queued"}, {"sequence": 2, "kind": "queued"}]}
        )
        is None
    )
    assert obs.retry_origins(
        [
            {"id": "a", "cycle": 1, "role": "investigator", "resume_sequence": 0},
            {
                "id": "b",
                "cycle": 1,
                "role": "investigator",
                "resume_sequence": 0,
                "automatic_retry_of": "a",
            },
            {"id": "c", "cycle": 1, "role": "investigator", "resume_sequence": 3},
        ],
        "s",
    ) == {"automatic": 1, "operator": 1, "unknown": 0}
    ledger = {
        "hard_budget_ledger": {
            "calls": [
                {"call_id": "a", "status": "settled", "cost_bound_usd": 0.01},
                {"call_id": "b", "status": "unknown", "cost_bound_usd": 0.02},
                {"call_id": "c", "status": "reserved", "cost_bound_usd": 0.03},
                {"call_id": "d", "status": "rejected", "cost_bound_usd": 0.0},
            ]
        }
    }
    assert obs.budget_observation(ledger)["ledger_cost_bound_usd_by_status"] == {
        "settled": 0.01,
        "unknown": 0.02,
        "reserved": 0.03,
        "rejected": 0.0,
    }
    return record


def _test_auxiliary_inventory() -> None:
    base = {
        "calls_used": 2,
        "steps": [
            {
                "id": "role",
                "role": "investigator",
                "status": "completed",
                "token_usage": {"input_tokens": 10, "output_tokens": 2},
            }
        ],
        "obligation_curation_attempts": [
            {"request_id": "aux", "status": "fallback", "attempt_status": "unknown"},
            {"request_id": "skip", "status": "fallback", "attempt_status": "not_dispatched"},
        ],
        "hard_budget_ledger": {
            "calls": [
                {
                    "call_id": "role",
                    "status": "settled",
                    "input_tokens": 10,
                    "output_tokens": 2,
                    "cost_bound_usd": 0.01,
                },
                {
                    "call_id": "aux",
                    "purpose": "obligation_curation",
                    "status": "unknown_curation_abandoned",
                    "input_token_bound": 80,
                    "output_token_reservation": 20,
                    "cost_bound_usd": 0.02,
                },
            ],
        },
    }
    before = deepcopy(base)
    legacy, legacy_gap = obs.attempts(base)
    assert len(legacy) == 1 and legacy_gap == 1
    rows, gap = obs.attempts(base, include_auxiliary=True)
    assert gap == 0 and obs.inventory_complete(base, rows, gap, include_auxiliary=True)
    assert obs.budget_observation(base)["ledger_inventory_complete"]
    accounting = obs.purpose_observation(base, rows)
    assert accounting["ledger_reconciled"]
    aux = accounting["by_purpose"]["obligation_curation"]
    assert aux["receipt_counts"] == {"uncertain": 1, "not_dispatched": 1}
    assert aux["known_held_input_tokens"] == 80
    assert aux["known_settled_input_tokens"] == 0
    assert base == before
    conflict = deepcopy(base)
    conflict["obligation_curation_attempts"][0]["request_id"] = "role"
    rows, gap = obs.attempts(conflict, include_auxiliary=True)
    assert not obs.inventory_complete(conflict, rows, gap, include_auxiliary=True)
    assert not obs.purpose_observation(conflict, rows)["ledger_reconciled"]
    for invalid in (
        {"purpose": "research"},
        {"role": "supervisor"},
        {"request_id": None},
        {"id": "role"},
    ):
        conflict = deepcopy(base)
        conflict["obligation_curation_attempts"][0].update(invalid)
        rows, gap = obs.attempts(conflict, include_auxiliary=True)
        assert not obs.inventory_complete(conflict, rows, gap, include_auxiliary=True)
        accounting = obs.purpose_observation(conflict, rows)
        assert not accounting["ledger_reconciled"]
        assert accounting["by_purpose"]["unattributed"]["attempt_status_counts"]
    for invalid in (
        {"status": "unknown_compiler_abandoned"},
        {"status": ["unknown"]},
        {"purpose": "not_a_real_purpose"},
        {"status": "settled", "input_tokens": 10, "output_tokens": 2},
    ):
        conflict = deepcopy(base)
        conflict["hard_budget_ledger"]["calls"][1].update(invalid)
        rows, _ = obs.attempts(conflict, include_auxiliary=True)
        assert not obs.purpose_observation(conflict, rows)["ledger_reconciled"]


def _test_stage0_packets() -> None:
    from sigma import rq_benchmarks as rq
    from sigma import rq_experiment_packets as packets

    cases = packets.frozen_cases()
    assert len(cases) == 6 and cases == packets.frozen_cases()
    assert len({case["sha256"] for case in cases}) == 6
    assert {(case["state"]["domain"], case["state"]["partition"]) for case in cases} == {
        (domain, partition)
        for domain in ("deductive", "empirical", "computational")
        for partition in ("development", "held_out")
    }
    for case in cases:
        assert case["sha256"] == rq.freeze(case["state"])
        assert len(case["state"]["starting_evidence"]) >= 3
        assert case["state"]["starting_findings"] == []
    state = cases[0]["state"]
    result = {
        "artifacts": [
            {
                "id": "finding-1",
                "claim_or_question": "Synthetic invariant measure claim.",
                "investigator_output": {
                    "reasoning_steps": [{"argument": "A finite matrix has a stationary vector."}],
                    "model": "PRIVATE_ARM_MARKER",
                },
                "supervisor_score": 10,
            }
        ],
        "steps": [
            {
                "id": "step-1",
                "role": "investigator",
                "status": "completed",
                "output": {"claim": "Synthetic role evidence."},
            },
            {
                "id": "supervisor-1",
                "role": "supervisor",
                "status": "completed",
                "output": {"response": "PRIVATE_ARM_MARKER"},
            },
        ],
        "outcome": {
            "metrics": {
                "economics": {
                    "session": {
                        "input_tokens": {"total": 100},
                        "output_tokens": {"total": None},
                    }
                }
            }
        },
    }
    original = deepcopy(result)
    kwargs: dict[str, Any] = {
        "blind_id": "random-case-4d31a9",
        "seed": 7,
        "controls": deepcopy(packets.FIXED_CONTROLS),
        "variant_settings": {"steering": "PRIVATE_ARM_MARKER"},
    }
    envelope = packets.make_review_packet(state, result, **kwargs)
    packet, binding = envelope["packet"], envelope["private_binding"]
    assert "PRIVATE_ARM_MARKER" not in json.dumps(packet)
    assert "supervisor-1" not in json.dumps(packet)
    assert "PRIVATE_ARM_MARKER" in json.dumps(binding)
    assert "reported_total_tokens" not in packet
    assert binding["packet_sha256"] == rq.freeze(packet)
    matched = packets.make_matched_packets(
        state,
        [result, deepcopy(result)],
        blind_ids=["blind-random-a-123", "blind-random-b-456"],
        seed=7,
        controls=deepcopy(packets.FIXED_CONTROLS),
        variant_settings=[{"steering": "light"}, {"steering": "heavy"}],
        experimental_setting="steering",
    )
    assert matched[0]["packet"]["blind_id"] != matched[1]["packet"]["blind_id"]
    assert "light" not in json.dumps(matched[0]["packet"])
    assert "heavy" not in json.dumps(matched[1]["packet"])
    assert matched[0]["private_binding"]["variant_settings"] == {"steering": "light"}
    try:
        packets.make_matched_packets(
            state,
            [result, deepcopy(result)],
            blind_ids=["blind-random-a-123", "blind-random-b-456"],
            seed=7,
            controls=deepcopy(packets.FIXED_CONTROLS),
            variant_settings=[
                {"steering": "light", "supervisor_effort": "low"},
                {"steering": "heavy", "supervisor_effort": "medium"},
            ],
            experimental_setting="steering",
        )
    except ValueError:
        pass
    else:
        raise AssertionError("Multiple changing experimental controls accepted")

    # No invented judgments: empty review remains unknown.
    unreviewed = packets.bind_review(
        packet,
        binding,
        state,
        result,
        [],
        reviewer_packet_sha256=binding["packet_sha256"],
    )
    assert unreviewed["evaluation"]["contributions_per_100k_tokens"] is None
    assert not unreviewed["evaluation"]["assessment_complete"]
    # Synthetic test-only judgment checks binding, never empirical efficacy.
    review = {
        "finding_id": "finding-1",
        "reviewer_kind": "human",
        "reviewer_id": "fixture-reviewer",
        "kind": "refinement",
        "rigor": "conditional",
        "importance": "local",
        "alignment": "objective",
        "evidence_ids": ["step-1"],
        "rationale": "Synthetic binding fixture.",
    }
    observed = packets.bind_review(
        packet,
        binding,
        state,
        result,
        [review],
        reviewer_packet_sha256=binding["packet_sha256"],
    )
    assert observed["evaluation"]["assessment_complete"]
    assert observed["evaluation"]["total_tokens"] is None
    assert rq.decode_observation(rq.encode_observation(observed)) == observed
    for altered_packet, altered_result, altered_review in (
        ({**packet, "objective": "Changed"}, result, review),
        (packet, {**result, "artifacts": [{"id": "finding-1", "claim": "Changed"}]}, review),
        (packet, result, {**review, "evidence_ids": ["supervisor-1"]}),
    ):
        try:
            packets.bind_review(
                altered_packet,
                binding,
                state,
                altered_result,
                [altered_review],
                reviewer_packet_sha256=binding["packet_sha256"],
            )
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid blind packet binding accepted")
    assert result == original
    print("PASS Stage-0 frozen balanced corpus and private blind packet/output binding")


def _test_economics() -> None:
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
    with (
        patch.dict(research_metrics._unit_cache, clear=True),
        patch.object(research_metrics, "_units", wraps=research_metrics._units) as units,
    ):
        for _ in range(2):
            cached = research_metrics.project(
                {},
                rows,
                rows,
                inventory_complete=True,
                unrecorded_attempts=0,
                estimate_cost=lambda model, usage: 0.1,
            )
            assert cached == projected
        # Four accepted attempts, three distinct exact request wires.
        assert units.call_count == 3
        altered = deepcopy(first)
        altered["provider_input_audit"]["request_body"]["input"] = json.dumps(
            {"prior_artifacts": ["bad"], "objective": "α"}, ensure_ascii=False
        )
        # An old declared digest never authorizes a cached wire analysis.
        research_metrics.project(
            {},
            [altered],
            [altered],
            inventory_complete=True,
            unrecorded_attempts=0,
            estimate_cost=lambda model, usage: 0.1,
        )
        assert units.call_count == 4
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
    skipped = {"id": "skipped", "status": "skipped", "cycle": 2, "strategy_id": "one"}
    slots = research_metrics.supervisor_slots({"supervisor_reviews": [skipped]}, [])
    assert slots[0]["status"] == "skipped" and not slots[0]["committed"]
    assert all(value is None for value in slots[0]["scores"].values())
    interleaved = research_metrics.supervisor_slots(
        {"supervisor_reviews": [skipped]},
        [
            {
                "id": "r3",
                "role": "supervisor",
                "strategy_id": "one",
                "cycle": 3,
                "status": "failed",
            },
            {
                "id": "r1",
                "role": "supervisor",
                "strategy_id": "one",
                "cycle": 1,
                "status": "completed",
            },
        ],
    )
    assert [row["cycle"] for row in interleaved] == [1, 2, 3]
    partial = deepcopy(first)
    partial["id"] = "unattributed"
    partial.pop("strategy_id")
    partial["token_usage"] = {"input_tokens": 17, "cached_input_tokens": 19}
    partial.pop("provider_input_audit")
    partial["token_usage_status"] = "partial_reported"
    unknown_scope = research_metrics.project(
        {"strategy_runs": [{"strategy_id": "one"}, {"strategy_id": "two"}]},
        [partial, first],
        [first],
        inventory_complete=True,
        unrecorded_attempts=0,
        estimate_cost=lambda model, usage: 0.1,
    )
    assert unknown_scope["session"]["input_tokens"]["total"] == 118
    assert unknown_scope["session"]["output_tokens"]["total"] is None
    assert unknown_scope["strategies"][1]["input_tokens"]["total"] is None
    assert unknown_scope["unattributed_usage"]["strategy"]["input_tokens"]["known_subtotal"] == 17
    assert "new" not in unknown_scope["attempts"][1]["context_reuse"]["byte_weights"]
    assert unknown_scope["attempts"][0]["cached_input_tokens"] is None
    raw_partial = {"usage": {"input_tokens": 17, "input_tokens_details": {"cached_tokens": 99}}}
    assert obs.partial_provider_usage(raw_partial) == {
        "input_tokens": 17,
        "output_tokens": None,
        "cached_input_tokens": None,
        "reasoning_tokens": None,
    }
    from sigma import research_sessions

    assert research_sessions._usage(raw_partial) is None
    assert research_sessions._usage({"usage": {**raw_partial["usage"], "output_tokens": 2}}) == {
        "input_tokens": 17,
        "output_tokens": 2,
        "cached_input_tokens": None,
    }

    # The export path must not expand every compressed request before applying its bound.
    saved = deepcopy(first)
    saved["provider_input_audit"].pop("request_body")
    expansions = []

    def expand(audit: dict[str, Any]) -> None:
        expansions.append(True)
        audit["request_body"] = first["provider_input_audit"]["request_body"]

    with patch.object(research_metrics, "MAX_ANALYZED_WIRE_BYTES", 1_000_000):
        bounded = research_metrics.from_saved_record(
            {"steps": [saved, {**saved, "id": "second"}], "calls_used": 2},
            expand_audit=expand,
            estimate_cost=lambda model, usage: None,
        )
    assert len(expansions) == 1
    assert bounded["wire_attempts_skipped_at_size_limit"] == 1
    assert bounded["session"]["input_tokens"]["known_subtotal"] == 202
    coverage = research_metrics.source_coverage(
        {
            "supplied_evidence_compilation": {
                "sources": [
                    {
                        "id": "doc",
                        "sha256": "a" * 64,
                        "extraction_quality": {"state": "adequate"},
                    },
                    {
                        "id": "doc",
                        "sha256": "b" * 64,
                        "extraction_quality": {"state": "inadequate"},
                    },
                    {"id": "legacy", "status": "retrieved"},
                ]
            }
        }
    )
    assert coverage["source_versions"] == 3
    assert coverage["extraction_quality"]["adequate"] == 1
    assert coverage["extraction_quality"]["inadequate"] == 1
    assert coverage["extraction_quality"]["unknown"] == 1
    assert coverage["inspected_claims"] is None
    optional = research_metrics.source_coverage(
        {
            "supplied_evidence_compilation": {"sources": []},
            "optional_external_evidence": [
                {
                    "id": "optional",
                    "status": "retrieved",
                    "content_sha256": "a" * 64,
                    "extraction_quality": {"state": "adequate"},
                }
            ],
        }
    )
    assert optional["inventory_scope"]["optional_saved_inventory"] is True
    assert optional["retrieval_status"]["retrieved"] == 1
    assert optional["source_versions"] == 1
    _test_passage_development()
    changes = research_metrics.recorded_research_changes(
        {"change_counts": {"repetition": 2, "refinement_recorded": 1}, "blockers": []}
    )
    assert changes["change_counts"] == {"repetition": 2, "refinement_recorded": 1}
    assert changes["independent_advancement_rate"] is None

    # Non-ASCII estimates use exact serialized UTF-8 bytes, not character count.
    ledger = research_budget.new_ledger(
        call_limit=3,
        input_token_limit=100_000,
        output_tokens_per_call=10,
        cost_limit_usd=1,
        input_price_per_million=2,
        output_price_per_million=4,
    )
    raw = json.dumps({"input": "λ漢字"}, ensure_ascii=False).encode()
    reservation = research_budget.reserve_before_dispatch(ledger, call_id="call", request_body=raw)
    assert reservation["estimated_input_tokens"] == (len(raw) + 3) // 4
    assert (
        reservation["input_token_bound"] == len(raw) + research_budget.INPUT_TOKEN_OVERHEAD_PER_CALL
    )
    assert reservation["estimate_input_price_per_million"] == 2
    assert reservation["estimate_price_basis"] == "session_frozen_budget_rates_uncached"
    research_budget.settle_after_response(ledger, call_id="call", input_tokens=9, output_tokens=3)
    research_budget.reserve_before_dispatch(ledger, call_id="uncertain", request_body=raw)
    research_budget.mark_unknown(ledger, call_id="uncertain")
    estimates = research_metrics.reservation_estimates({"hard_budget_ledger": ledger})
    assert estimates["observed_pairs"] == 1
    assert estimates["entries"][0]["actual_minus_estimate"] == 9 - (len(raw) + 3) // 4
    assert estimates["entries"][1]["settled_input_tokens"] is None
    assert estimates["entries"][1]["actual_minus_estimate"] is None
    assert estimates["entries"][0]["request_body_bytes"] == len(raw)
    assert estimates["entries"][0]["estimate_input_price_per_million"] == 2
    assert estimates["entries"][0]["estimate_output_price_per_million"] == 4
    assert estimates["entries"][0]["reserved_output_tokens"] == 10
    assert (
        estimates["entries"][0]["estimated_cost_usd_uncached_output_reservation"]
        == (reservation["estimated_cost_usd_uncached_output_reservation"])
    )
    from sigma import project_diagnostic_bundle

    snapshot = project_diagnostic_bundle._saved_evidence(
        json.dumps({"steps": [], "calls_used": 0, "hard_budget_ledger": ledger}).encode()
    )
    assert snapshot["economics"]["predispatch_estimates"] == estimates


def _test_passage_development() -> None:
    # This isolated adapter test substitutes the verifier. The real trusted
    # frozen source/span validation is covered by PURPLE and integrated replay.
    basis = {
        "epistemic_basis": "deductive",
        "cited_passage_ids": ["passage:one"],
        "inspection_status": "unknown",
        "independently_verified": False,
    }
    output = {
        "reasoning_steps": [
            {"basis_passage_ids": ["passage:one"], "passage_basis": basis},
            {"basis_passage_ids": ["passage:missing"], "passage_basis": basis},
            {"argument": "Legacy without passage provenance"},
        ]
    }
    record = {
        "artifacts": [
            {
                "id": "artifact",
                "strategy_id": "strategy",
                "strategy_cycle": 1,
                "investigator_output": output,
                "retracted_by_artifact_ids": ["later"],
            }
        ]
    }
    row = {
        "id": "attempt",
        "role": "investigator",
        "status": "completed",
        "strategy_id": "strategy",
        "cycle": 1,
        "output": output,
    }
    body = {
        "input": json.dumps(
            {
                "retrieved_source_passages": [
                    {
                        "id": "passage:one",
                        "source_id": "doc",
                        "content_sha256": "a" * 64,
                        "extract_sha256": "b" * 64,
                    }
                ]
            }
        )
    }
    with (
        patch.object(research_metrics, "find_spec", return_value=object()),
        patch.object(research_metrics, "import_module") as module,
    ):
        verifier = module.return_value
        verifier.passage_permissions.return_value = {"passage:one"}
        verifier.claim_basis.return_value = basis
        result = research_metrics.passage_development(record, row, body)
        assert result is not None
        assert result["unknown_claim_rows"] == 2
        links = result["validated_citation_relations"]
        assert len(links) == 1
        assert links[0]["withdrawn"] is True
        assert links[0]["inspection_status"] == "unknown"
        assert links[0]["independent_verification"] is None
        assert links[0]["passages"][0]["content_sha256"] == "a" * 64
        assert verifier.passage_permissions.call_args.kwargs["record"] is record
        assert (
            research_metrics.passage_development(record, {**row, "status": "failed"}, body) is None
        )
        verifier.passage_permissions.return_value = set()
        denied = research_metrics.passage_development(record, row, body)
        assert denied is not None and not denied["validated_citation_relations"]
    with patch.object(research_metrics, "find_spec", return_value=None):
        assert research_metrics.passage_development(record, row, body) is None


def _test_independent_rq() -> None:
    from sigma import rq_benchmarks as rq

    projects = rq.benchmark_projects()
    assert len(projects) == 6
    assert {item["state"]["domain"] for item in projects} == {
        "deductive",
        "empirical",
        "computational",
    }
    assert sum(item["state"]["partition"] == "held_out" for item in projects) == 3
    assert projects == rq.benchmark_projects()
    state = projects[0]["state"]
    original = deepcopy(state)

    def review(identifier: str, kind: str, importance: str) -> dict[str, Any]:
        return {
            "finding_id": identifier,
            "reviewer_kind": "human",
            "reviewer_id": "fixture-independent",
            "kind": kind,
            "rigor": "supported",
            "importance": importance,
            "alignment": "objective",
            "evidence_ids": ["e"],
            "rationale": "Synthetic independent evidence judgment.",
        }

    substantive = review("a", "new", "material")
    correction = review("b", "correction", "material")
    repeated = review("c", "repetition", "minor")
    meaningful = rq.evaluate(
        [substantive, correction, repeated],
        finding_ids={"a", "b", "c"},
        evidence_ids={"e"},
        total_tokens=200_000,
    )
    assert meaningful["material_supported_objective_contributions"] == 2
    assert meaningful["contributions_per_100k_tokens"] == 1
    assert meaningful["material_supported_contribution_kinds"]["correction"] == 1
    superficial = rq.evaluate([repeated], finding_ids={"c"}, evidence_ids={"e"}, total_tokens=10)
    assert superficial["contributions_per_100k_tokens"] == 0
    unknown = rq.evaluate(
        [{**substantive, "reviewer_kind": "supervisor"}],
        finding_ids={"a"},
        evidence_ids={"e"},
        total_tokens=100,
    )
    assert unknown["contributions_per_100k_tokens"] is None
    conflict = rq.evaluate(
        [substantive, {**substantive, "importance": "minor"}],
        finding_ids={"a"},
        evidence_ids={"e"},
        total_tokens=100,
    )
    assert conflict["unassessed_or_conflicting"] == 1
    assert rq.validated_evaluation(conflict) == conflict
    forged = {**unknown, "contributions_per_100k_tokens": 100}
    assert rq.validated_evaluation(forged) is None
    assert rq.advisory([forged] * 3, [])["state"] == "insufficient_independent_evidence"
    empty = rq.evaluate([], finding_ids=set(), evidence_ids=set(), total_tokens=100)
    assert empty["contributions_per_100k_tokens"] is None
    assert rq.advisory([superficial] * 3, [])["state"] == "insufficient_independent_evidence"
    assert rq.advisory([unknown] * 3, [])["state"] == "insufficient_independent_evidence"
    assert rq.advisory([superficial] * 3, [{"kind": "source"}])["state"] == "prerequisite_review"
    assert rq.advisory([superficial] * 3, [])["automatic_stop"] is False
    rates = research_metrics.obligation_rates(
        {
            "version": 2,
            "unavailable_session_count": 0,
            "obligations": [
                {
                    "obligation_id": "o1",
                    "alias_ids": ["legacy"],
                    "first_observed_at": "2026-01-01T01:00:00+00:00",
                    "disposition_history": [
                        {
                            "status": "addressed",
                            "timestamp": "2026-01-01T01:10:00+00:00",
                            "basis_validation": "accepted_exact_wire",
                        },
                        {"status": "unresolved", "timestamp": "2026-01-01T01:20:00+00:00"},
                    ],
                },
            ],
        },
        window_start="2026-01-01T01:00:00+00:00",
        window_end="2026-01-01T02:00:00+00:00",
    )
    assert rates["unique_created"] == rates["unique_addressed"] == rates["unique_reopened"] == 1
    assert rates["observed_aliases_all_time"] == 1
    assert rates["deduplication_rate"] is None
    assert rates["creation_per_hour"] == 1
    unordered = research_metrics.obligation_rates(
        {
            "unavailable_session_count": 0,
            "obligations": [
                {
                    "obligation_id": "o1",
                    "first_observed_at": "2026-01-01T01:00:00+00:00",
                    "disposition_history": [
                        {"status": "addressed", "observed_at": "2026-01-01T01:20:00+00:00"},
                        {"status": "unresolved", "observed_at": "2026-01-01T01:10:00+00:00"},
                    ],
                },
            ],
        },
        window_start="2026-01-01T01:00:00+00:00",
        window_end="2026-01-01T02:00:00+00:00",
    )
    assert unordered["status"] == "incomplete"
    assert unordered["resolution_per_hour"] is None
    assert unordered["unique_reopened"] == 0
    observed_ledger: dict[str, Any] = {
        "version": 2,
        "unavailable_session_count": 0,
        "disposition_history_complete": True,
        "observed_window": {
            "status": "available",
            "window_start": "2026-01-01T01:00:00+00:00",
            "window_end": "2026-01-01T02:00:00+00:00",
            "incomplete_session_count": 0,
        },
        "obligations": [
            {
                "obligation_id": "canonical",
                "first_observed_at": "2026-01-01T01:00:00+00:00",
                "disposition_history": [
                    {
                        "status": "addressed",
                        "observed_at": "2026-01-01T02:00:00+00:00",
                        "basis_validation": "accepted_exact_wire",
                    },
                ],
            }
        ],
    }
    observed = research_metrics.project_obligation_rates(observed_ledger)
    assert observed["unique_created"] == 1
    assert observed["unique_addressed"] == 1
    assert observed["resolution_per_hour"] == 1
    assert observed["deduplication_rate"] is None
    unsupported = deepcopy(observed_ledger)
    unsupported["counts"] = {"addressed": 0}
    unsupported["reported_counts"] = {"addressed": 1}
    unsupported["obligations"][0]["disposition_history"][0]["basis_validation"] = (
        "accepted_basis_unavailable"
    )
    unverified = research_metrics.project_obligation_rates(unsupported)
    assert unverified["unique_addressed"] == 0
    assert unverified["unique_reported_addressed"] == 1
    assert unverified["unique_unsupported_reported_addressed"] == 1
    assert unverified["current_effective_addressed"] == 0
    assert unverified["current_reported_addressed"] == 1
    assert unverified["resolution_per_hour"] == 0
    legacy_ledger = {**observed_ledger, "version": 1}
    assert research_metrics.project_obligation_rates(legacy_ledger)["resolution_per_hour"] is None
    invalidated = {**observed_ledger, "counts": {"addressed": 0}}
    history = research_metrics.project_obligation_rates(invalidated)
    assert history["unique_addressed"] == 1 and history["current_effective_addressed"] == 0
    partial = {**observed_ledger, "chronology_unknown_count": 1}
    assert research_metrics.project_obligation_rates(partial)["resolution_per_hour"] is None
    assert research_metrics.project_obligation_rates({})["status"] == "unavailable"
    # Canonical producer event identity, not wording or a guessed timestamp.
    timed = deepcopy(observed_ledger)
    timed["alias_history_complete"] = True
    event = {
        "kind": "canonical_alias_recorded",
        "event_id": "a" * 64,
        "canonical_id": "canonical",
        "alias_id": "b" * 64,
        "equivalence_key": "c" * 64,
        "merge_at": "2026-01-01T01:30:00+00:00",
        "observed_at": "2026-01-01T01:30:00+00:00",
    }
    timed["obligations"][0]["alias_observations"] = [
        event,
        deepcopy(event),
        {
            "kind": "equivalent_original_observed",
            "text": "Equivalent recorded wording",
            "observed_at": event["observed_at"],
            "merge_at": None,
        },
    ]
    dedup = research_metrics.project_obligation_rates(timed)
    assert dedup["observed_timed_alias_merges"] == 1
    assert dedup["equivalent_original_observations"] == 1
    assert dedup["deduplication_rate"] == 1
    assert (
        research_metrics.obligation_rates(
            timed,
            window_start="2026-01-01T01:00:00+00:00",
            window_end="2026-01-01T01:30:00+00:00",
        )["observed_timed_alias_merges"]
        == 0
    )
    assert (
        research_metrics.obligation_rates(
            timed,
            window_start="2026-01-01T01:30:00+00:00",
            window_end="2026-01-01T02:00:00+00:00",
        )["observed_timed_alias_merges"]
        == 1
    )
    legacy = {**timed, "alias_history_complete": False}
    assert research_metrics.project_obligation_rates(legacy)["deduplication_rate"] is None
    assert research_metrics.project_obligation_rates(legacy)["observed_timed_alias_merges"] == 1
    conflicting = deepcopy(timed)
    conflicting["obligations"][0]["alias_observations"].append({**event, "event_id": "d" * 64})
    rejected = research_metrics.project_obligation_rates(conflicting)
    assert rejected["observed_timed_alias_merges"] == 0
    assert rejected["conflicting_alias_event_count"] == 2
    assert rejected["deduplication_rate"] is None

    def observation(seed: int, variant: str, evaluation: dict[str, Any]) -> dict[str, Any]:
        result = {
            "artifacts": [
                {"id": identifier, "claim": variant} for identifier in evaluation["finding_ids"]
            ],
            "steps": [{"id": "e", "status": "completed", "output": {"argument": variant}}],
            "outcome": {
                "metrics": {
                    "economics": {
                        "session": {
                            "input_tokens": {"total": evaluation["total_tokens"]},
                            "output_tokens": {"total": 0},
                        }
                    }
                }
            },
        }
        return rq.replay_observation(
            state,
            result,
            evaluation["review_observations"],
            seed=seed,
            controls={"model": "fixture", "effort": "fixed"},
            variant_settings={"variant": variant},
            reviewed_output_sha256=rq.freeze(rq.replay_output(result)),
        )

    a = [observation(1, "a", superficial), observation(2, "a", superficial)]
    b = [observation(1, "b", meaningful), observation(2, "b", meaningful)]
    matched = rq.compare(state, a, b)
    assert matched["mean_rate_delta"] == 1
    assert matched["sample_rate_delta_stddev"] == 0
    assert state == original
    assert rq.decode_evaluation(rq.encode_evaluation(meaningful)) == meaningful
    assert rq.decode_observation(rq.encode_observation(a[0])) == a[0]
    # The private evaluation path refuses credential-like content without
    # mutating the reviewed output or invalidating a valid attestation.
    private_review = {
        **substantive,
        "rationale": "Synthetic credential marker: password=fixture-secret",
    }
    private_eval = rq.evaluate(
        [private_review], finding_ids={"a"}, evidence_ids={"e"}, total_tokens=100
    )
    assert private_eval["assessment_complete"]
    try:
        rq.encode_evaluation(private_eval)
    except ValueError:
        pass
    else:
        raise AssertionError("Credential-bearing independent evaluation exported")
    private_observation = observation(3, "a", private_eval)
    assert rq.validated_observation(private_observation) == private_observation
    try:
        rq.encode_observation(private_observation)
    except ValueError:
        pass
    else:
        raise AssertionError("Credential-bearing bound observation exported")
    for decoder in (rq.decode_evaluation, rq.decode_observation):
        try:
            decoder(b" " * (rq.MAX_EVALUATION_BYTES + 1))
        except ValueError:
            pass
        else:
            raise AssertionError("Oversized independent import accepted")

    assert rq.validated_observation(meaningful) is None
    fixture: dict[str, Any] = {
        "artifacts": [{"id": "a", "claim_or_question": "Synthetic result"}],
        "steps": [{"id": "e", "status": "completed", "output": {"argument": "fixture"}}],
        "outcome": {
            "metrics": {
                "economics": {
                    "session": {"input_tokens": {"total": 70}, "output_tokens": {"total": 30}}
                }
            }
        },
    }
    fixture_original = deepcopy(fixture)
    observation_digest = rq.freeze(rq.replay_output(fixture))
    replayed = rq.replay_observation(
        state,
        fixture,
        [substantive],
        seed=1,
        controls={"model": "fixture"},
        variant_settings={"variant": "a"},
        reviewed_output_sha256=observation_digest,
    )
    assert replayed["evaluation"]["total_tokens"] == 100
    assert rq.validate_replay_output(replayed["output"])
    assert rq.validated_observation(replayed) == replayed
    for key in ("finding_digests", "evidence_digests", "reported_total_tokens"):
        stripped = deepcopy(replayed)
        stripped["output"].pop(key)
        stripped["reviewed_output_sha256"] = rq.freeze(stripped["output"])
        assert rq.validated_observation(stripped) is None
    stale = deepcopy(replayed)
    stale["output"]["finding_digests"]["a"] = "f" * 64
    stale["reviewed_output_sha256"] = rq.freeze(stale["output"])
    stale.pop("review_binding_sha256")
    stale["review_binding_sha256"] = rq.freeze(stale)
    assert rq.validated_observation(stale) is None
    assert not rq.validate_replay_output({**replayed["output"], "evidence_digests": {}})
    assert replayed["evaluation"]["contributions_per_100k_tokens"] == 1000
    assert fixture == fixture_original
    saved_records: list[dict[str, Any]] = []
    windows: list[dict[str, Any]] = []
    for number in (1, 2, 3):
        saved = deepcopy(fixture)
        saved.update(
            id=f"session-{number}",
            project_id="project",
            session_number=number,
            status="ended",
            created_at=_at(number * 100).isoformat(),
            updated_at=_at(number * 100 + 90).isoformat(),
        )
        saved["artifacts"][0]["id"] = f"finding-{number}"
        saved["artifacts"][0]["claim_or_question"] = f"Repetition {number}"
        saved["steps"][0]["id"] = f"evidence-{number}"
        saved_records.append(saved)
        assessment = {
            **substantive,
            "finding_id": f"finding-{number}",
            "evidence_ids": [f"evidence-{number}"],
            "kind": "repetition",
            "importance": "minor",
        }
        observed = rq.replay_observation(
            state,
            saved,
            [assessment],
            seed=number,
            controls={},
            variant_settings={},
            reviewed_output_sha256=rq.freeze(rq.replay_output(saved)),
        )
        windows.append(rq.observed_window([saved], observed))
    assert rq.advisory(windows, [], saved_records=saved_records)["state"] == (
        "review_possible_diminishing_returns"
    )
    assert rq.advisory([windows[0]] * 3, [], saved_records=saved_records)["state"] == (
        "insufficient_independent_evidence"
    )
    assert rq.advisory(windows[::-1], [], saved_records=saved_records)["state"] == (
        "insufficient_independent_evidence"
    )
    overlap_records = deepcopy(saved_records)
    overlap_records[1]["created_at"] = _at(150).isoformat()
    overlap_windows = [
        rq.observed_window([record], window["observation"])
        for record, window in zip(overlap_records, windows, strict=True)
    ]
    assert rq.advisory(overlap_windows, [], saved_records=overlap_records)["state"] == (
        "insufficient_independent_evidence"
    )
    assert (
        research_metrics.attach_independent_advisory({}, windows, saved_records=saved_records)[
            "advisory"
        ]["state"]
        == "review_possible_diminishing_returns"
    )
    partial = rq.compare(state, a, [observation(1, "b", conflict), b[1]])
    assert partial["rate_pairs_available"] == 1
    for invalid in (
        [{**b[0], "evaluation": forged}, b[1]],
        [b[0], {**b[1], "variant_settings": {"variant": "a"}}],
        [b[0], {**b[1], "controls": {"model": "different"}}],
        [b[0], {**b[1], "output": {**b[1]["output"], "findings": ["tampered"]}}],
    ):
        try:
            rq.compare(state, a, invalid)
        except ValueError:
            pass
        else:
            raise AssertionError("Tampered or heterogeneous comparison accepted")
    try:
        rq.compare(state, a, [{**b[0], "starting_sha256": "bad"}, b[1]])
    except ValueError:
        pass
    else:
        raise AssertionError("Different starting states accepted")
    try:
        rq.compare(state, a, [{**b[0], "mode": "live"}, b[1]])
    except ValueError:
        pass
    else:
        raise AssertionError("Live benchmark observation accepted")


def run_integrated_measurement_checks() -> None:
    """Mandatory combined-tree fixture; missing peer code is a failure, not a skip."""
    lifecycle = import_module("sigma.obligation_lifecycle")
    quality = import_module("sigma.research_source_quality")
    note = "Verify whether a conditional boundary is sufficient"
    group = lifecycle.group_digest(note, strategy_id="strategy", assumptions=[])
    legacy = lifecycle.legacy_digest(
        note, project_id="project", strategy_id="strategy", assumptions=[]
    )
    identity_state = json.dumps(
        {"next": 2, "by_digest": {legacy: "o1"}, "groups": {group: "o1"}}
    ).encode()
    records = [
        {
            "id": "session",
            "project_id": "project",
            "created_at": _at(0).isoformat(),
            "updated_at": _at(3600).isoformat(),
            "steps": [],
            "artifacts": [
                {
                    "id": "artifact",
                    "strategy_id": "strategy",
                    "created_at": _at(100).isoformat(),
                    "open_obligations": [note],
                }
            ],
        }
    ]
    original = deepcopy(records)
    rates = research_metrics.frozen_obligation_rates(records, identity_state=identity_state)
    assert rates["unique_created"] == 1
    assert rates["creation_per_hour"] == 1
    assert rates["deduplication_rate"] is None
    assert records == original

    source_text = "The saved spectral boundary is a conditional mathematical claim."
    record = {
        "optional_external_evidence": [
            {
                "id": "saved-source",
                "status": "retrieved",
                "excerpt": source_text,
                "excerpt_sha256": hashlib.sha256(source_text.encode()).hexdigest(),
                "content_sha256": "a" * 64,
            }
        ]
    }
    found = quality.lookup_saved_passages(record, query="spectral boundary")
    assert found["status"] == "available"
    context = {"retrieved_source_passages": found["passages"]}
    passage = found["passages"][0]
    claim: dict[str, Any] = {"basis_passage_ids": [passage["id"]]}
    claim["passage_basis"] = quality.claim_basis(claim, context, record=record)
    row = {
        "id": "attempt",
        "role": "investigator",
        "status": "completed",
        "strategy_id": "strategy",
        "cycle": 1,
        "output": {"reasoning_steps": [claim]},
    }
    body = {"input": json.dumps(context)}
    result = research_metrics.passage_development(record, row, body)
    assert result is not None and len(result["validated_citation_relations"]) == 1
    assert result["validated_citation_relations"][0]["inspection_status"] == "unknown"
    altered = deepcopy(context)
    altered["retrieved_source_passages"][0]["text"] = "untrusted alteration"
    denied = research_metrics.passage_development(record, row, {"input": json.dumps(altered)})
    assert denied is not None and not denied["validated_citation_relations"]
    print("PASS integrated canonical obligation and trusted-source measurement")


def _test_canonical_resolution_export(path: Any) -> None:
    """Actual path-backed and immutable snapshot readers agree on accepted closure."""
    from uuid import uuid4

    from sigma.project_bundle import read_file, write_file
    from sigma.projects import initialize_project
    from sigma.research_evidence_catalog import build_catalog

    lifecycle = import_module("sigma.obligation_lifecycle")
    research_sessions = import_module("sigma.research_sessions")
    view = initialize_project(
        path, "Canonical rate fixture", "Verify a scoped claim.", research_mode="mathematical"
    )
    project_id = view.project.id
    strategy_id, sid = str(uuid4()), str(uuid4())
    note = "Verify whether every X is finite."
    group = lifecycle.group_digest(note, strategy_id=strategy_id, assumptions=[])
    legacy = lifecycle.legacy_digest(
        note, project_id=project_id, strategy_id=strategy_id, assumptions=[]
    )
    identity = json.dumps(
        {"next": 2, "by_digest": {legacy: "o1"}, "groups": {group: "o1"}}
    ).encode()
    identity_path = "research-sessions/obligation-ids.json"
    write_file(view.path, identity_path, identity)
    scope = {
        "session_id": sid,
        "project_id": project_id,
        "strategy_id": strategy_id,
        "assumptions": [],
    }
    proof = {
        **scope,
        "id": "first",
        "created_at": _at(100).isoformat(),
        "open_obligations": [note],
        "reasoning_steps": [{"argument": "An explicit complete supporting argument."}],
    }
    review = {
        "obligation_id": "o1",
        "status": "addressed",
        "basis_artifact_ids": ["first"],
        "basis_step_ids": [],
        "rationale": "Explicitly supported scoped fixture disposition.",
    }
    output = {"obligation_reviews": [review]}
    closed = {
        **scope,
        "id": "accepted-close",
        "created_at": _at(200).isoformat(),
        "strategy_cycle": 4,
        "open_obligations": [],
        "obligation_lifecycle_version": 1,
        "skeptic_output": output,
    }
    wire_context = {
        "strategy": {"id": strategy_id},
        "scheduler_version": 2,
        "prior_artifacts": [proof],
        "obligation_ledger": [{"obligation_id": "o1", "status": "unresolved"}],
        "context_manifest": {},
    }
    wire_context["evidence_catalog"] = build_catalog(wire_context)
    research_sessions._refresh_context_manifest_bytes(wire_context)
    audit = research_sessions._role_input_audit(
        {
            "model": "gpt-6-sol",
            "reasoning_effort": "medium",
            "mode": "chatgpt",
            "obligation_lifecycle_version": 1,
        },
        "skeptic",
        wire_context,
        None,
    )
    audit["status"] = "provider_response_received"
    step = {
        "role": "skeptic",
        "status": "completed",
        "strategy_id": strategy_id,
        "cycle": 4,
        "output": output,
        "provider_input_audit": audit,
    }
    record = {
        "id": sid,
        "session_number": 1,
        "project_id": project_id,
        "project_path": view.path,
        "strategy_id": strategy_id,
        "status": "ended",
        "created_at": _at(0).isoformat(),
        "updated_at": _at(3600).isoformat(),
        "artifacts": [proof, closed],
        "steps": [step],
    }
    for corrupt in (False, True):
        saved = deepcopy(record)
        if corrupt:
            saved["steps"][0]["provider_input_audit"]["request_body_sha256"] = "0" * 64
        research_sessions._save(view.path, saved)
        canonical = research_sessions.project_obligation_ledger(view.path)
        assert canonical["version"] == 2
        records, unavailable = research_sessions.read_session_snapshot(view.path)
        frozen = deepcopy(records)
        exported = research_metrics.frozen_obligation_rates(
            records,
            identity_state=read_file(view.path, identity_path),
            unavailable=unavailable,
        )
        assert exported == research_metrics.project_obligation_rates(canonical)
        assert records == frozen
        assert read_file(view.path, identity_path) == identity
        assert exported["unique_reported_addressed"] == 1
        assert exported["unique_addressed"] == (0 if corrupt else 1)
        assert exported["current_effective_addressed"] == (0 if corrupt else 1)
        assert exported["current_reported_addressed"] == 1
        assert exported["resolution_per_hour"] == (0 if corrupt else 1)
    print("PASS canonical v2 path-backed/frozen resolution rates and corrupted wire exclusion")


def _test_actual_canonical_alias_events(path: Any) -> None:
    """Exercise GREEN's actual durable allocator, retry and frozen consumer."""
    from uuid import uuid4

    from sigma.project_bundle import read_file
    from sigma.projects import initialize_project

    sessions = import_module("sigma.research_sessions")
    lifecycle = import_module("sigma.obligation_lifecycle")
    allocator = import_module("sigma.project_obligation_ids")
    view = initialize_project(path, "Alias event fixture", "Check a scoped claim.")
    project_id = view.project.id
    strategy_id, sid = str(uuid4()), str(uuid4())
    notes = ["Check whether every X is finite.", "Determine whether every X is finite."]
    groups = [
        lifecycle.group_digest(note, strategy_id=strategy_id, assumptions=[]) for note in notes
    ]
    assert groups[0] == groups[1]
    digests = [
        lifecycle.legacy_digest(
            note, project_id=project_id, strategy_id=strategy_id, assumptions=[]
        )
        for note in notes
    ]
    assert digests[0] != digests[1]
    group = groups[0]
    start = datetime.now(UTC)
    first, _ = allocator.assign_project_obligation_groups(view.path, {group: [digests[0]]})
    second, _ = allocator.assign_project_obligation_groups(view.path, {group: digests})
    assert first == second
    end = datetime.now(UTC)
    identity_member = "research-sessions/obligation-ids.json"
    frozen_identity = read_file(view.path, identity_member)
    again, _ = allocator.assign_project_obligation_groups(view.path, {group: digests})
    assert again == first
    assert read_file(view.path, identity_member) == frozen_identity
    record = {
        "id": sid,
        "session_number": 1,
        "project_id": project_id,
        "project_path": view.path,
        "strategy_id": strategy_id,
        "status": "ended",
        "created_at": start.isoformat(),
        "updated_at": end.isoformat(),
        "steps": [],
        "artifacts": [
            {
                "id": f"alias-{index}",
                "session_id": sid,
                "project_id": project_id,
                "strategy_id": strategy_id,
                "created_at": at.isoformat(),
                "open_obligations": [note],
            }
            for index, (note, at) in enumerate(zip(notes, (start, end), strict=True))
        ],
    }
    sessions._save(view.path, record)
    ledger = sessions.project_obligation_ledger(view.path)
    assert ledger["alias_history_complete"] is True, ledger
    assert len(ledger["obligations"]) == 1
    events = [
        event
        for event in ledger["obligations"][0]["alias_observations"]
        if event.get("kind") == "canonical_alias_recorded"
    ]
    assert len(events) == 1, events
    event = events[0]
    assert event["canonical_id"] == first[group]
    assert event["alias_id"] == digests[1]
    stamp = datetime.fromisoformat(event["merge_at"])
    assert start <= stamp <= end
    rates = research_metrics.project_obligation_rates(ledger)
    assert rates["observed_timed_alias_merges"] == 1
    assert abs(rates["deduplication_rate"] * (end - start).total_seconds() / 3600 - 1) < 1e-9
    records, unavailable = sessions.read_session_snapshot(view.path)
    assert (
        research_metrics.frozen_obligation_rates(
            records, identity_state=frozen_identity, unavailable=unavailable
        )
        == rates
    )
    assert read_file(view.path, identity_member) == frozen_identity
    print("PASS actual canonical alias event, retry idempotence and frozen window rate")


def _assert_partial_measurement(
    receipts: list[tuple[int, str, str]], saved: dict[str, Any], economics: dict[str, Any]
) -> None:
    """Reconcile an independent offline transport log to exact persisted receipt identities."""
    steps = saved["steps"]
    measured = economics["attempts"]
    summary = economics["session"]
    ledger = saved["hard_budget_ledger"]
    assert isinstance(ledger, dict), "Configured hard budget was not persisted"
    # Only bounded structural metadata: no raw requests, outputs or provider secrets.
    diagnostic = {
        "transport": [(cycle, role, digest[:12]) for cycle, role, digest in receipts[:4]],
        "saved": [
            {
                "id": row.get("id"),
                "role": row.get("role"),
                "cycle": row.get("cycle"),
                "usage": row.get("observed_token_usage"),
                "status": row.get("token_usage_status"),
                "budget": row.get("hard_budget_status"),
            }
            for row in steps[:4]
        ],
        "projected": [
            {
                key: row.get(key)
                for key in (
                    "attempt_id",
                    "role",
                    "cycle",
                    "receipt",
                    "input_tokens",
                    "output_tokens",
                )
            }
            for row in measured[:4]
        ],
        "input_summary": summary["input_tokens"],
        "output_summary": summary["output_tokens"],
        "ledger": [(row.get("call_id"), row.get("status")) for row in ledger["calls"][:4]],
    }
    # An unknown hard-budget receipt blocks subsequent provider dispatch.
    slots = [(cycle, role) for cycle, role, _ in receipts]
    assert slots == [(1, "investigator")], diagnostic
    assert len({digest for _, _, digest in receipts}) == len(receipts), diagnostic
    accepted_ids: set[str] = set()
    for cycle, role, digest in receipts:
        matches = [
            row
            for row in steps
            if row.get("cycle") == cycle
            and row.get("role") == role
            and row.get("provider_input_audit", {}).get("request_body_sha256") == digest
        ]
        assert len(matches) == 1, diagnostic
        step = matches[0]
        identifier = step["id"]
        assert isinstance(identifier, str) and identifier not in accepted_ids, diagnostic
        accepted_ids.add(identifier)
        assert step["provider_input_audit"]["status"] == "provider_response_received", diagnostic
        assert step["observed_token_usage"] == {
            "input_tokens": 17,
            "output_tokens": None,
            "cached_input_tokens": None,
            "reasoning_tokens": None,
        }, diagnostic
        assert step["token_usage_status"] == "unavailable", diagnostic
        assert step.get("hard_budget_status") == "unknown_usage_reserved", diagnostic
        projected = [row for row in measured if row.get("attempt_id") == identifier]
        assert len(projected) == 1, diagnostic
        row = projected[0]
        assert row["receipt"] == "confirmed", diagnostic
        assert (row["cycle"], row["role"]) == (cycle, role), diagnostic
        assert row["input_tokens"] == 17 and row["output_tokens"] is None, diagnostic
        assert row["cached_input_tokens"] is None, diagnostic
        assert row["api_rate_equivalent_usd"] is None, diagnostic
        reservations = [row for row in ledger["calls"] if row.get("call_id") == identifier]
        assert len(reservations) == 1 and reservations[0]["status"] == "unknown", diagnostic
        assert reservations[0]["input_token_bound"] > 0, diagnostic
        assert reservations[0]["output_token_reservation"] > 0, diagnostic
    # Do not permit an unobserved metered or duplicated attempt to explain the subtotal.
    assert len(accepted_ids) == len(receipts), diagnostic
    confirmed = [row["attempt_id"] for row in measured if row["receipt"] == "confirmed"]
    assert len(confirmed) == len(accepted_ids) and set(confirmed) == accepted_ids, diagnostic
    for row in measured:
        if row["attempt_id"] not in accepted_ids:
            assert row["input_tokens"] is None and row["output_tokens"] is None, diagnostic
    assert summary["input_tokens"]["reported_attempts"] == len(receipts), diagnostic
    assert summary["input_tokens"]["known_subtotal"] == 17 * len(receipts), diagnostic
    assert summary["output_tokens"]["reported_attempts"] == 0, diagnostic
    assert summary["output_tokens"]["total"] is None, diagnostic
    assert ledger["blocked_reason"], diagnostic
    print(
        f"PASS partial usage reconciliation: {len(receipts)} exact transport receipts, "
        f"{17 * len(receipts)} reported input tokens, unknown output and retained liability"
    )


def _assert_private_metrics_round_trip(
    path: Any, saved: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Capture actual saved production metrics through the private diagnostic archive."""
    from pathlib import Path

    from sigma import project_bundle, project_diagnostic_bundle, research_sessions

    source = Path(path)
    members = project_bundle._files(source, include_private=False)
    original = dict(members)
    raw_record = members[f"research-sessions/{saved['id']}.json"]
    projected = research_metrics.from_saved_record(
        json.loads(raw_record),
        expand_audit=research_sessions._expand_role_input_audit,
        estimate_cost=research_sessions._estimate_cost,
        identity_state=members.get("research-sessions/obligation-ids.json"),
    )
    captured = project_diagnostic_bundle.capture(
        source, members, budget=project_diagnostic_bundle.MAX_DIAGNOSTIC_BYTES
    )
    assert captured
    archive = project_diagnostic_bundle.encode(captured)
    assert archive["private"] is True
    decoded = project_diagnostic_bundle.decode(
        archive, members, budget=project_diagnostic_bundle.MAX_DIAGNOSTIC_BYTES
    )
    assert decoded == captured
    snapshot = next(
        json.loads(raw)
        for raw in decoded.values()
        if json.loads(raw)["source_session_id"] == saved["id"]
    )
    economics = snapshot["saved_evidence"]["economics"]
    # Every metric family survives compression/import, including nulls,
    # definitions, per-attempt settings, context estimates and provenance.
    assert set(projected) <= set(economics)
    assert {key: economics[key] for key in projected} == projected, [
        key for key in projected if economics.get(key) != projected[key]
    ]
    assert "project_obligation_rates" in economics
    assert economics["advancement_checkpoint"]["status"] == "recorded"
    assert economics["advisory"]["automatic_stop"] is False
    assert economics["definitions"] == projected["definitions"]
    assert all(
        key in economics
        for key in (
            "session",
            "roles",
            "strategies",
            "turns",
            "attempts",
            "retry_origins",
            "source_coverage",
            "recorded_research_changes",
            "predispatch_estimates",
            "supervisor_timeline",
        )
    )
    try:
        project_diagnostic_bundle.decode(archive, members, budget=1)
    except project_bundle.BundleError:
        pass
    else:
        raise AssertionError("Oversized private diagnostic import accepted")
    # Numeric category labels must survive, but never arbitrary metadata.
    numeric: dict[str, Any] = {
        "attempts": [
            {"context_allocation": {"byte_weights": {"audit_metadata": 4, "tool_metadata": 5}}}
        ]
    }
    assert project_diagnostic_bundle._clean_economics(numeric) == numeric
    # The compression coverage count is numeric, not a credential. Keep it
    # only at the canonical summary path and reject invalid counts/other paths.
    optimization = projected["context_optimization"]
    assert type(optimization["token_measured_attempts"]) is int
    assert 0 <= optimization["token_measured_attempts"] <= optimization["measured_attempts"]
    assert economics["context_optimization"] == optimization
    for count in (0, 3):
        optimization = {"context_optimization": {"token_measured_attempts": count}}
        assert project_diagnostic_bundle._clean_economics(optimization) == optimization
    for invalid_count in ("fixture-secret", True, -1, 1.5, None, {"token": "fixture-secret"}):
        invalid = {"context_optimization": {"token_measured_attempts": invalid_count}}
        assert project_diagnostic_bundle._clean_economics(invalid) == {"context_optimization": {}}
    unrelated = {
        "token_measured_attempts": 3,
        "context_optimization": {"nested": {"token_measured_attempts": 3}, "token": "secret"},
    }
    assert project_diagnostic_bundle._clean_economics(unrelated) == {
        "context_optimization": {"nested": {}}
    }
    bad_category = deepcopy(numeric)
    bad_category["attempts"][0]["context_allocation"]["byte_weights"]["audit_metadata"] = (
        "fixture-secret"
    )
    assert project_diagnostic_bundle._clean_economics(bad_category) != bad_category
    # Round-trip an explicit independent assessment bound to this saved result.
    # Fixture-only human judgments are supplied offline; no evaluator is called.
    from sigma import rq_benchmarks as rq

    result = {**saved, "outcome": {"metrics": {"economics": projected}}}
    output = rq.replay_output(result)
    assessments = [
        {
            "finding_id": identifier,
            "reviewer_kind": "human",
            "reviewer_id": "fixture-independent",
            "kind": "refinement",
            "rigor": "conditional",
            "importance": "local",
            "alignment": "objective",
            "evidence_ids": [identifier],
            "rationale": "Synthetic private export round-trip judgment.",
        }
        for identifier in output["finding_ids"]
    ]
    observation = rq.replay_observation(
        {"project_id": saved["project_id"], "session_id": saved["id"]},
        result,
        assessments,
        seed=1,
        controls={"model": saved["model"], "reasoning_effort": saved["reasoning_effort"]},
        variant_settings={"fixture": "private_archive"},
        reviewed_output_sha256=rq.freeze(output),
    )
    imported_observation = rq.decode_observation(rq.encode_observation(observation))
    assert imported_observation == observation
    evaluation = observation["evaluation"]
    assert rq.decode_evaluation(rq.encode_evaluation(evaluation)) == evaluation
    assert observation["output"]["reported_total_tokens"] == output["reported_total_tokens"]
    if projected["session"]["output_tokens"]["total"] is None:
        assert evaluation["total_tokens"] is None
        assert evaluation["contributions_per_100k_tokens"] is None
    # A valid digest and compression cannot authorize credential-bearing data.
    unsafe = deepcopy(snapshot)
    unsafe["saved_evidence"]["economics"]["authorization"] = "fixture-secret"
    raw = project_diagnostic_bundle._json(unsafe)
    digest = hashlib.sha256(raw).hexdigest()
    forged = {
        "version": archive["version"],
        "private": True,
        "sessions": {saved["id"]: [digest]},
        "blobs": {digest: project_bundle._compressed_member(raw)},
    }
    try:
        project_diagnostic_bundle.decode(
            forged, members, budget=project_diagnostic_bundle.MAX_DIAGNOSTIC_BYTES
        )
    except project_bundle.BundleError:
        pass
    else:
        raise AssertionError("Unsafe private economics import accepted")
    assert members == original
    assert project_bundle._files(source, include_private=False) == original
    print("PASS all private measurement families round-trip, bounds and passive import")
    return economics["advancement_checkpoint"], imported_observation


async def _production_measurement_fixture(path: Any, *, passage: bool) -> None:
    """Production scheduler and durable records under the existing offline transport."""
    from uuid import uuid4

    import httpx
    from provider_replay import synthetic_transport
    from research_sessions_part1 import investigation, provider_response, setup, skeptic, wait_for

    from sigma import research_sessions
    from sigma.context_optimization.wire_context import decode_context

    view, strategy, credential, config = await setup(path)
    limits = {
        **research_sessions.NEW_DEFAULT_LIMITS,
        "research_rounds": 2 if passage else 1,
        "turns_per_round": 1,
        "model_calls": 4 if passage else 2,
    }
    if not passage:
        # Unknown-liability assertions require a real configured hard budget.
        limits.update(
            maximum_input_tokens_per_session=200_000,
            maximum_estimated_cost_usd=10.0,
        )
    calls: list[tuple[int, str]] = []
    partial_receipts: list[tuple[int, str, str]] = []
    captured_checkpoints: list[dict[str, Any]] = []
    source = "A saved spectral boundary is a conditional mathematical claim."

    async def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        context = decode_context(payload["input"])
        cycle = context["cycle"]
        role = payload["text"]["format"]["name"]
        calls.append((cycle, role))
        if cycle == 2 and role == "research_investigator" and not captured_checkpoints:
            captured_checkpoints.append(research_sessions._read(str(path), started["id"]))
        if role == "research_investigator":
            output = investigation(cycle)
            if passage and cycle == 2:
                supplied = context["retrieved_source_passages"]
                assert supplied
                output["reasoning_steps"][0]["basis_passage_ids"] = [supplied[0]["id"]]
        else:
            output = skeptic(cycle)
            if passage and cycle == 1:
                output["context_requests"] = [
                    {"kind": "external_evidence", "target": "spectral boundary"}
                ]
        raw = provider_response(output)
        if not passage:
            assert role in ("research_investigator", "research_skeptic")
            digest = hashlib.sha256(request.content).hexdigest()
            partial_receipts.append((cycle, role.removeprefix("research_"), digest))
            raw["usage"] = {"input_tokens": 17, "input_tokens_details": {"cached_tokens": 99}}
        return httpx.Response(200, json=raw)

    async def defer_worker(*_args: Any) -> None:
        return None

    with (
        synthetic_transport(credential, config, handler),
        patch.object(research_sessions, "get_limits", return_value=limits),
        patch.object(research_sessions, "_worker", new=defer_worker),
    ):
        started = await research_sessions.start_session(
            str(path), strategy.id, str(uuid4()), view.project.id, credential["identity"]
        )
    record = research_sessions._read(str(path), started["id"])
    if not passage:
        assert isinstance(record["hard_budget_ledger"], dict), "Hard budget was not initialized"
        # This arm deliberately stops after its first partially metered call.
        # Capture its real pre-dispatch checkpoint rather than waiting for cycle 2.
        captured_checkpoints.append(deepcopy(record))
    if passage:
        assert record["research_context_version"] == 3
        record["optional_external_evidence"] = [
            {
                "id": "saved-source",
                "status": "retrieved",
                "excerpt": source,
                "excerpt_sha256": hashlib.sha256(source.encode()).hexdigest(),
                "content_sha256": "a" * 64,
            }
        ]
        research_sessions._save(str(path), record)
    with synthetic_transport(credential, config, handler):
        await research_sessions._worker(started["id"], str(path))
        finished = await wait_for(path, started["id"])
    saved = research_sessions._read(str(path), started["id"])
    economics = finished["outcome"]["metrics"]["economics"]
    if passage:
        assert len(calls) == 4 and finished["status"] == "ended"
        accepted = next(
            row for row in saved["steps"] if row["role"] == "investigator" and row["cycle"] == 2
        )
        assert (
            accepted["output"]["reasoning_steps"][0]["passage_basis"]["inspection_status"]
            == "unknown"
        )
        measured = next(row for row in economics["attempts"] if row["attempt_id"] == accepted["id"])
        links = measured["passage_development"]["validated_citation_relations"]
        assert links and links[0]["passages"][0]["source_id"] == "saved-source"
        assert links[0]["inspection_status"] == "unknown"
    else:
        _assert_partial_measurement(partial_receipts, saved, economics)
    imported_checkpoint, imported_observation = _assert_private_metrics_round_trip(path, saved)
    from sigma import research_advancement

    assert len(captured_checkpoints) == 1
    projections = [
        research_metrics.from_saved_record(
            checkpoint,
            expand_audit=research_sessions._expand_role_input_audit,
            estimate_cost=research_sessions._estimate_cost,
        )["advancement_checkpoint"]
        for checkpoint in (captured_checkpoints[0], saved)
    ]
    delta = research_advancement.compare(*projections)
    assert delta["new_findings"] == (1 if passage else 0)
    assert delta["independent_advancement"] is None
    assert (
        imported_checkpoint["reviewed_output_sha256"]
        == imported_observation["reviewed_output_sha256"]
    )
    reviewed_delta = research_advancement.compare(
        projections[0], imported_checkpoint, independent_observation=imported_observation
    )
    assert reviewed_delta["new_findings"] == delta["new_findings"]
    assert reviewed_delta["independent_advancement"]["assessed"] == (1 if passage else 0)
    assert reviewed_delta["independent_advancement"]["material_supported_contributions"] == 0
    if not passage:
        usage = delta["added_attempt_usage"]
        assert usage["input_tokens"]["known_subtotal"] == 17
        assert usage["output_tokens"]["total"] is None
        assert usage["api_rate_equivalent_usd"]["total"] is None
    print(
        "PASS actual saved " + ("source citation" if passage else "partial usage") + " measurement"
    )


def _run_production_measurement(*, passage: bool) -> None:
    import asyncio
    import os
    from pathlib import Path
    from tempfile import TemporaryDirectory

    with TemporaryDirectory(prefix="sigma-production-measurement-") as directory:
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
            if passage:
                _test_canonical_resolution_export(root / "projects" / "closure.json")
                _test_actual_canonical_alias_events(root / "projects" / "aliases.json")
            asyncio.run(
                _production_measurement_fixture(
                    root / "projects" / "measure.sigma", passage=passage
                )
            )


def _test_advancement_checkpoints() -> None:
    """A later checkpoint is neither a higher RQ self-score nor proof."""
    from sigma import research_advancement, rq_benchmarks

    desired = "Establish a bound.\nFind a counterexample."
    record: dict[str, Any] = {
        "id": "session",
        "project_id": "project",
        "problem": "Check a finite claim.",
        "desired_outcomes": desired,
        "updated_at": _at(10).isoformat(),
        "status": "paused",
        "artifacts": [],
        "steps": [],
        "calls_used": 0,
        "output_token_limit": 2048,
    }

    def artifact(identifier: str, sequence: int, claim: str) -> dict[str, Any]:
        return {
            "id": identifier,
            "project_id": "project",
            "session_id": "session",
            "strategy_id": "strategy",
            "sequence": sequence,
            "strategy_cycle": sequence,
            "created_at": _at(sequence).isoformat(),
            "claim_or_question": claim,
            "skeptic_output": {
                "scientific_evidence_review": {
                    "objective_requirements": ["Establish a bound."],
                    "rationale": "A recorded assessment, not an independently supported claim.",
                    "sufficiency": "insufficient",
                    "basis_artifact_ids": [],
                    "basis_step_numbers": [],
                }
            },
        }

    first = artifact("a", 1, "Bound proposed.")
    record["artifacts"] = [first]
    later = deepcopy(record)
    later["updated_at"] = _at(20).isoformat()
    repeated = artifact("b", 2, "Bound proposed.")
    negative = artifact("c", 3, "A counterexample was reported.")
    negative["coordinator_decision"] = "stop_decisive_counterexample"
    later["artifacts"].extend([repeated, negative])
    later["steps"].append(
        {
            "id": "attempt",
            "role": "skeptic",
            "strategy_id": "strategy",
            "cycle": 3,
            "status": "completed",
            "attempt_status": "settled",
            "token_usage_status": "unknown",
        }
    )
    later["calls_used"] = 1

    def projection(saved: dict[str, Any]) -> dict[str, Any]:
        return research_metrics.from_saved_record(
            saved,
            expand_audit=lambda _audit: None,
            estimate_cost=lambda _model, _usage: None,
        )

    a, b = projection(record), projection(later)
    x, y = a["advancement_checkpoint"], b["advancement_checkpoint"]
    assert x["status"] == y["status"] == "recorded"
    assert x["execution_settings"]["output_limit_tokens"] == 2048
    from sigma.project_diagnostic_bundle import _clean_economics

    assert _clean_economics(a) == a
    assert x["objective_coverage"]["requirements"]
    assert sum(row["assessment_reported"] for row in x["objective_coverage"]["requirements"]) == 1
    result = research_advancement.compare(x, y)
    assert result["new_findings"] == 2
    assert result["recorded_change_kinds"]["repetition"] == 1
    assert result["negative_results_reported"] == 1
    assert result["new_requirements_assessed"] == 0
    assert result["added_attempt_usage"]["input_tokens"]["total"] is None
    assert result["independent_advancement"] is None

    reviewed = {**later, "outcome": {"metrics": {"economics": b}}}
    output = rq_benchmarks.replay_output(reviewed)
    assessment = {
        "finding_id": "c",
        "reviewer_kind": "human",
        "reviewer_id": "synthetic-reviewer",
        "kind": "correction",
        "rigor": "supported",
        "importance": "material",
        "alignment": "objective",
        "rationale": "Synthetic fixture attestation, not empirical RQ evidence.",
        "evidence_ids": ["c"],
    }
    observation = rq_benchmarks.replay_observation(
        {"fixture": "checkpoint"},
        reviewed,
        [assessment],
        seed=0,
        controls={},
        variant_settings={"supervisor_mode": "light"},
        reviewed_output_sha256=rq_benchmarks.freeze(output),
    )
    delta = research_advancement.compare(x, y, independent_observation=observation)
    assert delta["independent_advancement"]["assessed"] == 1
    assert delta["independent_advancement"]["unassessed"] == 1
    assert delta["independent_advancement"]["supported_material_negative_results"] == 1
    assert delta["independent_advancement"]["contributions_per_100k_tokens"] is None
    administrative = {**assessment, "finding_id": "b", "kind": "administrative"}
    fully_reviewed = rq_benchmarks.replay_observation(
        {"fixture": "checkpoint"},
        reviewed,
        [assessment, administrative],
        seed=0,
        controls={},
        variant_settings={"supervisor_mode": "light"},
        reviewed_output_sha256=rq_benchmarks.freeze(output),
    )
    independent = research_advancement.compare(x, y, independent_observation=fully_reviewed)[
        "independent_advancement"
    ]
    assert independent["reviewed_change_kinds"] == {"administrative": 1, "correction": 1}
    assert independent["material_supported_contributions"] == 1
    assert independent["unassessed"] == 0
    revised = deepcopy(later)
    revised["artifacts"][0]["claim_or_question"] = "Corrected bound."
    revised["artifacts"][0]["coordinator_decision"] = "stop_decisive_counterexample"
    revised_economics = projection(revised)
    revised_result = {**revised, "outcome": {"metrics": {"economics": revised_economics}}}
    revised_output = rq_benchmarks.replay_output(revised_result)
    revision_review = {
        **assessment,
        "finding_id": "a",
        "earlier_content_sha256": rq_benchmarks.freeze(first),
        "later_content_sha256": rq_benchmarks.freeze(revised["artifacts"][0]),
    }
    revised_observation = rq_benchmarks.replay_observation(
        {"fixture": "checkpoint"},
        revised_result,
        [revision_review, assessment],
        seed=0,
        controls={},
        variant_settings={"supervisor_mode": "light"},
        reviewed_output_sha256=rq_benchmarks.freeze(revised_output),
    )
    result_with_revision = research_advancement.compare(
        x, revised_economics["advancement_checkpoint"], independent_observation=revised_observation
    )
    assert result_with_revision["substantive_revisions_recorded"] == 1
    assert result_with_revision["independent_advancement"]["revised_findings_assessed"] == 1
    assert result_with_revision["independent_advancement"]["material_supported_contributions"] == 2
    assert result_with_revision["negative_results_reported"] == 1
    assert result_with_revision["revised_negative_results_reported"] == 1
    assert result_with_revision["revised_findings_newly_reporting_negative_result"] == 1
    assert (
        result_with_revision["independent_advancement"]["supported_material_new_id_negatives"] == 1
    )
    assert (
        result_with_revision["independent_advancement"]["supported_material_revised_id_negatives"]
        == 1
    )
    metadata_only = deepcopy(later)
    metadata_only["artifacts"][0]["note"] = "Administrative metadata only."
    metadata_economics = projection(metadata_only)
    metadata_result = {**metadata_only, "outcome": {"metrics": {"economics": metadata_economics}}}
    metadata_output = rq_benchmarks.replay_output(metadata_result)
    metadata_review = {
        **revision_review,
        "later_content_sha256": rq_benchmarks.freeze(metadata_only["artifacts"][0]),
    }
    metadata_observation = rq_benchmarks.replay_observation(
        {"fixture": "checkpoint"},
        metadata_result,
        [metadata_review, assessment],
        seed=0,
        controls={},
        variant_settings={"supervisor_mode": "light"},
        reviewed_output_sha256=rq_benchmarks.freeze(metadata_output),
    )
    metadata = research_advancement.compare(
        x,
        metadata_economics["advancement_checkpoint"],
        independent_observation=metadata_observation,
    )
    assert metadata["earlier_finding_records_revised"] == 1
    assert metadata["substantive_revisions_recorded"] == 0
    assert metadata["independent_advancement"]["revised_findings_assessed"] == 0
    assert metadata["independent_advancement"]["material_supported_contributions"] == 1
    assert metadata["revised_negative_results_reported"] == 0
    assert research_advancement.compare(x, json.loads(json.dumps(y))) == result
    invalid = deepcopy(y)
    invalid["objective_sha256"] = "foreign"
    try:
        research_advancement.compare(x, invalid)
    except ValueError:
        pass
    else:
        raise AssertionError("Foreign objective was accepted")


def _test_advancement_attention_and_slots() -> None:
    """Use the actual ledger and finite slot rules; an omitted pointer is not closure."""
    from sigma import research_adaptive_schedule, research_advancement, research_sessions

    earlier: dict[str, Any] = {
        "id": "session",
        "project_id": "project",
        "strategy_id": "strategy",
        "problem": "Check a finite claim.",
        "desired_outcomes": "Establish a bound.",
        "updated_at": _at(10).isoformat(),
        "status": "paused",
        "scheduler_version": 2,
        "adaptive_schedule_version": research_adaptive_schedule.VERSION,
        "cycle_limit": 2,
        "strategy_ids": ["strategy"],
        "strategy_runs": [{"strategy_id": "strategy", "cycle": 1, "status": "paused"}],
        "artifacts": [
            {
                "id": "artifact",
                "project_id": "project",
                "session_id": "session",
                "strategy_id": "strategy",
                "strategy_cycle": 1,
                "sequence": 1,
                "created_at": _at(1).isoformat(),
                "open_obligations": ["Check the premise.", "Establish the bound."],
            }
        ],
        "steps": [
            {
                "id": role,
                "strategy_id": "strategy",
                "cycle": 1,
                "role": role,
                "status": "completed",
                "attempt_status": "settled",
                "token_usage_status": "reported",
                "token_usage": {"input_tokens": 5, "output_tokens": 3},
                "model": "synthetic-model",
            }
            for role in ("investigator", "skeptic")
        ],
        "calls_used": 2,
    }
    ledger = research_sessions.obligation_ledger_view(
        earlier["artifacts"], accepted_steps=earlier["steps"]
    )
    ids = {row["text"]: row["obligation_id"] for row in ledger["obligations"]}
    prerequisite = ids["Check the premise."]
    dependent = ids["Establish the bound."]
    earlier["artifacts"][0]["obligation_dispositions"] = [
        {
            "obligation_id": dependent,
            "status": "blocked",
            "depends_on": [prerequisite],
            "dependency_rationale": "The bound requires checking the premise.",
        }
    ]
    context = {
        "obligation_ledger_omitted_ids": [prerequisite, "unmapped"],
        "obligation_ledger_omitted_count": 3,
    }
    body = {"input": json.dumps(context)}
    serialized = research_metrics._json(body).encode()
    expanded = {
        **earlier["steps"][1],
        "_observed_audit_integrity": True,
        "provider_input_audit": {
            "version": 1,
            "encoding": "zlib+base64-json",
            "kind": "exact_provider_request_body",
            "status": "provider_response_received",
            "request_body_bytes": len(serialized),
            "request_body_sha256": hashlib.sha256(serialized).hexdigest(),
            "request_body": body,
        },
    }
    audit = research_advancement._attention_audit(earlier, [expanded], identity_state=None)
    assert audit["current_open_prerequisites"] == 1, audit
    assert audit["eligible_saved_role_attempts"] == 2
    assert audit["wire_dispositions"] == {"absent": 1, "bounded": 1}
    assert audit["role_attempts_without_omission_inventory"] == 1
    assert audit["possible_current_prerequisite_omission_sha256"] == [
        hashlib.sha256(prerequisite.encode()).hexdigest()
    ]
    assert audit["omitted_pointers_not_retained"] == 1
    assert audit["unmapped_distinct_omitted_pointers"] == 1
    corrupted = deepcopy(expanded)
    corrupted["provider_input_audit"]["request_body_sha256"] = "f" * 64
    invalid = research_advancement._attention_audit(earlier, [corrupted], identity_state=None)
    assert invalid["exact_wires_with_omission_inventory"] == 0
    assert invalid["wire_dispositions"] == {"absent": 1, "unverified_or_corrupt": 1}
    assert not invalid["possible_current_prerequisite_omission_sha256"]

    later = deepcopy(earlier)
    later["updated_at"] = _at(20).isoformat()
    later["status"] = "ended"
    decision = {
        "version": research_adaptive_schedule.VERSION,
        "cycle": 1,
        "state": "parked",
        "basis_step_ids": ["investigator", "skeptic"],
        "redistribution": False,
    }
    later["strategy_runs"][0].update(
        status="ended", adaptive_schedule=decision, artifacts=["artifact"]
    )
    later["artifacts"][0]["adaptive_schedule"] = decision

    def project(saved: dict[str, Any]) -> dict[str, Any]:
        return research_metrics.from_saved_record(
            saved,
            expand_audit=lambda _audit: None,
            estimate_cost=lambda _model, _usage: 0.001,
        )["advancement_checkpoint"]

    first, last = project(earlier), project(later)
    delta = research_advancement.compare(first, last)
    assert delta["new_findings"] == 0
    assert delta["earlier_slots"]["skipped"] == 0
    assert delta["later_slots"]["skipped"] == 2
    assert delta["added_attempt_usage"]["input_tokens"]["total"] == 0

    revised = deepcopy(later)
    revised["steps"][0]["token_usage"]["input_tokens"] = 8
    delta = research_advancement.compare(first, project(revised))
    assert delta["previous_attempts_changed_or_missing"] == 1
    assert delta["added_attempt_usage"]["input_tokens"]["total"] is None
    new_attempt = deepcopy(later)
    new_attempt["steps"].append(
        {
            **earlier["steps"][0],
            "id": "failed-attempt",
            "status": "failed",
            "cycle": 2,
            "token_usage": {"input_tokens": 11, "output_tokens": 2},
        }
    )
    new_attempt["calls_used"] = 3
    delta = research_advancement.compare(first, project(new_attempt))
    assert delta["new_findings"] == 0
    assert delta["added_attempt_usage"]["input_tokens"]["total"] == 11
    assert delta["added_attempt_usage"]["output_tokens"]["total"] == 2
    assert delta["added_attempt_usage"]["api_rate_equivalent_usd"]["total"] == 0.001


def _test_advancement_conflicting_coverage() -> None:
    from sigma import research_advancement, research_continuity

    record = {"id": "session", "desired_outcomes": "Establish a bound."}
    favorable = {
        "id": "a",
        "strategy_id": "strategy",
        "skeptic_output": {
            "scientific_evidence_review": {
                "objective_requirements": ["Establish a bound."],
                "sufficiency": "sufficient_for_scoped_claim",
                "rationale": "Scoped report with recorded support.",
            }
        },
    }
    adverse = deepcopy(favorable)
    adverse["id"] = "b"
    adverse["skeptic_output"]["scientific_evidence_review"]["sufficiency"] = "insufficient"
    entries = [
        (record, artifact, {"artifact_id": artifact["id"], "session_id": "session"})
        for artifact in (favorable, adverse)
    ]
    # Isolate the native wire-audit result; its production receipt path is
    # separately exercised by the integrated source-citation fixture.
    coverage = [
        {
            "reports_omitted": 0,
            "reports": [
                {
                    "source": {"artifact_id": "a"},
                    "basis_state": "basis_supplied_not_independently_inspected",
                    "basis_current_applicability": "unassessed",
                }
            ],
        }
    ]
    with patch.object(research_continuity, "desired_outcome_coverage", return_value=coverage):
        first = research_advancement._objective_coverage(record, entries[:1], [])
        last = research_advancement._objective_coverage(record, entries, [])
    assert first["requirements"][0]["sufficient_basis_reported"] is True
    assert last["requirements"][0]["historical_sufficiency_reported"] is True
    assert last["requirements"][0]["sufficient_basis_reported"] is False
    assert last["requirements"][0]["latest_assessment_states"] == ["insufficient_or_unassessed"]


if __name__ == "__main__":
    if "--integrated" in sys.argv:
        run_integrated_measurement_checks()
        _run_production_measurement(passage=True)
    run()
    _run_production_measurement(passage=False)
    print("PASS session observability")
