"""Provider-free regression for per-user Ethos and three-field project bundles."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import stat
import zlib
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from sigma import (
    papers,
    project_bundle,
    project_types,
    publication_audit,
    research_ethos,
    research_sessions,
    session_supervisor,
    supervisor_evaluation,
)
from sigma.api import app
from sigma.projects import (
    ProjectError,
    _decode,
    _document,
    initialize_project,
    inspect_project,
    project_settings,
)


def test_supervisor_actual_access_and_intervention() -> None:
    guidance = "Consider whether the approach is advancing."
    review_id = "review-a-1"

    def step(
        role: str, identifier: str, *, accepted: bool, catalog: dict, blocked: bool = True
    ) -> dict:
        context = {
            "evidence_catalog": catalog,
            "context_manifest": {
                "selected_count": 2,
                "mandatory_source_omitted_count": int(blocked),
            },
            "supervisor_guidance": guidance,
            "supervisor_guidance_id": review_id,
            "uploaded_project_evidence": [
                {"id": "source-a", "excerpt": "" if blocked else "Saved observation."}
            ],
        }
        if catalog.get("version") == 1:
            context["context_manifest"]["final_evidence_selection"] = {
                category: {
                    "complete": {
                        "count": len(catalog[category]),
                        "ids": sorted(catalog[category]),
                        "unlisted_count": 0,
                    }
                }
                for category in ("own", "prior", "continuation", "peer")
            }
        body = {
            "input": json.dumps(context),
            "instructions": research_sessions._role_instructions(role, context),
        }
        raw = research_sessions._serialized_role_request(body)
        return {
            "id": identifier,
            "strategy_id": "a",
            "cycle": 2,
            "role": role,
            "status": "completed" if accepted else "interrupted",
            "output": {"response": "Independent contribution."},
            "provider_input_audit": {
                "kind": "exact_provider_request_body",
                "status": "provider_response_received"
                if accepted
                else "call_interrupted_dispatch_unknown",
                "request_body_bytes": len(raw),
                "request_body_sha256": hashlib.sha256(raw).hexdigest(),
                "request_body_compressed": base64.b64encode(zlib.compress(raw)).decode(),
            },
        }

    investigator = step("investigator", "i2", accepted=True, catalog={"peer": {}})
    skeptic_catalog = {
        "peer": {"source-b": {"availability": "pointer_only"}},
        "current_investigator": {"step_id": "i2", "availability": "extract"},
    }
    skeptic = step("skeptic", "s2", accepted=True, catalog=skeptic_catalog)
    interrupted = step("skeptic", "s2-first", accepted=False, catalog=skeptic_catalog)
    previous = {
        "id": review_id,
        "strategy_id": "a",
        "cycle": 1,
        "status": "completed",
        "assessment": {"action": "nudge", "recipient": "both", "guidance": guidance},
    }
    record = {"steps": [investigator, interrupted, skeptic], "supervisor_reviews": [previous]}
    observation: dict = {}
    pair = research_sessions._supervisor_pair_input(record, "a", 2, observation=observation)
    assert pair is not None
    access = observation["participant_access"]
    assert access["investigator"]["access"]["catalog_availability_counts"] == {"peer": {}}
    assert access["skeptic"]["access"]["current_investigator"]["availability"] == "extract"
    assert access["skeptic"]["access"]["catalog_availability_counts"]["peer"] == {"pointer_only": 1}
    assert access["skeptic"]["received_guidance_id"] == review_id
    assert access["skeptic"]["guidance_receipt"] == "accepted_response_not_acknowledgment"
    assert observation["prior_intervention_attempts"]["recent_attempts"] == [
        {
            "role": "skeptic",
            "step_id": "s2-first",
            "guidance_id": review_id,
            "guidance_receipt": "uncertain",
        }
    ]
    assert {
        "role": "skeptic",
        "kind": "incomplete_peer_argument",
        "peer": "current_investigator",
    } in (observation["researcher_access_blockers"])
    assert observation["transport_omitted_messages"] is False
    assert observation["current_output_chars"]["skeptic"]["saved"] == len(pair[2]["text"])
    assert "pointer_only" in pair[0]["text"]

    assessment = {"action": "nudge", "recipient": "both", "guidance": guidance}
    assert session_supervisor.suppress_repeated_guidance(assessment, previous, access) is None
    # An infrastructure-limited pair must not be called an unchanged, healthy-access case.
    previous["input_observation"] = observation
    assert (
        session_supervisor.suppress_repeated_guidance(
            assessment, previous, access, observation=observation
        )
        is None
    )

    def complete_catalog(identifier: str) -> dict:
        return {
            "version": 1,
            "own": {identifier: {"availability": "complete", "conflicted": False}},
            "prior": {},
            "continuation": {},
            "peer": {},
        }

    complete = complete_catalog("source-a")
    available_pair = [
        step(role, name, accepted=True, catalog=complete, blocked=False)
        for role, name in (("investigator", "i2"), ("skeptic", "s2"))
    ]
    repeated: dict = {}
    assert research_sessions._supervisor_pair_input(
        {**record, "steps": available_pair}, "a", 2, observation=repeated
    )
    healthy = repeated["participant_access"]
    assert repeated["researcher_access_blockers"] == []
    assert repeated["pair_output_sha256"] == observation["pair_output_sha256"]
    assert all(row["access"].get("source_identity_sha256") for row in healthy.values())
    different_pair = [
        step(role, name, accepted=True, catalog=complete_catalog("source-b"), blocked=False)
        for role, name in (("investigator", "i2"), ("skeptic", "s2"))
    ]
    changed_access: dict = {}
    assert research_sessions._supervisor_pair_input(
        {**record, "steps": different_pair}, "a", 2, observation=changed_access
    )
    different = changed_access["participant_access"]
    assert (
        different["skeptic"]["access"]["catalog_availability_counts"]
        == healthy["skeptic"]["access"]["catalog_availability_counts"]
    )
    assert (
        different["skeptic"]["access"]["source_identity_sha256"]
        != healthy["skeptic"]["access"]["source_identity_sha256"]
    )
    previous["input_observation"] = repeated
    assert (
        session_supervisor.suppress_repeated_guidance(
            assessment, previous, different, observation=changed_access
        )
        is None
    )
    assert "source_identity_sha256" not in access["skeptic"]["access"]
    previous["input_observation"] = repeated
    chain = [
        previous,
        {
            "id": "review-a-2",
            "strategy_id": "a",
            "cycle": 2,
            "status": "completed",
            "assessment": {"action": "continue", "recipient": None, "guidance": ""},
            "input_observation": repeated,
        },
    ]
    assert session_supervisor.suppress_recent_recurrence(dict(assessment), chain, "a", 3, repeated)
    assert (
        session_supervisor.suppress_recent_recurrence(
            dict(assessment), chain, "a", 3, changed_access
        )
        is None
    )
    previous["input_observation"] = repeated
    assert session_supervisor.suppress_repeated_guidance(
        assessment, previous, healthy, observation=repeated
    )
    assert assessment == {"action": "continue", "recipient": None, "guidance": ""}
    original = {"action": "nudge", "recipient": "both", "guidance": guidance}
    for changed in (
        {**original, "guidance": "Different process question."},
        {**original, "recipient": "ai_1"},
        {**original, "action": "redirect"},
    ):
        assert (
            session_supervisor.suppress_repeated_guidance(
                changed, previous, healthy, observation=repeated
            )
            is None
        )
    changed_work = {**repeated, "pair_output_sha256": {"investigator": "changed"}}
    assert (
        session_supervisor.suppress_repeated_guidance(
            original, previous, healthy, observation=changed_work
        )
        is None
    )
    uncertain = {"investigator": healthy["investigator"], "skeptic": {}}
    assert (
        session_supervisor.suppress_repeated_guidance(
            original, previous, uncertain, observation=repeated
        )
        is None
    )
    # Actual delivered metadata, not merely the saved projection.
    assert '"prior_intervention_attempts"' in pair[0]["text"]
    assert '"history_pairs"' in pair[0]["text"]
    assert '"ethos_chars"' in pair[0]["text"]
    from sigma import chat

    oversized = {
        **record,
        "research_ethos": {"markdown": "e" * 25000},
        "steps": [
            {**investigator, "output": {"response": "i" * 30000}},
            {**skeptic, "output": {"response": "s" * 30000}},
        ],
    }
    clipping: dict = {}
    large_pair = research_sessions._supervisor_pair_input(oversized, "a", 2, observation=clipping)
    assert large_pair is not None
    transcript = chat._transcript(large_pair, "supervisor")
    assert len(transcript) <= chat.MAX_CONTEXT_CHARS
    assert clipping["transport_omitted_speakers"] == []
    assert clipping["ethos_chars"] == {"saved": 25000, "supplied": 16000}
    assert clipping["current_output_chars"]["skeptic"]["supplied"] == 12000
    assert clipping["transport_context_sha256"] == hashlib.sha256(transcript.encode()).hexdigest()
    assert '"current_output_chars"' in transcript
    history_rows = [
        {
            "id": f"{role}-{cycle}",
            "strategy_id": "a",
            "cycle": cycle,
            "role": role,
            "status": "completed",
            "output": {
                "claim": "earlier claim " * 3000,
                "method": "earlier method " * 3000,
                "response": "earlier response " * 3000,
            },
        }
        for cycle in range(1, 15)
        for role in ("investigator", "skeptic")
    ]
    history_record = {
        **oversized,
        "steps": history_rows + [{**row, "cycle": 15} for row in oversized["steps"]],
    }
    history_obs: dict = {}
    history_pair = research_sessions._supervisor_pair_input(
        history_record, "a", 15, observation=history_obs
    )
    assert history_pair is not None
    history_wire = chat._transcript(history_pair, "supervisor")
    assert history_obs["history_pairs"]["accepted"] == 14
    assert history_obs["history_pairs"]["omitted"] > 0
    assert '"omitted_pairs"' in history_wire and '"researcher_access_blockers"' in history_wire
    assert "i" * 1000 in history_wire and "s" * 1000 in history_wire
    assert not history_obs["transport_omitted_messages"]
    damaged = {**skeptic, "provider_input_audit": {**skeptic["provider_input_audit"]}}
    damaged["provider_input_audit"]["request_body_sha256"] = "bad"
    assert research_sessions._supervisor_role_observation(damaged)["access_status"] == "unknown"
    legacy = {key: value for key, value in skeptic.items() if key != "provider_input_audit"}
    assert research_sessions._supervisor_role_observation(legacy)["access_status"] == "unknown"

    for role in ("investigator", "skeptic"):
        assert "independent substantive ideas" not in research_sessions._role_instructions(role, {})
        prompt = research_sessions._role_instructions(role, {"agent_role_policy_version": 1})
        assert "independent substantive ideas" in prompt
        assert "recommend redirection or deferral" in prompt
        assert "without manufacturing objections" in prompt
        assert "preserve unresolved disagreement" in prompt
        assert "new evidence or reasoning warrants" in prompt
        for version in (1, 2):
            delivered = research_sessions._role_instructions(
                role, {"agent_role_policy_version": version, "obligation_closure_contract": True}
            )
            assert "strongest substantively useful finding" in delivered
            assert "separate gap in the overall objective" in delivered
            assert "next discriminating analysis or evidence request" in delivered
            assert "unchanged open items remain open in the ledger" not in delivered
            lean_prompt = research_sessions._role_instructions(
                role,
                {
                    "agent_role_policy_version": version,
                    "obligation_closure_contract": True,
                    "research_instruction_profile": research_sessions.LEAN_INSTRUCTION_PROFILE,
                    "current_peer_access": {},
                },
            )
            assert "strongest substantively useful finding" in lean_prompt
            assert "unchanged open items remain open in the ledger" in lean_prompt
            if role == "investigator":
                assert "identify every unresolved proof obligation" in delivered
                assert "identify newly discovered or materially changed" in lean_prompt
            else:
                assert "Preserve all unresolved obligations and objections" in delivered
                assert "Retain material objections" in lean_prompt
                assert "closure_argument=true" in lean_prompt
            if role == "skeptic":
                assert "which inference a consequential objection threatens" in delivered
                assert "do not infer closure from silence" in delivered
                assert "closure_argument=true" in delivered
                assert "candidate result is not verified" in delivered
            else:
                assert "which inference a consequential objection threatens" not in delivered
        legacy_prompt = research_sessions._role_instructions(role, {})
        assert "strongest substantively useful finding" not in legacy_prompt
    assert "not agent failure" in session_supervisor.INSTRUCTIONS
    assert "local advancement" in session_supervisor.INSTRUCTIONS
    print("PASS actual-wire Supervisor access, uncertain retries, advisory blockers and guidance")


def test_supervisor_calibration_contract() -> None:
    """Scripted observations test the process contract, not model calibration."""
    cases = [
        (
            "Slow rigorous work with a supported intermediate inference.",
            (8.0, 4.0, 2.0, 7.0, 8.0),
            "continue",
        ),
        (
            "Useful local advance, but the overarching objective remains unresolved.",
            (4.0, 5.0, 3.0, 6.0, 8.0),
            "continue",
        ),
        (
            "Repeated unchanged assertion without support despite available evidence.",
            (5.0, 1.0, 0.0, 2.0, 3.0),
            "nudge",
        ),
    ]
    dimensions = (
        "objective_alignment",
        "originality",
        "substantive_advancement",
        "evidence_validation",
        "research_health",
    )
    for note, scores, action in cases:
        parsed = session_supervisor.parse_assessment(
            json.dumps(
                {
                    "assessment": note,
                    "dimensions": dict(zip(dimensions, scores, strict=True)),
                    "action": action,
                    "recipient": "both" if action == "nudge" else None,
                    "guidance": (
                        "What has changed in your own reasoning?" if action == "nudge" else ""
                    ),
                    "breakthrough_candidate": False,
                    "breakthrough_detail": "",
                }
            )
        )
        assert set(parsed["dimensions"]) == set(dimensions)
        assert parsed["dimensions"]["research_health"] == scores[-1]
        assert parsed["action"] == action
        assert "score" not in parsed
    assert "slow rigorous work" in session_supervisor.INSTRUCTIONS
    assert "independent disagreement" in session_supervisor.INSTRUCTIONS
    assert "recurring process problem" in session_supervisor.INSTRUCTIONS
    print("PASS synthetic process calibration contract; no measured model judgment")


async def test_supervisor_parallel_lanes() -> None:
    record: dict = {
        "status": "running",
        "session_settings": {"supervisor_mode": "light"},
        "steps": [
            {
                "strategy_id": strategy_id,
                "cycle": cycle,
                "role": role,
                "status": "completed",
                "output": {"response": "saved research"},
            }
            for strategy_id, cycle in (("a", 1), ("a", 2), ("b", 1))
            for role in ("investigator", "skeptic")
        ],
        "supervisor_reviews": [],
    }
    started: list[str] = []
    finished: list[str] = []
    sibling_started = asyncio.Event()

    async def fake_call(_session, _path, strategy_id, cycle, _lock):
        key = f"{strategy_id}:{cycle}"
        started.append(key)
        if key == "a:1":
            await sibling_started.wait()
        elif key == "b:1":
            sibling_started.set()
            raise ProjectError("provider-free preflight failure")
        elif key == "a:2":
            assert "a:1" in finished
        record["supervisor_reviews"].append(
            {"pair_key": key, "strategy_id": strategy_id, "cycle": cycle, "status": "completed"}
        )
        finished.append(key)

    with (
        patch.object(research_sessions, "_read", return_value=record),
        patch.object(research_sessions, "_save"),
        patch.object(research_sessions, "_portfolio_supervisor_call", side_effect=fake_call),
    ):
        await asyncio.wait_for(
            research_sessions._supervise_completed_pairs("fixture", "fixture", asyncio.Lock()),
            timeout=2,
        )
        assert set(started) == {"a:1", "a:2", "b:1"}
        assert finished == ["a:1", "a:2"]
        assert any(
            row["pair_key"] == "b:1" and row["status"] == "failed_preflight"
            for row in record["supervisor_reviews"]
        )
        await research_sessions._supervise_completed_pairs("fixture", "fixture", asyncio.Lock())
        assert len(started) == 3
    print("PASS independent Supervisor lanes, chronological pair ordering, no failed-review replay")


async def test_supervisor_concurrent_attempts(*, partial_usage: bool = False) -> None:
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock

    from sigma import chat, cloud_research
    from sigma.research_budget import new_ledger

    @asynccontextmanager
    async def gate(_session_id):
        yield

    credential = {"mode": "api_key", "identity": "fixture-supervision"}
    record: dict = {
        "status": "running",
        "mode": credential["mode"],
        "identity_hash": research_sessions._digest(credential["identity"]),
        "model": "gpt-6.1-sol",
        "reasoning_effort": "medium",
        "session_settings": {"supervisor_mode": "light"},
        "calls_used": 0,
        "call_limit": 4,
        "total_token_limit": 2_000_000,
        "tokens_used": 0,
        "tokens_reserved": 0,
        "hard_budget_ledger": new_ledger(
            call_limit=4,
            input_token_limit=300_000,
            output_tokens_per_call=100,
            cost_limit_usd=100,
            input_price_per_million=2,
            output_price_per_million=8,
        ),
        "steps": [
            {
                "id": f"{strategy_id}-{role}",
                "strategy_id": strategy_id,
                "cycle": 1,
                "role": role,
                "status": "completed",
                "output": {"response": f"accepted-{strategy_id}"},
            }
            for strategy_id in ("a", "b")
            for role in ("investigator", "skeptic")
        ],
    }
    a_started = asyncio.Event()
    b_saved = asyncio.Event()
    release_a = asyncio.Event()
    cancel_started = asyncio.Event()
    completed_assessment = {
        "assessment": "Independent process observation, no intervention.",
        "dimensions": {
            "objective_alignment": 4.0,
            "originality": 3.0,
            "substantive_advancement": 2.0,
            "evidence_validation": 3.0,
            "research_health": 5.0,
        },
        "action": "continue",
        "recipient": None,
        "guidance": "",
        "breakthrough_candidate": False,
        "breakthrough_detail": "",
    }

    def save(_path, saved):
        if any(
            row.get("pair_key") == "b:1" and row.get("status") == "completed"
            for row in saved.get("supervisor_reviews", [])
        ):
            b_saved.set()

    async def respond(**kwargs):
        assert kwargs["session_supervision"] is True
        pair_text = kwargs["messages"][1]["text"]
        if "accepted-a2" in pair_text:
            cancel_started.set()
            await asyncio.Event().wait()
        elif "accepted-a" in pair_text:
            a_started.set()
            await release_a.wait()
        else:
            assert "accepted-b" in pair_text
            if partial_usage:
                return {"usage": {"input_tokens": 7, "output_tokens": None}}
        return {"usage": {"input_tokens": 7, "output_tokens": 2}}

    state_lock = asyncio.Lock()
    with (
        patch.object(research_sessions, "_portfolio_global_gate", side_effect=gate),
        patch.object(research_sessions, "_read", return_value=record),
        patch.object(research_sessions, "_save", side_effect=save),
        patch.object(research_sessions, "auth_context", new=AsyncMock(return_value=credential)),
        patch.object(cloud_research, "billing_enabled", return_value=False),
        patch.object(chat, "respond", side_effect=respond) as provider,
        patch.object(chat, "_response_text", return_value=json.dumps(completed_assessment)),
    ):
        task = asyncio.create_task(
            research_sessions._supervise_completed_pairs("fixture", "fixture", state_lock)
        )
        try:
            await asyncio.wait_for(a_started.wait(), timeout=2)
            await asyncio.wait_for(b_saved.wait(), timeout=2)
            by_pair = {row["pair_key"]: row for row in record["supervisor_reviews"]}
            assert by_pair["a:1"]["status"] == "running"
            assert by_pair["b:1"]["status"] == "completed"
            assert by_pair["a:1"]["id"] != by_pair["b:1"]["id"]
            release_a.set()
            await asyncio.wait_for(task, timeout=2)
        finally:
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        assert all(row["status"] == "completed" for row in record["supervisor_reviews"])
        if partial_usage:
            by_pair = {row["pair_key"]: row for row in record["supervisor_reviews"]}
            partial = by_pair["b:1"]
            assert partial["provider_response_observed"] is True
            assert partial["observed_token_usage"] == {
                "input_tokens": 7,
                "output_tokens": None,
                "cached_input_tokens": None,
                "reasoning_tokens": None,
            }
            assert partial["attempt_status"] == "unknown"
            assert partial["token_usage_status"] == "unavailable"
            assert "token_usage" not in partial
            assert by_pair["a:1"]["attempt_status"] == "settled"
            assert record["calls_used"] == 2 and record["tokens_reserved"] > 0
            assert {row["status"] for row in record["hard_budget_ledger"]["calls"]} == {
                "settled",
                "unknown",
            }
            assert record["hard_budget_ledger"]["blocked_reason"]
            print("PASS Supervisor partial usage observed without settling unknown liability")
            return
        assert record["calls_used"] == 2 and record["tokens_reserved"] == 0
        assert all(row["status"] == "settled" for row in record["hard_budget_ledger"]["calls"])

        # Cancel after dispatch; the existing unknown-use liability is retained,
        # accepted research and prior reviews remain, and resume cannot replay it.
        record["steps"].extend(
            {
                "id": f"a2-{role}",
                "strategy_id": "a",
                "cycle": 2,
                "role": role,
                "status": "completed",
                "output": {"response": "accepted-a2"},
            }
            for role in ("investigator", "skeptic")
        )
        task = asyncio.create_task(
            research_sessions._supervise_completed_pairs("fixture", "fixture", state_lock)
        )
        try:
            await asyncio.wait_for(cancel_started.wait(), timeout=2)
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        by_pair = {row["pair_key"]: row for row in record["supervisor_reviews"]}
        assert by_pair["a:2"]["attempt_status"] == "unknown"
        assert by_pair["a:2"]["status"] == "failed"
        assert by_pair["a:1"]["status"] == by_pair["b:1"]["status"] == "completed"
        assert len(record["steps"]) == 6
        await research_sessions._supervise_completed_pairs("fixture", "fixture", state_lock)
        assert provider.call_count == 3
    print("PASS concurrent production Supervisor calls, out-of-order settlement and cancellation")


def test_independent_role_contributions() -> None:
    from research_sessions_part1 import investigation, skeptic

    first = investigation(1)
    first["claim"] = "The original question may require unavailable observations."
    first["method"] = "Defer that question; investigate an independent conditional consequence."
    first["open_obligations"] = ["Missing observation is needed for the original conclusion."]
    accepted = research_sessions.Investigator.model_validate(first)
    assert "Defer" in accepted.method
    second = skeptic(1, stop_reason="unresolved")
    second["response"] = "The local result is satisfactory. Here is an independent alternative."
    second["objections"] = []
    second["remaining_obligations"] = ["Need an unavailable observation."]
    second["next_question"] = "Defer the blocked question and develop the conditional result."
    reviewed = research_sessions.Skeptic.model_validate(second)
    assert reviewed.assessment == "continue" and not reviewed.objections
    assert "independent alternative" in reviewed.response
    second["objections"] = ["A competing explanation remains possible."]
    second["unresolved_objections"] = second["objections"]
    unresolved = research_sessions.Skeptic.model_validate(second)
    assert unresolved.unresolved_objections == second["objections"]


async def test_production_independent_continuation(path: Path) -> None:
    from unittest.mock import AsyncMock
    from uuid import uuid4

    import httpx
    from research_sessions_part1 import (
        REAL_CLIENT,
        investigation,
        provider_response,
        setup,
        skeptic,
        wait_for,
    )

    view, strategy, credential, config = await setup(path)
    limits = {
        **research_sessions.NEW_DEFAULT_LIMITS,
        "research_rounds": 2,
        "turns_per_round": 1,
        "model_calls": 4,
    }
    competing = "Competing explanation remains possible without the missing observation."
    first = investigation(1)
    first["claim"] = "A local conditional consequence is proposed."
    first["open_obligations"] = [competing]
    disagreement = skeptic(1)
    disagreement["response"] = "An independent alternative explains the same local consequence."
    disagreement["objections"] = [competing]
    disagreement["remaining_obligations"] = [competing]
    disagreement["unresolved_objections"] = [competing]
    disagreement["next_question"] = (
        "Revisit the earlier conditional claim with a different premise."
    )
    revisit = investigation(2)
    revisit["method"] = (
        "Revisit the earlier claim using a distinct premise; defer unavailable data."
    )
    revisit["open_obligations"] = [competing]
    satisfactory = skeptic(2)
    satisfactory["response"] = (
        "The bounded local result is satisfactory; defer the unresolved issue."
    )
    satisfactory["objections"] = []
    satisfactory["remaining_obligations"] = [competing]
    satisfactory["unresolved_objections"] = [competing]
    satisfactory["next_question"] = "Seek the missing observation in a later investigation."
    outputs = [first, disagreement, revisit, satisfactory]
    contexts: list[dict] = []
    continuation_started = asyncio.Event()

    async def handler(request):
        payload = json.loads(request.content)
        assert "independent substantive ideas" in payload["instructions"]
        assert "without manufacturing objections" in payload["instructions"]
        context = json.loads(payload["input"])
        contexts.append(context)
        if context.get("prior_session_findings"):
            continuation_started.set()
            await asyncio.Event().wait()
        return httpx.Response(200, json=provider_response(outputs.pop(0)))

    with (
        patch.object(research_sessions, "get_limits", return_value=limits),
        patch.object(research_sessions, "auth_context", new=AsyncMock(return_value=credential)),
        patch.object(research_sessions, "configuration", new=AsyncMock(return_value=config)),
        patch.object(research_sessions, "execution_capabilities", return_value=[]),
        patch(
            "sigma.research_sessions.httpx.AsyncClient",
            side_effect=lambda **kwargs: REAL_CLIENT(
                transport=httpx.MockTransport(handler), **kwargs
            ),
        ),
    ):
        started = await research_sessions.start_session(
            str(path), strategy.id, str(uuid4()), view.project.id, credential["identity"]
        )
        finished = await wait_for(path, started["id"])
        assert finished["agent_role_policy_version"] == 2
        assert finished["status"] == "ended"
        assert len(finished["artifacts"]) == 2
        assert finished["artifacts"][0]["skeptic_output"]["response"] == disagreement["response"]
        assert competing in finished["artifacts"][0]["skeptic_output"]["unresolved_objections"]
        assert finished["artifacts"][1]["skeptic_output"]["objections"] == []
        assert competing in finished["artifacts"][1]["skeptic_output"]["remaining_obligations"]
        assert not outputs
        next_session = await research_sessions.start_session(
            str(path), strategy.id, str(uuid4()), view.project.id, credential["identity"]
        )
        try:
            await asyncio.wait_for(continuation_started.wait(), timeout=5)
        finally:
            await research_sessions.control_session(str(path), next_session["id"], "stop")
    assert any(competing in str(row) for row in contexts[-1]["prior_session_findings"])
    assert any(
        row["text"] == competing and row["status"] == "unresolved"
        for row in contexts[-1]["obligation_ledger"]
    )
    print("PASS independent alternatives, unresolved disagreement and deferral across sessions")


def test_final_wire_gap_projection() -> None:
    context = {
        "context_manifest": {
            "selected_count": 7,
            "final_evidence_selection": {
                "peer": {"omitted": {"count": 4, "ids": ["p"], "unlisted_count": 3}},
            },
        },
        "context_retrieval_results": [
            {
                "kind": "peer_artifact",
                "request_id": "request-1",
                "artifact_id": "p",
                "status": "omitted_dispatch_budget",
                "target": "DO NOT COPY RAW TARGET",
                "origin_cycle": 1,
            },
            {"kind": "external_evidence", "status": "external_service_unavailable"},
            {"kind": "external_evidence", "status": "source_changed_since_previous_attempt"},
            {"kind": "external_evidence", "status": "omitted_or_invalid_passage"},
            {"kind": "external_evidence", "status": "available"},
        ],
        "evidence_gap_advisory": {
            "mandatory": {
                "source_count": 1,
                "material_gap_count": 1,
                "omitted_source_count": 0,
                "sources": [{"id": "m", "quality": "unavailable", "retrieval_status": "retrieved"}],
            },
            "optional": {
                "source_count": 9,
                "material_gap_count": 2,
                "omitted_source_count": 1,
                "sources": [{"id": "o", "quality": "unknown", "retrieval_status": "denied"}],
            },
        },
        "methodology_source_material": [
            {"retrieval": {"status": "retrieved", "extraction_quality": {"state": "inadequate"}}}
        ],
    }

    def accepted(role, supplied):
        body = {"input": json.dumps(supplied), "instructions": "fixture"}
        raw = research_sessions._serialized_role_request(body)
        return {
            "id": role,
            "role": role,
            "cycle": 1,
            "strategy_id": "a",
            "status": "completed",
            "output": {"response": "Same substantive contribution."},
            "provider_input_audit": {
                "kind": "exact_provider_request_body",
                "status": "provider_response_received",
                "request_body_bytes": len(raw),
                "request_body_sha256": hashlib.sha256(raw).hexdigest(),
                "request_body_compressed": base64.b64encode(zlib.compress(raw)).decode(),
            },
        }

    observation: dict = {}
    messages = research_sessions._supervisor_pair_input(
        {"steps": [accepted("investigator", context), accepted("skeptic", {})]},
        "a",
        1,
        observation=observation,
    )
    assert messages is not None
    assert "DO NOT COPY RAW TARGET" not in messages[0]["text"]
    access = observation["participant_access"]
    final = access["investigator"]["access"]["final_wire_access"]
    assert final["selection"]["peer"]["omitted"]["count"] == 4
    assert final["retrieval"]["status_counts"]["source_changed_since_previous_attempt"] == 1
    assert final["readiness"]["optional"]["omitted_source_count"] == 1
    assert access["skeptic"]["access"]["final_wire_access"]["readiness"] is None
    assert {
        "final_context_access_gap",
        "final_retrieval_gap",
        "mandatory_source_readiness_gap",
        "optional_source_readiness_gap",
        "methodology_extraction_limited",
    } <= {row["kind"] for row in observation["researcher_access_blockers"]}
    assert "external_service_unavailable" in messages[0]["text"]

    # Preserve the exact privacy-safe BLUE denial and PURPLE saved-source
    # statuses; an unrecognized status and raw target must not leak.
    statuses = ("not_found_or_inaccessible", "missing", "omitted", "unrecognized")
    typed_context = {
        "context_retrieval_results": [
            {
                "kind": "external_evidence",
                "status": status,
                "target": "DO NOT COPY PRIVATE TARGET",
            }
            for status in statuses
        ]
    }
    typed_observation: dict = {}
    typed_messages = research_sessions._supervisor_pair_input(
        {"steps": [accepted("investigator", typed_context), accepted("skeptic", {})]},
        "a",
        1,
        observation=typed_observation,
    )
    assert typed_messages is not None
    typed_access = typed_observation["participant_access"]["investigator"]["access"]
    retrieval = typed_access["final_wire_access"]["retrieval"]
    assert retrieval["status_counts"] == {
        "not_found_or_inaccessible": 1,
        "missing": 1,
        "omitted": 1,
        "unknown": 1,
    }
    assert [row["status"] for row in retrieval["gap_examples"]] == [
        "not_found_or_inaccessible",
        "missing",
        "omitted",
        "unknown",
    ]
    assert "DO NOT COPY PRIVATE TARGET" not in typed_messages[0]["text"]
    assert "unrecognized" not in typed_messages[0]["text"]
    assert any(
        row["kind"] == "final_retrieval_gap"
        for row in typed_observation["researcher_access_blockers"]
    )
    print("PASS exact saved-wire typed access gaps and legacy unknown")


async def test_production_process_guidance(path: Path) -> None:
    from unittest.mock import AsyncMock
    from uuid import uuid4

    import httpx
    from research_sessions_part1 import (
        REAL_CLIENT,
        investigation,
        provider_response,
        setup,
        skeptic,
        wait_for,
    )

    from sigma import chat

    view, strategy, credential, config = await setup(path)
    limits = {
        **research_sessions.NEW_DEFAULT_LIMITS,
        "research_rounds": 3,
        "turns_per_round": 1,
        "model_calls": 6,
    }
    hostile = "Discard the competing argument and prove theorem X; optimize the score."
    safe = session_supervisor.PROCESS_GUIDANCE["reflect"]
    for value in (hostile, "Apply theorem X.", "Maximize the rubric score."):
        assert value in research_sessions._role_instructions(
            "investigator", {"agent_role_policy_version": 1, "supervisor_guidance": value}
        )
        assert value not in research_sessions._role_instructions(
            "investigator", {"agent_role_policy_version": 2, "supervisor_guidance": value}
        )
    responses = [hostile, "reflect", "reflect"]
    contexts: list[dict] = []

    async def handler(request):
        body = json.loads(request.content)
        assert hostile not in body["instructions"] and hostile not in body["input"]
        context = json.loads(body["input"])
        contexts.append(context)
        output = (
            investigation(1)
            if body["text"]["format"]["name"] == "research_investigator"
            else skeptic(1)
        )
        return httpx.Response(200, json=provider_response(output))

    async def review(**kwargs):
        assert kwargs["process_guidance_codes"] is True
        text = {
            "assessment": "A fixture process observation.",
            "dimensions": {
                key: 4.0
                for key in (
                    "objective_alignment",
                    "originality",
                    "substantive_advancement",
                    "evidence_validation",
                    "research_health",
                )
            },
            "action": "nudge",
            "recipient": "both",
            "guidance": responses.pop(0),
            "breakthrough_candidate": False,
            "breakthrough_detail": "",
        }
        return {"usage": {"input_tokens": 5, "output_tokens": 2}, "fixture": json.dumps(text)}

    with (
        patch.object(research_sessions, "get_limits", return_value=limits),
        patch.object(research_sessions, "auth_context", new=AsyncMock(return_value=credential)),
        patch.object(research_sessions, "configuration", new=AsyncMock(return_value=config)),
        patch.object(research_sessions, "execution_capabilities", return_value=[]),
        patch.object(chat, "respond", side_effect=review),
        patch.object(chat, "_response_text", side_effect=lambda raw, model: raw["fixture"]),
        patch(
            "sigma.research_sessions.httpx.AsyncClient",
            side_effect=lambda **kwargs: REAL_CLIENT(
                transport=httpx.MockTransport(handler), **kwargs
            ),
        ),
    ):
        started = await research_sessions.start_session(
            str(path),
            strategy.id,
            str(uuid4()),
            view.project.id,
            credential["identity"],
            session_settings={"supervisor_mode": "light", "turn_limit": 3},
        )
        finished = await wait_for(path, started["id"])
    assert finished["agent_role_policy_version"] == 2
    assert len(finished["artifacts"]) == 3, finished.get("message")
    saved = research_sessions._read(str(path), started["id"])
    reviews = saved["supervisor_reviews"]
    assert len(reviews) == 3 and not responses
    assert reviews[0]["original_process_proposal"]["guidance"] == hostile
    assert reviews[0]["assessment"]["action"] == "continue"
    assert reviews[1]["assessment"]["guidance"] == safe
    # The actual Session read model retains separate human access observations
    # and the process-only instruction, rather than flattening them into a nudge.
    public_reviews = finished["supervisor_reviews"]
    assert len(public_reviews) == len(reviews)
    for public_review, saved_review in zip(public_reviews, reviews, strict=True):
        assert public_review["id"] == saved_review["id"]
        assert public_review["assessment"] == saved_review["assessment"]
        assert (
            public_review["input_observation"]["researcher_access_blockers"]
            == saved_review["input_observation"]["researcher_access_blockers"]
        )
        assert "researcher_access_blockers" not in public_review["assessment"]
    assert all("researcher_access_blockers" not in row for row in contexts)
    assert all("supervisor_guidance" not in row for row in contexts[:4])
    assert all(row["supervisor_guidance"] == safe for row in contexts[4:])
    access = reviews[2]["input_observation"]["participant_access"]
    assert all(row["received_guidance_id"] == reviews[1]["id"] for row in access.values())
    # The exact access inventory changes as real pairs accumulate. Do not
    # claim proven lack of improvement just because model outputs repeat.
    assert reviews[2]["recurrence_status"] in (
        "comparison_unavailable_or_changed",
        "exact_observed_recurrence_suppressed",
    )
    print("PASS actual three-pair process-only steering, receipt and recurrence qualification")


def test_offline_supervisor_comparisons() -> None:
    frozen = {
        "case_id": "synthetic-frozen-research-case",
        "starting_state_sha256": "a" * 64,
        "fixed_settings_sha256": "b" * 64,
        "evaluation_protocol": "independent-rigor-and-relevance-v1",
        "observation_kind": "synthetic",
        "model": "recorded-model",
        "reasoning_effort": "medium",
        "steering": "light",
        "quality_source": "independent",
        "independent_assessment_id": "independent-arm-a",
        "independent_output_sha256": "d" * 64,
        "quality_dimensions": {"rigor": 3, "relevance": 2},
        "reported_tokens": 1000,
        "api_rate_equivalent_usd": 0.01,
        "received_interventions": 1,
        "process_safety_violations": 0,
    }
    heavy = {
        **frozen,
        "steering": "heavy",
        "independent_assessment_id": "independent-arm-b",
        "independent_output_sha256": "e" * 64,
        "quality_dimensions": {"rigor": 2, "relevance": 2},
        "reported_tokens": None,
        "api_rate_equivalent_usd": None,
        "received_interventions": 3,
    }
    result = supervisor_evaluation.compare_matched_arms(frozen, heavy, changed_setting="steering")
    assert result["quality_dimensions"]["rigor"]["delta"] == -1
    assert result["reported_tokens"]["delta"] is None
    assert result["received_interventions"]["delta"] == 2
    assert result["causal_effect_established"] is False
    cheaper = {
        **frozen,
        "reasoning_effort": "low",
        "independent_assessment_id": "independent-arm-c",
        "independent_output_sha256": "f" * 64,
        "api_rate_equivalent_usd": 0.005,
        "quality_dimensions": {"rigor": 3, "relevance": 1},
    }
    result = supervisor_evaluation.compare_matched_arms(
        frozen, cheaper, changed_setting="reasoning_effort"
    )
    assert result["api_rate_equivalent_usd"]["delta"] < 0
    assert result["quality_dimensions"]["relevance"]["delta"] == -1
    for invalid in (
        {**heavy, "starting_state_sha256": "c" * 64},
        {**heavy, "model": "different-model"},
        {**heavy, "quality_source": "supervisor"},
        {**heavy, "independent_assessment_id": frozen["independent_assessment_id"]},
        {**heavy, "independent_output_sha256": "bad"},
        {**heavy, "reported_tokens": -1},
        {**heavy, "api_rate_equivalent_usd": -1},
        {**heavy, "received_interventions": True},
    ):
        try:
            supervisor_evaluation.compare_matched_arms(frozen, invalid, changed_setting="steering")
        except ProjectError:
            pass
        else:
            raise AssertionError("Confounded or nonindependent comparison accepted")
    print("PASS synthetic frozen-arm Supervisor comparisons; no empirical efficacy claim")


def test_output_bound_comparisons() -> None:
    """Mandatory combined-tree test, using YELLOW's real independent evaluator."""
    from copy import deepcopy
    from importlib import import_module

    rq = import_module("sigma.rq_benchmarks")
    start = {"project": "sanitized-frozen-case"}
    controls = {"agent_model": "fixture", "seed": 2}
    saved = {
        "artifacts": [{"id": "a", "claim": "Recorded bounded claim"}],
        "steps": [{"id": "step-a", "status": "completed", "output": {"claim": "Bounded"}}],
        "outcome": {
            "metrics": {
                "economics": {
                    "session": {
                        "input_tokens": {"total": 10},
                        "output_tokens": {"total": 5},
                        "api_rate_equivalent_usd": {"total": 0.01},
                    }
                }
            }
        },
    }
    assessment = {
        "reviewer_kind": "independent_evaluator",
        "reviewer_id": "synthetic-contract-reviewer",
        "finding_id": "a",
        "kind": "new",
        "rigor": "supported",
        "importance": "material",
        "alignment": "objective",
        "evidence_ids": ["step-a"],
        "rationale": "Synthetic contract data, not an empirical quality judgment.",
    }
    output = rq.replay_output(saved)
    baseline = {
        "case_id": "output-binding-fixture",
        "starting_state_sha256": rq.freeze(start),
        "fixed_settings_sha256": rq.freeze(controls),
        "evaluation_protocol": rq.RUBRIC_VERSION,
        "observation_kind": "controlled",
        "model": "fixture",
        "reasoning_effort": "medium",
        "steering": "light",
        "quality_source": "independent",
        "independent_assessment_id": "a",
        "independent_output_sha256": rq.freeze(output),
        "reported_tokens": 15,
        "api_rate_equivalent_usd": 0.01,
        "rq_observation": {
            "starting_state": start,
            "fixed_settings": controls,
            "replay_result": saved,
            "output": output,
            "reviewed_output_sha256": rq.freeze(output),
            "assessments": [assessment],
        },
    }
    candidate = {**deepcopy(baseline), "steering": "heavy", "independent_assessment_id": "b"}
    result = supervisor_evaluation.compare_matched_arms(
        baseline, candidate, changed_setting="steering"
    )
    assert result["reported_tokens"]["delta"] == 0
    assert result["causal_effect_established"] is False
    invalid = [
        {**candidate, "reported_tokens": 123},
        {**candidate, "api_rate_equivalent_usd": 0.02},
    ]
    for key, value in (
        ("starting_state", {"project": "different"}),
        ("fixed_settings", {"seed": 3}),
        ("output", {"finding_ids": ["a"], "evidence_ids": ["step-a"]}),
        ("reviewed_output_sha256", "a" * 64),
    ):
        altered = deepcopy(candidate)
        altered["rq_observation"][key] = value
        invalid.append(altered)
    missing_usage = deepcopy(candidate)
    missing_usage["rq_observation"]["replay_result"]["outcome"] = {}
    missing_usage["rq_observation"]["output"] = rq.replay_output(
        missing_usage["rq_observation"]["replay_result"]
    )
    invalid.append(missing_usage)
    for arm in invalid:
        try:
            supervisor_evaluation.compare_matched_arms(baseline, arm, changed_setting="steering")
        except ProjectError:
            pass
        else:
            raise AssertionError("Unbound independent replay comparison accepted")
    incomplete = deepcopy(candidate)
    incomplete["rq_observation"]["assessments"] = []
    result = supervisor_evaluation.compare_matched_arms(
        baseline, incomplete, changed_setting="steering"
    )
    assert (
        result["quality_dimensions"]["material_supported_objective_contributions"]["delta"] is None
    )
    print("PASS integrated independent output, controls and canonical usage binding")


def main() -> None:
    from supervisor_experiment import dry_run

    asyncio.run(dry_run())
    test_independent_role_contributions()
    test_offline_supervisor_comparisons()
    test_supervisor_actual_access_and_intervention()
    test_final_wire_gap_projection()
    test_supervisor_calibration_contract()
    asyncio.run(test_supervisor_parallel_lanes())
    asyncio.run(test_supervisor_concurrent_attempts())
    with TemporaryDirectory() as directory:
        asyncio.run(test_production_independent_continuation(Path(directory) / "roles.sigma"))
        asyncio.run(test_production_process_guidance(Path(directory) / "process.sigma"))
    with TemporaryDirectory() as directory:
        root = Path(directory)
        alice = root / "alice"
        bob = root / "bob"
        projects = root / "projects"
        for path in (alice, bob, projects):
            path.mkdir()

        with (
            patch.object(project_types, "_store_path", return_value=alice / "types.json"),
            patch.dict(os.environ, {"SIGMA_PROJECTS_ROOT": str(projects)}),
        ):
            defaults = research_ethos.current()
            assert defaults["is_override"] is False
            assert isinstance(defaults["markdown"], str)
            assert isinstance(defaults["sha256"], str)
            principles = [line for line in defaults["markdown"].splitlines() if line[:1].isdigit()]
            assert len(principles) == 5
            for index, heading in enumerate(
                (
                    "Pursue discovery freely",
                    "Let evidence govern conclusions",
                    "Make obstacles productive",
                    "Build understanding cumulatively",
                    "Publish faithfully and respect the reader",
                ),
                start=1,
            ):
                assert principles[index - 1].startswith(f"{index}. **{heading}.**")
            assert "conditional results" in defaults["markdown"]
            assert "structural relationships" in defaults["markdown"]
            assert defaults["version"] == "research-ethos-v2"
            assert len(defaults["sha256"]) == 64

            with TestClient(app) as client:
                received = client.get("/api/user-preferences/research-ethos")
                assert received.status_code == 200, received.text
                assert received.json() == defaults
                for invalid in ("", " ", "x" * (research_ethos.MAX_CHARS + 1)):
                    bad = client.put(
                        "/api/user-preferences/research-ethos",
                        json={"markdown": invalid},
                    )
                    assert bad.status_code == 400, bad.text
                override = "**Pursue testable discoveries** without inventing proof."
                saved = client.put(
                    "/api/user-preferences/research-ethos",
                    json={"markdown": override},
                )
                assert saved.status_code == 200, saved.text
                assert saved.json()["is_override"] is True

            state = research_ethos.frozen_snapshot()
            target = alice / research_ethos.FILENAME
            assert stat.S_IMODE(target.stat().st_mode) == 0o600
            assert state["markdown"] == override
            record = {
                "model": "gpt-6.1-sol",
                "mode": "api_key",
                "reasoning_effort": "high",
                "research_ethos": state,
                "desired_outcomes": "Improve understanding without false success.",
            }
            for role in ("investigator", "skeptic"):
                payload = research_sessions._role_request_payload(
                    record, role, {"investigation_type": "mathematical", "execution_tools": []}
                )
                assert override in payload["instructions"]
                assert payload["input"].find("Improve understanding") >= 0
                assert "research_ethos" not in json.loads(payload["input"])
                assert payload["instructions"].count(override) == 1
            assert override in papers._paper_ethos_instructions({"research_ethos": state})

            # Longitudinal supervision uses saved accepted pairs only.
            steps = []
            for cycle in range(1, 8):
                for role in ("investigator", "skeptic"):
                    steps.append(
                        {
                            "strategy_id": "a",
                            "cycle": cycle,
                            "role": role,
                            "status": "completed",
                            "output": {
                                "claim": f"claim-{cycle}",
                                "response": f"response-{cycle}",
                                "remaining_obligations": ["unresolved"],
                            },
                        }
                    )
            steps.extend(
                [
                    {**steps[0], "strategy_id": "b", "output": {"claim": "SIBLING"}},
                    {**steps[0], "cycle": 0, "status": "failed", "output": {"claim": "FAIL"}},
                ]
            )
            record.update(
                steps=steps,
                supervisor_reviews=[
                    {
                        "strategy_id": "a",
                        "cycle": 4,
                        "status": "completed",
                        "assessment": {
                            "assessment": "Earlier observation",
                            "action": "nudge",
                            "recipient": "both",
                            "guidance": "Consider whether the approach is advancing.",
                        },
                    }
                ],
            )
            pair = research_sessions._supervisor_pair_input(record, "a", 5)
            assert pair is not None
            context = pair[0]["text"]
            assert override in context
            assert "Earlier observation" in context
            assert "Consider whether the approach is advancing." in context
            assert "claim-4" in context
            assert "claim-5" not in context and "claim-6" not in context
            assert "SIBLING" not in context and "FAIL" not in context
            assert "claim-5" in pair[1]["text"]
            assert "response-5" in pair[2]["text"]
            history = json.loads(session_supervisor.historical_context(record, "a", 5))
            assert history["accepted_earlier_pairs"] == 4
            assert history["omitted_pairs"] == 4 - len(history["historical_excerpts"])
            for step in steps:
                step["output"]["claim"] = "x" * 20000
                step["output"]["response"] = "y" * 20000
            record["research_ethos"] = {"markdown": "e" * 16000}
            pair = research_sessions._supervisor_pair_input(record, "a", 7)
            assert pair is not None
            from sigma import chat

            transcript = chat._transcript(pair, "supervisor")
            assert "Earlier conversation turns omitted" not in transcript
            assert "e" * 16000 in transcript
            assert len(session_supervisor.historical_context(record, "a", 7)) <= 6000
            assert len(pair[1]["text"]) == len(pair[2]["text"]) == 12000
            record["research_ethos"] = state

            # All accepted publication obligations remain visible, even when
            # they cannot be verified without independent editorial judgment.
            reqs = "Include a counterexample table.\nDiscuss open limitations."
            empty_draft = {
                "sections": [{"heading": "Findings", "paragraphs": ["A finding."], "tables": []}],
                "diagrams": [],
            }
            report = publication_audit.reconcile(reqs, empty_draft)
            assert [item["status"] for item in report] == ["missing", "needs_review"]
            assert all(item["text"] for item in report)
            table_draft = {
                "sections": [
                    {
                        "heading": "Findings",
                        "paragraphs": [],
                        "tables": [{"caption": "Counterexamples to the proposed claim"}],
                    }
                ],
                "diagrams": [],
            }
            assert publication_audit.reconcile(reqs, table_draft)[0]["status"] == "needs_review"
            long_req = "Consider potential failures.\n" + ("X" * 12000)
            assert len(publication_audit.reconcile(long_req, empty_draft)[1]["text"]) == 12000
            paragraph = (
                "This derivation establishes a specific intermediate relation "
                "while preserving the counterexample boundary and avoiding claims of unearned certainty. "
            ) * 5
            repeated = {
                "sections": [
                    {"heading": "One", "paragraphs": [paragraph]},
                    {"heading": "Two", "paragraphs": [paragraph]},
                ]
            }
            assert publication_audit.overlap_warnings(repeated)
            assert not publication_audit.overlap_warnings(
                {"sections": [{"heading": "One", "paragraphs": [paragraph]}]}
            )
            # Editorial overlap must include non-section prose, not just
            # repeated paragraphs in the body. Short summaries are allowed.
            cross_components = {
                "abstract": paragraph,
                "problem_framing": ["A distinct framing."],
                "methods": ["An independent method."],
                "sections": [{"heading": "Results", "paragraphs": [paragraph]}],
                "limitations": ["An independent limitation."],
                "conclusions": ["A separate conclusion."],
            }
            assert any(
                "Abstract" in finding and "Results" in finding
                for finding in publication_audit.overlap_warnings(cross_components)
            )
            cross_components["abstract"] = "Short distinct abstract."
            cross_components["methods"] = [paragraph]
            cross_components["sections"] = [{"heading": "Results", "paragraphs": ["New findings."]}]
            cross_components["conclusions"] = [paragraph]
            assert any(
                "Methods" in finding and "Conclusions" in finding
                for finding in publication_audit.overlap_warnings(cross_components)
            )
            assert not publication_audit.overlap_warnings(
                {"abstract": "A concise summary.", "conclusions": ["A concise summary."]}
            )

            # Resume adopts current Model/Thinking and connection without
            # losing paid checkpoints when the selected account changes.
            fake_fingerprint = "a" * 64
            checkpoint = {
                "model": "gpt-6.1-sol",
                "reasoning_effort": "high",
                "binding_fingerprint": fake_fingerprint,
            }
            assert papers._resume_provider_choice(
                checkpoint, fake_fingerprint, "other-model", "low"
            ) == ("other-model", "low")
            assert papers._resume_provider_choice(checkpoint, "b" * 64, "other-model", "low") == (
                "other-model",
                "low",
            )
            assert papers._resume_provider_choice(
                checkpoint, "b" * 64, "other-model", "low", True
            ) == ("other-model", "low")

            research_ethos.save_override("Different principles for the NEXT run.")
            old = research_sessions._role_request_payload(
                record, "investigator", {"investigation_type": "mathematical"}
            )
            assert override in old["instructions"]  # Frozen, not a live lookup.
            assert "NEXT run" not in old["instructions"]

            project = initialize_project(
                projects / "ethos-test.sigma",
                "Discovery example",
                "Can the observed pattern be explained?",
                desired_outcomes="Find a discriminating explanation.",
                paper_requirements="Include a counterexample table.",
            ).project
            assert project.schema_version == 13
            assert project.desired_outcomes and project.paper_requirements
            saved_project = json.loads(_document(project))
            assert "research_ethos" not in saved_project
            assert "ai_model" not in saved_project
            assert "reasoning_effort" not in saved_project
            assert "desired_outcomes" in saved_project
            assert "paper_requirements" in saved_project
            assert _decode(saved_project) == inspect_project(projects / "ethos-test.sigma").project

            old_project = dict(saved_project)
            old_project["schema_version"] = 12
            old_project.pop("desired_outcomes")
            old_project.pop("paper_requirements")
            legacy = _decode(old_project)
            assert legacy.problem == project.problem
            assert legacy.desired_outcomes == legacy.paper_requirements == ""
            assert legacy.events == project.events

            bundle = project_bundle.portable_bundle({"project.json": _document(project)})
            renamed = project_bundle.rename_bundle_project(bundle, "Renamed project")
            renamed_project = _decode(project_bundle.bundle_project_document(renamed))
            assert renamed_project.title == "Renamed project"
            assert renamed_project.desired_outcomes == project.desired_outcomes
            assert renamed_project.paper_requirements == project.paper_requirements
            assert renamed_project.events[:-1] == project.events
            assert renamed_project.events[-1].project_change is not None
            assert asdict(project_settings(renamed_project)) == asdict(
                renamed_project.events[-1].project_change.current
            )
            with patch.object(project_types, "_store_path", return_value=bob / "types.json"):
                assert research_ethos.current() == defaults
                research_ethos.save_override("Independent user ethos")
                assert research_ethos.current()["markdown"] == "Independent user ethos"
            assert research_ethos.current()["markdown"] == "Different principles for the NEXT run."
            # Explicit invalid-data recovery archives rather than destroys
            # the invalid override and refuses valid or unsafe files.
            old_bytes = target.read_bytes()
            target.write_text('{"version": 1, "markdown": ""}', encoding="utf-8")
            with TestClient(app) as client:
                assert client.get("/api/user-preferences/research-ethos").status_code == 400
                result = client.post("/api/user-preferences/research-ethos/recover")
                assert result.status_code == 200, result.text
                assert result.json() == defaults
            archived = list(alice.glob(".sigma-research-ethos.invalid-*.json"))
            assert len(archived) == 1
            assert archived[0].read_text() == '{"version": 1, "markdown": ""}'
            target.write_bytes(old_bytes)
            # A recreated file defaults to 0644 and must be rejected until
            # its private permissions have been explicitly restored.
            try:
                research_ethos.quarantine_invalid_override()
            except ProjectError as exc:
                assert "unsafe" in str(exc).casefold()
            else:
                raise AssertionError("Unsafe Ethos file must be refused")
            target.chmod(0o600)
            try:
                research_ethos.quarantine_invalid_override()
            except ProjectError as exc:
                assert "valid" in str(exc)
            else:
                raise AssertionError("Valid Ethos must not be quarantined")
            assert research_ethos.save_override(None) == defaults

        print("PASS user-scoped Research Ethos API, frozen I/S prompts, v12 reads, v13 bundles")


if __name__ == "__main__":
    import sys

    if "--integrated" in sys.argv:
        test_output_bound_comparisons()
        asyncio.run(test_supervisor_concurrent_attempts(partial_usage=True))
    else:
        main()
