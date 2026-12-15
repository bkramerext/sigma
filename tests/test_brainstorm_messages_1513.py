"""Offline Brainstorm message protocol tests; no provider transport."""

import asyncio
import os
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from pydantic import ValidationError

from sigma import brainstorm_messages as bm
from sigma import research_sessions as rs
from sigma.projects import ProjectError


class BrainstormMessagesTests(unittest.TestCase):
    def test_one_field_wire_and_exact_markdown(self):
        context = {bm.KEY: bm.VERSION, "session_settings": {"brainstorm_mode": True}}
        data = {"message": "  Consider $x^2$.\n\nWhat about the boundary?"}
        for role in ("investigator", "skeptic"):
            with self.subTest(role=role):
                schema = rs._role_wire_schema(role, context)
                self.assertEqual(list(schema["properties"]), ["message"])
                self.assertEqual(schema["required"], ["message"])
                self.assertFalse(schema["additionalProperties"])
                self.assertIs(rs._role_schema_model(role, context), bm.BrainstormMessage)
                self.assertEqual(
                    rs._validate_role_domain_response(
                        {bm.KEY: bm.VERSION}, role, context, data.copy(), bm.BrainstormMessage
                    ),
                    data,
                )
                self.assertIn("one complete", rs._role_instructions(role, context))

    def test_no_fabricated_research_fields_or_unknown_protocol(self):
        for data in (
            {"message": " "},
            {"message": 3},
            {"message": "Idea", "score": 1},
            {"message": "x" * 12001},
        ):
            with self.subTest(data_type=type(data["message"])), self.assertRaises(ValidationError):
                bm.BrainstormMessage.model_validate(data)
        for version in (None, True, 2, "1"):
            self.assertFalse(bm.enabled({bm.KEY: version}))
        with self.assertRaises(ProjectError):
            rs._validate_role_domain_response(
                {}, "investigator", {bm.KEY: 1}, {"message": "Idea"}, bm.BrainstormMessage
            )

    def test_historical_and_ordinary_research_schema_unchanged(self):
        for context in ({}, {"session_settings": {"brainstorm_mode": True}}):
            self.assertIs(rs._role_schema_model("investigator", context), rs.Investigator)
            self.assertIs(rs._role_schema_model("skeptic", context), rs.Skeptic)
            self.assertIn("claim", rs._role_wire_schema("investigator", context)["properties"])
            self.assertIn("assessment", rs._role_wire_schema("skeptic", context)["properties"])

    def test_history_only_completed_versioned_branch_contributions(self):
        def step(index, role, **changes):
            return {
                "id": str(index),
                "cycle": index // 2 + 1,
                "strategy_id": "s",
                "status": "completed",
                "role": role,
                bm.KEY: bm.VERSION,
                "output": {"message": str(index)},
                **changes,
            }

        record = {
            "steps": [
                step(0, "investigator"),
                step(1, "skeptic", status="failed"),
                step(2, "skeptic"),
                step(3, "investigator", strategy_id="other"),
                step(4, "skeptic", brainstorm_message_version=0),
            ]
        }
        self.assertEqual(
            [(entry["speaker"], entry["message"]) for entry in bm.history(record, "s")],
            [("ai_1", "0"), ("ai_2", "2")],
        )

    def test_dispatch_context_keeps_targeted_guidance_and_saved_messages(self):
        from sigma import session_supervisor

        guidance = next(iter(session_supervisor.PROCESS_GUIDANCE.values()))
        branch = {
            "strategy_id": "s",
            "strategy_title": "Idea",
            "strategy_text": "Explore alternatives.",
            "current_question": "What follows?",
        }
        record = {
            bm.KEY: bm.VERSION,
            "problem": "Compare constructions.",
            "artifacts": [],
            "session_settings": {
                "brainstorm_mode": True,
                "supervisor_mode": "medium",
                session_supervisor.STEERING_KEY: session_supervisor.STEERING_V2,
            },
            "steps": [
                {
                    bm.KEY: bm.VERSION,
                    "id": "first",
                    "cycle": 1,
                    "strategy_id": "s",
                    "status": "completed",
                    "role": "investigator",
                    "output": {"message": "An exact prior message."},
                }
            ],
            "supervisor_reviews": [
                {
                    "id": "review",
                    "strategy_id": "s",
                    "cycle": 1,
                    "status": "completed",
                    "assessment": {
                        "action": "nudge",
                        "recipient": "ai_2",
                        "guidance": guidance,
                    },
                }
            ],
            "interventions": [
                {
                    "id": "human",
                    "kind": "guidance",
                    "text": "Check the boundary.",
                    "submitted_at": "2026-01-01T00:00:00Z",
                    "deliveries": [{"strategy_id": "s", "role": "skeptic", "status": "queued"}],
                }
            ],
        }
        original = deepcopy(record)
        for role in ("investigator", "skeptic"):
            with self.subTest(role=role):
                context, *_ = rs._portfolio_dispatch_context(record, branch, role, 2, "s", None, [])
                self.assertEqual(
                    [row["message"] for row in context["brainstorm_messages"]],
                    ["An exact prior message."],
                )
                self.assertEqual(
                    list(rs._role_wire_schema(role, context)["properties"]), ["message"]
                )
                self.assertNotIn("obligation_ledger", context)
                if role == "skeptic":
                    self.assertEqual(context["supervisor_guidance"], guidance)
                    self.assertEqual(context["supervisor_guidance_id"], "review")
                    self.assertEqual(
                        [row["text"] for row in context["human_guidance"]],
                        ["Check the boundary."],
                    )
                else:
                    self.assertNotIn("supervisor_guidance", context)
                    self.assertEqual(context["human_guidance"], [])
        self.assertEqual(record, original)

    def test_accepted_messages_are_immutable(self):
        step = {
            "id": "one",
            "strategy_id": "s",
            "cycle": 1,
            "role": "investigator",
            "status": "completed",
            bm.KEY: bm.VERSION,
            "output": {"message": "original"},
        }
        original = {bm.KEY: bm.VERSION, "steps": [step]}
        updated = deepcopy(original)
        updated["steps"][0]["duration"] = 1
        rs._assert_session_build_immutable(original, updated)
        for key, value in (
            ("output", {"message": "changed"}),
            ("id", "other"),
            ("cycle", 2),
            ("role", "skeptic"),
            ("strategy_id", "other"),
            ("attempt_id", "other"),
            ("model", "other-model"),
            ("reasoning_effort", "high"),
            ("provider", "vertex"),
            ("connection_id", "other-connection"),
            ("status", "failed"),
            (bm.KEY, None),
        ):
            updated = deepcopy(original)
            updated["steps"][0][key] = value
            with self.subTest(key=key), self.assertRaises(ProjectError):
                rs._assert_session_build_immutable(original, updated)
        for steps in ([], [step, {**step, "id": "two"}], [step, step]):
            with self.subTest(steps=steps), self.assertRaises(ProjectError):
                rs._assert_session_build_immutable(original, {**original, "steps": steps})
        legacy = {"steps": [{**step, bm.KEY: None}]}
        rs._assert_session_build_immutable(legacy, {"steps": []})

    def test_stopped_complete_pending_pair_recovers_next_round_without_artifact(self):
        branch = {
            "strategy_id": "s",
            "strategy_title": "Idea",
            "status": "stopped",
            "cycle": 1,
            "pending_investigation": {"message": "first"},
            "pending_skeptic": {"message": "second"},
        }
        record = {
            bm.KEY: bm.VERSION,
            "id": "session",
            "status": "stopped",
            "cycle_limit": 2,
            "scheduler_version": 2,
            "strategy_runs": [branch],
            "artifacts": [],
            "steps": [
                {
                    bm.KEY: bm.VERSION,
                    "id": role,
                    "role": role,
                    "status": "completed",
                    "strategy_id": "s",
                    "cycle": 1,
                    "output": {"message": message},
                }
                for role, message in (("investigator", "first"), ("skeptic", "second"))
            ],
        }
        original = deepcopy(record)
        plan, error = rs._protocol_completion_recovery_plan(record)
        self.assertIsNone(error)
        self.assertIsNotNone(plan)
        assert plan is not None
        self.assertEqual(plan["required_calls"], 2)
        self.assertEqual(plan["completed_turns"], 2)
        self.assertEqual(
            (plan["branches"][0]["role"], plan["branches"][0]["cycle"]), ("investigator", 2)
        )
        self.assertEqual(record, original)
        branch["pending_skeptic"] = {"message": "wrong"}
        self.assertIsNone(rs._protocol_completion_recovery_plan(record)[0])
        branch["pending_skeptic"] = {"message": "second"}
        duplicate_id = deepcopy(record)
        duplicate_id["steps"][1]["id"] = duplicate_id["steps"][0]["id"]
        with self.assertRaisesRegex(ProjectError, "does not match"):
            rs._require_accepted_brainstorm_pair(duplicate_id, branch)
        wrong_cycle = deepcopy(record)
        wrong_cycle["steps"][1]["cycle"] = 2
        with self.assertRaisesRegex(ProjectError, "does not match"):
            rs._require_accepted_brainstorm_pair(wrong_cycle, branch)
        rs._commit_brainstorm_pair(record, branch)
        self.assertNotIn("pending_skeptic", branch)
        self.assertNotIn("pending_investigation", branch)
        self.assertEqual(record["steps"], original["steps"])
        self.assertEqual(record["artifacts"], [])


    def test_transcript_retains_historical_message_pmt_and_sponsor_after_change(self):
        """Saved Brainstorm turns must not be relabeled using current PMT choices."""
        from sigma import session_log

        first = "First idea: test the boundary."
        second = "Second idea: use a different construction."
        session = {
            "number": 7,
            "status": "ended",
            "session_settings": {"brainstorm_mode": True},
            "steps": [
                {
                    "id": "first",
                    "strategy_id": "s",
                    "cycle": 1,
                    "role": "investigator",
                    "status": "completed",
                    bm.KEY: bm.VERSION,
                    "finished_at": "2026-12-14T01:00:00Z",
                    "output": {"message": first},
                    "pmt": {
                        "provider": "openai",
                        "model": "gpt-6.1-sol",
                        "thinking": "high",
                        "sponsored": False,
                    },
                },
                {
                    "id": "second",
                    "strategy_id": "s",
                    "cycle": 1,
                    "role": "skeptic",
                    "status": "completed",
                    bm.KEY: bm.VERSION,
                    "finished_at": "2026-12-14T01:01:00Z",
                    "output": {"message": second},
                    "pmt": {
                        "provider": "vertex",
                        "model": "gemini-4-neon",
                        "thinking": "low",
                        "sponsored": True,
                    },
                },
            ],
        }
        saved = deepcopy(session)
        before = session_log.transcript_saved_steps(session)
        # A later active choice must not rewrite either accepted physical PMT.
        session["selected_pmt"] = {
            "provider": "openai",
            "model": "gpt-6-astra",
            "thinking": "xhigh",
            "sponsored": False,
        }
        after = session_log.transcript_saved_steps(session)
        self.assertEqual(before, after)
        self.assertEqual([row["text"] for row in after], [first, second])
        self.assertEqual(
            [row["pmt_label"] for row in after],
            ["ChatGPT:Sol:High", "Gemini:Neon:Low"],
        )
        self.assertFalse(saved["steps"][0]["pmt"]["sponsored"])
        self.assertTrue(saved["steps"][1]["pmt"]["sponsored"])
        markdown = session_log.transcript_markdown_export(
            [], [], session, "Brainstorm", after
        )
        self.assertIn("### AI #1 · ChatGPT:Sol:High", markdown)
        self.assertIn("### AI #2 · Gemini:Neon:Low", markdown)
        self.assertIn(first, markdown)
        self.assertIn(second, markdown)
        self.assertNotIn("Astra", markdown)
        # A sponsored physical attempt must remain distinguishable in export,
        # not just inside an inaccessible raw session record.
        self.assertIn("Sponsored", markdown)


class BrainstormLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_worker_stop_resume_preserves_first_message(self):
        from research_sessions_part1 import setup, wait_for

        from sigma import cloud_research

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "brainstorm.sigma"
            view, strategy, credential, config = await setup(path)
            first = "An initial idea.\\n\\nCheck $x=0$."
            second = "A different construction."
            entered = asyncio.Event()
            observed = []
            session_id = None

            async def provider(record, role, context, timeout_seconds=None, step_id=None):
                self.assertTrue(bm.enabled(record))
                self.assertTrue(bm.enabled(context))
                self.assertEqual(
                    list(rs._role_wire_schema(role, context)["properties"]), ["message"]
                )
                self.assertNotIn("obligation_ledger", context)
                messages = [row["message"] for row in context["brainstorm_messages"]]
                observed.append((role, messages, step_id))
                if role == "investigator":
                    return {"message": first}, {"input_tokens": 120, "output_tokens": 90}
                if len(observed) == 2:
                    entered.set()
                    await asyncio.Event().wait()
                return {"message": second}, {"input_tokens": 120, "output_tokens": 90}

            with (
                patch.dict(os.environ, {"SIGMA_REFERENCE_COMPILATION_ENABLED": "false"}),
                patch(
                    "sigma.research_reference_content._read_remote", side_effect=OSError("offline")
                ),
                patch.object(rs, "auth_context", new=AsyncMock(return_value=credential)),
                patch.object(rs, "configuration", new=AsyncMock(return_value=config)),
                patch.object(rs, "_call", new=AsyncMock(side_effect=provider)),
                patch.object(rs, "execution_capabilities", return_value=[]),
                patch.object(cloud_research, "billing_enabled", return_value=False),
                patch("sigma.memory_guard.require_capacity"),
            ):
                limits = rs.save_limits(
                    str(path),
                    {
                        **rs.NEW_DEFAULT_LIMITS,
                        "research_rounds": 1,
                        "turns_per_round": 1,
                        "model_calls": 2,
                    },
                )
                try:
                    started = await rs.start_session(
                        str(path),
                        strategy.id,
                        str(uuid4()),
                        view.project.id,
                        credential["identity"],
                        expected_limits=limits,
                        session_settings={
                            "brainstorm_mode": True,
                            "supervisor_mode": "none",
                            "turn_limit": 1,
                        },
                    )
                    session_id = started["id"]
                    await asyncio.wait_for(entered.wait(), 10)
                    stopped = await rs.control_session(str(path), session_id, "stop")
                    self.assertEqual(stopped["status"], "stopped")
                    saved = rs._read(str(path), session_id)
                    history = bm.history(saved, strategy.id)
                    self.assertEqual([row["message"] for row in history], [first])
                    original = next(
                        step for step in saved["steps"] if step["id"] == history[0]["step_id"]
                    )
                    resumed = await rs.control_session(str(path), session_id, "resume")
                    self.assertEqual(resumed["status"], "queued")
                    result = await wait_for(path, session_id)
                    self.assertEqual(result["status"], "ended", result.get("message"))
                    final = rs._read(str(path), session_id)
                    self.assertEqual(
                        [row["message"] for row in bm.history(final, strategy.id)],
                        [first, second],
                    )
                    self.assertEqual(final["steps"][0], original)
                    self.assertEqual(
                        [row[0] for row in observed], ["investigator", "skeptic", "skeptic"]
                    )
                    self.assertEqual(observed[-1][1], [first])
                    self.assertEqual(len({row[2] for row in observed}), 3)
                    self.assertEqual(final["artifacts"], [])
                finally:
                    task = rs._tasks.get(session_id) if session_id else None
                    if task is not None and not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
