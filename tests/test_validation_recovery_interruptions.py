"""Offline native validation-recovery interruption checkpoints.

A restored durable snapshot models backend death; it is not a subprocess kill.
All role requests use the real dispatch/validation path and synthetic HTTP.
"""

import asyncio
import json
import os
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import AsyncMock, patch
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

from sigma import chat, research_sessions


class ValidationRecoveryInterruptionTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_before_corrective_dispatch(self):
        for action in ("pause", "stop"):
            with self.subTest(action=action):
                await self.exercise("marker", action, restart=False)

    async def test_restart_distinguishes_marker_from_unknown_dispatch(self):
        for boundary in ("marker", "wire"):
            with self.subTest(boundary=boundary):
                await self.exercise(boundary, "pause", restart=True)

    async def exercise(self, boundary, action, *, restart):
        # Historical recovery checkpoints still need to be safely interruptible.
        # Simulate the old strict rejection; the live policy retains the research.
        original_accept = research_sessions._accept_obligation_reviews

        def legacy_reject(*args, **kwargs):
            accepted, ignored = original_accept(*args, **kwargs)
            if ignored:
                raise research_sessions.ProjectError(
                    "An addressed obligation needs a complete unretracted supplied argument"
                )
            return accepted, ignored

        with (
            TemporaryDirectory() as directory,
            patch(
                "sigma.global_research_settings._path",
                return_value=Path(directory) / "research-settings.json",
            ),
        ):
            path = Path(directory) / "interruption.sigma"
            view, strategy, credential, config = await setup(path)
            limits = research_sessions.save_limits(
                str(path),
                {
                    **research_sessions.DEFAULT_LIMITS,
                    "maximum_estimated_cost_usd": 10.0,
                    "maximum_input_tokens_per_session": 600_000,
                },
            )
            reached = asyncio.Event()
            never_release = asyncio.Event()
            seen = []
            checkpoints: dict[str, dict[str, Any]] = {}
            original_role = research_sessions._portfolio_role_call

            async def role_boundary(session_id, *args, **kwargs):
                result = await original_role(session_id, *args, **kwargs)
                if result == "retry" and boundary == "marker":
                    checkpoints["record"] = research_sessions._read(str(path), session_id)
                    reached.set()
                    await never_release.wait()
                return result

            async def handler(request):
                payload = json.loads(request.content)
                context = json.loads(payload["input"])
                role = payload["text"]["format"]["name"]
                seen.append(role)
                if role == "research_investigator":
                    self.assertEqual(len(seen), 1)
                    output = investigation(1)
                    output["reasoning_steps"] = []
                else:
                    current = context["evidence_catalog"]["current_investigator"]
                    self.assertFalse(current["closure_argument"])
                    self.assertIn("closure_argument=true", payload["instructions"])
                    if len(seen) == 3:
                        self.assertEqual(boundary, "wire")
                        self.assertTrue(context["retry_after_obligation_validation"])
                        self.assertIn("was rejected", payload["instructions"])
                        # Read the actual saved reservation after reaching HTTP.
                        identifier = started["id"]
                        checkpoints["record"] = research_sessions._read(str(path), identifier)
                        reached.set()
                        await never_release.wait()
                        self.fail("Interrupted correction unexpectedly resumed")
                    self.assertEqual(len(seen), 2)
                    output = skeptic(1)
                    output["reasoning_assessments"] = []
                    output["obligation_reviews"] = [
                        {
                            "obligation_id": context["obligation_ledger"][0]["obligation_id"],
                            "status": "addressed",
                            "basis_artifact_ids": [],
                            "basis_step_ids": [current["step_id"]],
                            "rationale": "Synthetic unsupported closure.",
                        }
                    ]
                properties = payload["text"]["format"]["schema"]["properties"]
                output = {
                    key: value for key, value in output.items() if key in properties or value != []
                }
                response = provider_response(output)
                response["id"] = f"fixture-{len(seen)}"
                return httpx.Response(200, json=response)

            with (
                patch.dict(
                    os.environ,
                    {
                        "SIGMA_RESEARCH_ITERATION_CONTRACT": "paired-v1",
                        "SIGMA_RESEARCH_ITERATION_POLICY": "legacy-v1",
                        "SIGMA_RESEARCH_SCHEDULE_POLICY": "legacy-v1",
                        "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
                    },
                ),
                patch.object(
                    research_sessions, "auth_context", new=AsyncMock(return_value=credential)
                ),
                patch.object(
                    research_sessions, "configuration", new=AsyncMock(return_value=config)
                ),
                patch(
                    "sigma.research_sessions.httpx.AsyncClient",
                    side_effect=lambda **kwargs: REAL_CLIENT(
                        transport=httpx.MockTransport(handler), **kwargs
                    ),
                ),
                patch.object(research_sessions, "execution_capabilities", return_value=[]),
                patch.object(
                    chat,
                    "respond",
                    new=AsyncMock(return_value={"usage": {"input_tokens": 7, "output_tokens": 2}}),
                ) as supervisor,
                patch.object(research_sessions, "_portfolio_role_call", new=role_boundary),
                patch.object(
                    research_sessions, "_accept_obligation_reviews", side_effect=legacy_reject
                ),
            ):
                started = await research_sessions.start_session(
                    str(path),
                    strategy.id,
                    str(uuid4()),
                    view.project.id,
                    credential["identity"],
                    expected_limits=limits,
                    session_settings={"turn_limit": 1, "supervisor_mode": "none"},
                )
                identifier = started["id"]
                try:
                    await asyncio.wait_for(reached.wait(), timeout=30)
                    snapshot = checkpoints["record"]
                    self.assertEqual(snapshot["status"], "running")
                    attempts = snapshot["steps"]
                    self.assertEqual(len(attempts), 2 if boundary == "marker" else 3)
                    self.assertEqual(snapshot["calls_used"], len(attempts))
                    self.assertEqual(snapshot["call_limit"], started["call_limit"])
                    investigator, rejected = attempts[:2]
                    self.assertEqual(investigator["status"], "completed")
                    self.assertEqual(rejected["status"], "failed")
                    self.assertEqual(rejected["failure_kind"], "response_invalid")
                    self.assertEqual(
                        rejected["response_validation_kind"], "research_validation_failure"
                    )
                    self.assertTrue(rejected["validation_recovery_scheduled"])
                    self.assertEqual(rejected["token_usage_status"], "reported")
                    self.assertEqual(
                        rejected["provider_input_audit"]["status"], "provider_response_invalid"
                    )
                    self.assertNotIn("output", rejected)
                    self.assertIsNotNone(snapshot["strategy_runs"][0]["pending_investigation"])
                    self.assertFalse(snapshot["artifacts"])
                    ledger = snapshot["hard_budget_ledger"]
                    original_rows = deepcopy(ledger["calls"][:2])
                    self.assertEqual(
                        [row["call_id"] for row in original_rows],
                        [investigator["id"], rejected["id"]],
                    )
                    self.assertEqual(
                        [row["status"] for row in original_rows], ["settled", "settled"]
                    )
                    if boundary == "wire":
                        correction = attempts[2]
                        self.assertEqual(correction["status"], "running")
                        self.assertEqual(correction["automatic_retry_of"], rejected["id"])
                        self.assertNotEqual(correction["id"], rejected["id"])
                        self.assertEqual(correction["cycle"], rejected["cycle"])
                        self.assertEqual(ledger["calls"][2]["call_id"], correction["id"])
                        self.assertEqual(ledger["calls"][2]["status"], "reserved")
                    else:
                        self.assertEqual(len(ledger["calls"]), 2)
                        self.assertEqual(snapshot["strategy_runs"][0]["status"], "queued")
                finally:
                    # Actual public control cancels the native task; never leave a
                    # blocked fake transport or worker lock behind on assertion failure.
                    await research_sessions.control_session(str(path), identifier, action)
                    await wait_for(path, identifier)
                cancelled = research_sessions._read(str(path), identifier)
                self.assertEqual(cancelled["status"], "stopped" if action == "stop" else "paused")
                self.assertEqual(len(cancelled["steps"]), len(attempts))
                self.assertEqual(cancelled["calls_used"], len(attempts))
                self.assertEqual(cancelled["steps"][:2], attempts[:2])
                self.assertEqual(cancelled["hard_budget_ledger"]["calls"][:2], original_rows)
                self.assertFalse(cancelled["artifacts"])
                if restart:
                    # As in the existing iteration-contract recovery fixture,
                    # restore the exact pre-cancellation image with no live task.
                    # Public get_session drives native locked disk recovery.
                    research_sessions._save(str(path), snapshot)
                    research_sessions.get_session(str(path), identifier)
                final = research_sessions._read(str(path), identifier)
                self.assertEqual(final["status"], cancelled["status"])
                self.assertEqual(final["calls_used"], len(attempts))
                self.assertEqual(final["call_limit"], started["call_limit"])
                self.assertEqual(final["steps"][:2], attempts[:2])
                self.assertFalse(final["artifacts"])
                self.assertIsNotNone(final["strategy_runs"][0]["pending_investigation"])
                self.assertEqual(final["current_steps"], [])
                self.assertIsNone(final["current_step"])
                rows = final["hard_budget_ledger"]["calls"]
                self.assertEqual(rows[:2], original_rows)
                self.assertEqual(len(rows), len(attempts))
                if boundary == "wire":
                    correction = attempts[2]
                    interrupted = final["steps"][2]
                    self.assertEqual(interrupted["id"], correction["id"])
                    self.assertEqual(interrupted["automatic_retry_of"], rejected["id"])
                    self.assertEqual(interrupted["status"], "interrupted")
                    self.assertEqual(interrupted["attempt_status"], "unknown")
                    self.assertEqual(interrupted["interruption_reason"], "backend_restart")
                    self.assertEqual(rows[2]["status"], "unknown")
                    self.assertEqual(rows[2]["call_id"], correction["id"])
                    self.assertEqual(
                        rows[2]["cost_bound_usd"], ledger["calls"][2]["cost_bound_usd"]
                    )
                    self.assertEqual(
                        final["hard_budget_ledger"]["blocked_reason"],
                        "Provider call outcome or usage is unknown",
                    )
                else:
                    self.assertFalse(final["hard_budget_ledger"].get("blocked_reason"))
                # Repeated public reads must not replay either the known invalid
                # attempt or the uncertain correction, or start a Supervisor.
                for _ in range(3):
                    research_sessions.get_session(str(path), identifier)
                    await asyncio.sleep(0)
                self.assertEqual(
                    seen,
                    ["research_investigator", "research_skeptic"]
                    + (["research_skeptic"] if boundary == "wire" else []),
                )
                supervisor.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
