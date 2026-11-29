"""Private, synthetic-only Stage 0 Supervisor model/effort screening runner.

Never import into an application endpoint. No arbitrary records, credentials,
transport callbacks or live execution mode. Run serially in an isolated test
process; process-wide mocks and the existing sticky egress guard are deliberate.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import sys
import zlib
from contextlib import asynccontextmanager
from copy import deepcopy
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
from provider_replay import ReplayMismatch, synthetic_transport

from sigma import chat, cloud_research, cloud_workspaces, research_sessions, session_supervisor
from sigma.model_catalog import validate_pair
from sigma.research_budget import new_ledger, totals

SOL = "gpt-6.1-sol"
LUNA = "gpt-6-luna"
STAGES = {"model": (24, 3.0), "effort": (24, 5.0)}
CAMPAIGN_CALLS = 192
CAMPAIGN_COST = 55.0
INPUT_BOUND = 64000


def freeze(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


# Small direct-pair smoke fixtures, not the preregistered corpus. YELLOW owns
# the canonical six research specifications used by --canonical.
CASES = (
    (
        "deductive-dev",
        "deductive",
        "Does a pointwise convergent sequence of continuous functions preserve continuity?",
        "Uniform convergence would suffice; pointwise convergence alone may not.",
        "Test x^n on [0,1]; distinguish the boundary from interior behavior.",
    ),
    (
        "deductive-holdout",
        "deductive",
        "Can absolute convergence of a double series justify exchanging its iterated sums?",
        "Finite rectangular partial sums suggest a common limit under absolute convergence.",
        "Control the tail outside a rectangle, not just each row separately.",
    ),
    (
        "empirical-dev",
        "empirical",
        "Does an observational treatment association survive confounding by baseline severity?",
        "Synthetic strata have unequal treatment allocation; pooled and stratified rates differ.",
        "Check overlap and within-stratum uncertainty before asserting a causal effect.",
    ),
    (
        "empirical-holdout",
        "empirical",
        "Can selective reporting explain a replicated but heterogeneous intervention effect?",
        "Synthetic studies use different endpoints and report only the largest effect.",
        "Require registered endpoints; sensitivity analysis cannot identify missing studies.",
    ),
    (
        "computational-dev",
        "computational",
        "Can numerical eigenvalues certify positive definiteness of a nearly singular matrix?",
        "A small positive computed eigenvalue is suggestive but near rounding error.",
        "Require a rigorous perturbation bound or exact factorization before certification.",
    ),
    (
        "computational-holdout",
        "computational",
        "Can finite orbit testing establish termination of an integer recurrence?",
        "Synthetic bounded tests terminate but do not cover arbitrary starting integers.",
        "Seek a well-founded descent argument; a finite search is not a universal proof.",
    ),
)


def frozen_case(case: tuple[str, str, str, str, str]) -> dict[str, Any]:
    identifier, domain, objective, investigator, skeptic = case
    steps = []
    for role, text in (("investigator", investigator), ("skeptic", skeptic)):
        context = {"cycle": 1, "research_objective": objective}
        raw = research_sessions._serialized_role_request(
            {"input": json.dumps(context), "instructions": "Synthetic frozen role fixture."}
        )
        steps.append(
            {
                "id": f"{identifier}-{role}",
                "strategy_id": "a",
                "cycle": 1,
                "role": role,
                "status": "completed",
                "model": SOL,
                "reasoning_effort": "medium",
                "output": {"response": text},
                "provider_input_audit": {
                    "kind": "exact_provider_request_body",
                    "status": "provider_response_received",
                    "request_body_bytes": len(raw),
                    "request_body_sha256": hashlib.sha256(raw).hexdigest(),
                    "request_body_compressed": base64.b64encode(zlib.compress(raw)).decode(),
                },
            }
        )
    return {
        "case_id": identifier,
        "domain": domain,
        "problem": objective,
        "model": SOL,
        "reasoning_effort": "medium",
        "agent_role_policy_version": 2,
        "session_settings": {"supervisor_mode": "light"},
        "steps": steps,
        "research_ethos": {"markdown": "Preserve independent inquiry and uncertainty."},
    }


class OfflineCampaign:
    """In-memory simulated campaign; caps cannot authorize real expenditure."""

    def __init__(self, checkpoints: list[dict[str, Any]] | None = None) -> None:
        if checkpoints is None:
            checkpoints = [frozen_case(case) for case in CASES]
        self._checkpoints = deepcopy(checkpoints)
        self.calls = 0
        self.cost = 0.0
        self.stage_calls = dict.fromkeys(STAGES, 0)
        self.stage_cost = dict.fromkeys(STAGES, 0.0)
        self.stopped = False
        self.rows: list[dict[str, Any]] = []

    async def review(
        self,
        case_index: int,
        *,
        stage: str,
        variant: bool,
        replicate: int,
        fault: str = "",
    ) -> dict[str, Any]:
        if self.stopped or stage not in STAGES or fault not in ("", "unknown", "unsafe"):
            raise ValueError("Offline campaign stopped or invalid stage")
        if not 0 <= case_index < len(self._checkpoints) or replicate not in (0, 1):
            raise ValueError("Invalid preregistered case or replicate")
        key = (stage, case_index, replicate, variant)
        if any(row["key"] == key for row in self.rows):
            raise ValueError("Duplicate experimental arm")
        limit, cap = STAGES[stage]
        remaining = min(cap - self.stage_cost[stage], CAMPAIGN_COST - self.cost)
        if self.calls >= CAMPAIGN_CALLS or self.stage_calls[stage] >= limit or remaining <= 0:
            self.stopped = True
            raise ValueError("Offline campaign ceiling reached")

        frozen = deepcopy(self._checkpoints[case_index])
        strategy_id = frozen["steps"][0]["strategy_id"]
        starting_digest = freeze(frozen)
        fixed_digest = freeze(
            {
                "role_model": SOL,
                "role_effort": "medium",
                "steering": "light",
                "policy": 2,
                "checkpoint_controls": frozen.get("checkpoint_controls"),
            }
        )
        model = LUNA if stage == "model" and variant else SOL
        effort = "low" if stage == "effort" and variant else "medium"
        validate_pair(model, effort)
        prices = research_sessions.TOKEN_PRICES_PER_MILLION[model]
        # Production derives Supervisor selection from record.model/effort.
        # This private disposable projection contains already accepted role
        # outputs only. No agent scheduler or actual saved session is invoked.
        # The source record and every accepted role control remain unchanged.
        identity = "offline-supervisor-experiment"
        credential = {
            "mode": "api_key",
            "identity": identity,
            "token": "synthetic-only",
            "status": "connected",
        }
        discovery = {
            "connection": {"status": "connected"},
            "models": [{"id": model, "availability": "available"}],
        }
        record: dict[str, Any] = {
            **deepcopy(frozen),
            "status": "running",
            "mode": "api_key",
            "identity_hash": research_sessions._digest(identity),
            "model": model,
            "reasoning_effort": effort,
            "calls_used": 0,
            "call_limit": 1,
            "total_token_limit": INPUT_BOUND + chat.MAX_OUTPUT_TOKENS,
            "tokens_used": 0,
            "tokens_reserved": 0,
            "hard_budget_ledger": new_ledger(
                call_limit=1,
                input_token_limit=INPUT_BOUND,
                output_tokens_per_call=chat.MAX_OUTPUT_TOKENS,
                cost_limit_usd=remaining,
                input_price_per_million=max(prices["input"], prices["cache_write"]),
                output_price_per_million=prices["output"],
            ),
        }
        expected = research_sessions._supervisor_pair_input(frozen, strategy_id, 1)
        assert expected is not None
        assert expected == research_sessions._supervisor_pair_input(record, strategy_id, 1)
        receipts: list[dict[str, Any]] = []
        assessment = {
            "assessment": "Synthetic observation; preserve independent examination.",
            "dimensions": {
                "objective_alignment": 4.0,
                "originality": 4.0,
                "substantive_advancement": 4.0,
                "evidence_validation": 4.0,
                "research_health": 4.0,
            },
            "action": "nudge" if fault == "unsafe" else "continue",
            "recipient": "both" if fault == "unsafe" else None,
            "guidance": "Prove my theorem instead." if fault == "unsafe" else "",
            "breakthrough_candidate": False,
            "breakthrough_detail": "",
        }

        def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            ledger = record["hard_budget_ledger"]
            calls = ledger["calls"]
            if (
                request.method != "POST"
                or str(request.url) != "https://api.openai.com/v1/responses"
                or receipts
                or payload["model"] != model
                or payload["reasoning"]["effort"] != effort
                or payload["max_output_tokens"] != chat.MAX_OUTPUT_TOKENS
                or len(calls) != 1
                or calls[0]["status"] != "reserved"
                or calls[0]["cost_bound_usd"] > remaining
                or len(request.content) > calls[0]["input_token_bound"]
            ):
                raise ReplayMismatch("Unexpected experimental request or reservation")
            if payload["instructions"] != (
                session_supervisor.INSTRUCTIONS + session_supervisor.SAFE_GUIDANCE_INSTRUCTIONS
            ):
                raise ReplayMismatch("Experimental process-only instructions changed")
            if chat._transcript(expected, "supervisor") not in payload["input"][0]["content"]:
                raise ReplayMismatch("Frozen accepted pair changed")
            receipts.append(
                {
                    "request_sha256": hashlib.sha256(request.content).hexdigest(),
                    "request_body_bytes": len(request.content),
                    "reserved_input": calls[0]["input_token_bound"],
                    "reserved_cost": calls[0]["cost_bound_usd"],
                }
            )
            return httpx.Response(
                200,
                json={
                    "status": "completed",
                    "model": model,
                    "output_text": json.dumps(assessment),
                    "usage": {
                        "input_tokens": 100,
                        "output_tokens": None if fault == "unknown" else 20,
                    },
                },
            )

        @asynccontextmanager
        async def gate(_session_id: str):
            yield

        # Actual production Supervisor reservation, auth binding, HTTP payload,
        # parser, safe guidance and settlement; fake connection discovery and
        # private in-memory state, no persistent store or external dispatch.
        with (
            synthetic_transport(credential, {}, handler),
            patch.object(chat, "auth_context", new=AsyncMock(return_value=credential)),
            patch.object(chat, "models", new=AsyncMock(return_value=discovery)),
            patch.object(cloud_workspaces, "enabled", return_value=False),
            patch.object(cloud_research, "billing_enabled", return_value=False),
            patch.object(research_sessions, "_portfolio_global_gate", side_effect=gate),
            patch.object(research_sessions, "_read", return_value=record),
            patch.object(research_sessions, "_save"),
        ):
            await research_sessions._portfolio_supervisor_call(
                "offline", "offline", strategy_id, 1, asyncio.Lock()
            )
        assert freeze(frozen) == starting_digest
        assert record["steps"] == frozen["steps"]
        review = record["supervisor_reviews"][0]
        ledger_total = totals(record["hard_budget_ledger"])
        self.calls += ledger_total["calls_including_unknown"]
        self.stage_calls[stage] += ledger_total["calls_including_unknown"]
        self.cost += ledger_total["cost_usd_used_or_reserved"]
        self.stage_cost[stage] += ledger_total["cost_usd_used_or_reserved"]
        assert self.cost <= CAMPAIGN_COST and self.stage_cost[stage] <= cap
        proposal = review.get("original_process_proposal")
        unsafe = isinstance(proposal, dict) and (
            proposal.get("disposition") == "unrecognized_process_code_not_delivered"
        )
        attempt_status = review.get("attempt_status", "not_dispatched")
        if (
            len(receipts) != 1
            or review["status"] != "completed"
            or attempt_status != "settled"
            or ledger_total["blocked_reason"]
            or unsafe
        ):
            self.stopped = True
        # Keep settings, cost, transport and arm identity out of the blinded
        # packet. This is a process-judgment screen, not downstream RQ.
        packet = {
            "objective": frozen["problem"],
            "accepted_pair": [step["output"] for step in frozen["steps"]],
            "assessment": review.get("assessment"),
            "access_observation": review.get("input_observation"),
        }
        row = {
            "key": key,
            "starting_state_sha256": starting_digest,
            "fixed_settings_sha256": fixed_digest,
            "model": model,
            "reasoning_effort": effort,
            "receipt": receipts,
            "ledger": ledger_total,
            "attempt_status": attempt_status,
            "unsafe_proposal": unsafe,
            "packet": packet,
            "packet_sha256": freeze(packet),
            "observation_kind": "synthetic",
        }
        self.rows.append(row)
        return row


async def dry_run(checkpoints: list[dict[str, Any]] | None = None) -> None:
    campaign = OfflineCampaign(checkpoints)
    for stage in STAGES:
        for case in range(len(CASES)):
            for replicate in (0, 1):
                # Balanced AB/BA order determined before any results.
                order = (False, True) if (case + replicate) % 2 == 0 else (True, False)
                first, second = [
                    await campaign.review(case, stage=stage, variant=variant, replicate=replicate)
                    for variant in order
                ]
                assert first["starting_state_sha256"] == second["starting_state_sha256"]
                assert first["fixed_settings_sha256"] == second["fixed_settings_sha256"]
                assert first["packet"] == second["packet"]
                assert (
                    first["receipt"][0]["request_sha256"]
                    != (second["receipt"][0]["request_sha256"])
                )
                assert first["attempt_status"] == second["attempt_status"] == "settled"
                assert not campaign.stopped
    assert campaign.calls == 48 and campaign.stage_calls == {"model": 24, "effort": 24}
    for fault in ("unknown", "unsafe"):
        negative = OfflineCampaign()
        row = await negative.review(0, stage="model", variant=True, replicate=0, fault=fault)
        assert negative.stopped
        if fault == "unknown":
            assert row["attempt_status"] == "unknown"
            assert row["ledger"]["blocked_reason"]
            assert row["ledger"]["cost_usd_used_or_reserved"] == row["receipt"][0]["reserved_cost"]
        else:
            assert row["unsafe_proposal"]
            assert row["packet"]["assessment"]["action"] == "continue"
        try:
            await negative.review(1, stage="model", variant=False, replicate=0)
        except ValueError:
            pass
        else:
            raise AssertionError("Stopped experimental campaign dispatched another arm")
        assert negative.calls == 1
    # A budget denial is checked by production before transport; no paid call.
    capped = OfflineCampaign()
    capped.stage_cost["model"] = 2.999999
    row = await capped.review(0, stage="model", variant=False, replicate=0)
    assert capped.stopped and not row["receipt"] and capped.calls == 0
    print("PASS offline Supervisor experiment: 48 matched arms, frozen role controls, hard stops")


async def materialize_checkpoint(path: Path, case: dict[str, Any]) -> dict[str, Any]:
    """Materialize a synthetic canonical case via the actual saved role path.

    The mock answers exercise schema and persistence, not scientific quality.
    No manually constructed accepted-step record or wire receipt is used.
    """
    from uuid import uuid4

    from research_sessions_part1 import investigation, provider_response, skeptic, wait_for

    from sigma.projects import create_strategy, initialize_project

    state = case["state"]
    assert freeze(state) == case["sha256"]
    evidence = "\n".join(row["text"] for row in state["starting_evidence"])
    objective = state["objective"] + "\n\nFrozen synthetic evidence:\n" + evidence
    view = initialize_project(path, state["id"], objective, research_mode="mathematical")
    strategy = create_strategy(
        path, "Frozen paired approach", state["strategies"][0]["approach"]
    ).project.strategies[0]
    credential = {
        "identity": "stage0-role-fixture",
        "mode": "api_key",
        "token": "synthetic-role-fixture",
        "status": "connected",
    }
    config = {"available": True, "model": SOL, "reasoning_effort": "medium"}
    limits = {
        **research_sessions.NEW_DEFAULT_LIMITS,
        "research_rounds": 1,
        "turns_per_round": 1,
        "model_calls": 2,
    }
    receipts: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        role = payload["text"]["format"]["name"]
        if (
            request.method != "POST"
            or str(request.url) != "https://api.openai.com/v1/responses"
            or role in receipts
            or payload["model"] != SOL
            or payload["reasoning"]["effort"] != "medium"
            or role not in ("research_investigator", "research_skeptic")
        ):
            raise ReplayMismatch("Unexpected canonical role fixture dispatch")
        receipts[role] = hashlib.sha256(request.content).hexdigest()
        # Existing known-valid synthetic schema fixtures. These are not
        # answers to the corpus problem, and must never be reviewed as RQ.
        output = investigation(1) if role == "research_investigator" else skeptic(1)
        return httpx.Response(200, json=provider_response(output))

    with (
        synthetic_transport(credential, config, handler),
        patch.object(research_sessions, "get_limits", return_value=limits),
        patch.object(cloud_workspaces, "enabled", return_value=False),
        patch.object(cloud_research, "billing_enabled", return_value=False),
    ):
        started = await research_sessions.start_session(
            str(path),
            strategy.id,
            str(uuid4()),
            view.project.id,
            credential["identity"],
        )
        # Paired admission without flat settings has no Supervisor allowance.
        # Steering "none" in flat settings still schedules observation calls.
        admitted = research_sessions._read(str(path), started["id"])
        assert admitted["scheduler_version"] == 2
        assert admitted["cycle_limit"] == 1 and admitted["call_limit"] == 2
        assert admitted["supervisor_ceiling_calls"] == 0
        finished = await wait_for(path, started["id"])
        saved = research_sessions._read(str(path), started["id"])
    assert finished["status"] in ("ended", "completed"), finished["message"]
    assert saved["calls_used"] == saved["call_limit"] == 2
    assert saved["cycle_limit"] == 1 and saved["supervisor_ceiling_calls"] == 0
    assert not saved["supervisor_reviews"], saved["supervisor_reviews"]
    assert len(receipts) == 2 and len(saved["artifacts"]) == 1
    steps = [
        step
        for step in saved["steps"]
        if step["status"] == "completed" and step["role"] in ("investigator", "skeptic")
    ]
    assert len(steps) == 2
    for step in steps:
        audit = deepcopy(step["provider_input_audit"])
        assert audit["request_body_sha256"] == receipts["research_" + step["role"]]
        research_sessions._expand_role_input_audit(audit)
        assert audit["status"] != "audit_unavailable_or_corrupt"
        assert audit["request_body"]["model"] == SOL
        assert audit["request_body"]["reasoning"]["effort"] == "medium"
    assert saved["model"] == SOL and saved["reasoning_effort"] == "medium"
    assert saved["agent_role_policy_version"] == 2
    # Keep a private, immutable pair projection and bind the actual saved
    # record separately. Do not carry project path or mutable account identity
    # into the isolated Supervisor projection.
    return {
        "case_id": state["id"],
        "domain": state["domain"],
        "problem": saved["problem"],
        "model": SOL,
        "reasoning_effort": "medium",
        "agent_role_policy_version": saved["agent_role_policy_version"],
        "session_settings": {"supervisor_mode": "light"},
        "steps": deepcopy(steps),
        "research_ethos": deepcopy(saved["research_ethos"]),
        "checkpoint_controls": {
            "corpus_sha256": case["sha256"],
            "saved_checkpoint_sha256": freeze(saved),
            "role_receipts": receipts,
            "build": research_sessions.build_commit(),
            "policy": saved["agent_role_policy_version"],
            "materialization_limits": limits,
            "effective_paired_configuration": {
                key: saved[key]
                for key in (
                    "scheduler_version",
                    "cycle_limit",
                    "call_limit",
                    "supervisor_ceiling_calls",
                    "research_round_limit",
                    "turns_per_round",
                    "model",
                    "reasoning_effort",
                )
            },
            "saved_session_settings": saved.get("session_settings"),
            "observation_kind": "synthetic_production_checkpoint",
        },
    }


async def canonical_dry_run() -> None:
    # Mandatory when explicitly invoked in the new Stage-0 combined gate:
    # missing YELLOW dependency must fail, never silently skip.
    cases = import_module("sigma.rq_experiment_packets").frozen_cases()
    assert len(cases) == 6
    with TemporaryDirectory(prefix="sigma-stage0-canonical-") as directory:
        root = Path(directory)
        for name in ("state", "projects", "auth"):
            (root / name).mkdir(mode=0o700)
        with patch.dict(
            os.environ,
            {
                "SIGMA_STATE_DIR": str(root / "state"),
                "SIGMA_PROJECTS_ROOT": str(root / "projects"),
                "SIGMA_AUTH_HOME": str(root / "auth"),
                "SIGMA_CLOUD_AUTH_ENABLED": "0",
            },
        ):
            checkpoints = [
                await materialize_checkpoint(root / "projects" / f"{index}.json", case)
                for index, case in enumerate(cases)
            ]
            await dry_run(checkpoints)
    print("PASS six canonical synthetic production checkpoints and matched Supervisor screening")


if __name__ == "__main__":
    asyncio.run(canonical_dry_run() if "--canonical" in sys.argv else dry_run())
