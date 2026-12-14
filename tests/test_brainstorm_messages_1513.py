"""Offline Brainstorm message protocol tests; no provider transport."""

import unittest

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
            with self.subTest(data_type=type(data["message"])):
                with self.assertRaises(ValidationError):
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


if __name__ == "__main__":
    unittest.main()
