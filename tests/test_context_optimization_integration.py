"""Provider-free checks at the real exact-wire research boundary."""

import hashlib
import json
import unittest
from unittest.mock import patch

from sigma import research_sessions as sessions
from sigma.context_optimization import OptimizationConfig
from sigma.projects import ProjectError


class ContextOptimizationIntegrationTests(unittest.TestCase):
    def test_compact_json_preserves_role_request_and_audit(self):
        context = {
            "problem": "Investigate λ; preserve  x  exactly.",
            "records": [{"id": 1, "status": "open"}, {"id": 2, "status": "met"}],
        }
        for mode in ("api_key", "chatgpt"):
            for role in ("investigator", "skeptic"):
                with self.subTest(mode=mode, role=role):
                    baseline_record = {
                        "mode": mode,
                        "model": "gpt-6.1-sol",
                        "reasoning_effort": "high",
                    }
                    enabled_record = {
                        **baseline_record,
                        "context_optimization_config": OptimizationConfig(True).snapshot(),
                    }
                    baseline = sessions._role_request_payload(baseline_record, role, context)
                    with patch(
                        "sigma.global_research_settings.load_config",
                        side_effect=AssertionError("dispatch must use frozen settings"),
                    ):
                        optimized = sessions._role_request_payload(enabled_record, role, context)
                        audit = sessions._role_input_audit(enabled_record, role, context, None)
                    original_input = baseline["input"]
                    final_input = optimized["input"]
                    if mode == "chatgpt":
                        original_input = original_input[0]["content"]
                        final_input = final_input[0]["content"]
                    self.assertEqual(json.loads(original_input), json.loads(final_input))
                    self.assertEqual(
                        {k: v for k, v in baseline.items() if k != "input"},
                        {k: v for k, v in optimized.items() if k != "input"},
                    )
                    original_wire = sessions._serialized_role_request(baseline)
                    final_wire = sessions._serialized_role_request(optimized)
                    self.assertLess(len(final_wire), len(original_wire))
                    self.assertEqual(
                        audit["request_body_sha256"], hashlib.sha256(final_wire).hexdigest()
                    )
                    self.assertEqual(
                        audit["context_optimization"]["baseline_request_bytes"], len(original_wire)
                    )
                    self.assertEqual(
                        audit["context_optimization"]["final_request_bytes"], len(final_wire)
                    )
                    self.assertIsNone(audit["context_optimization"]["saved_tokens"])
                    sessions._expand_role_input_audit(audit)
                    self.assertEqual(audit["request_body"], optimized)
                    self.assertNotIn(
                        "context_optimization",
                        sessions._role_input_audit(baseline_record, role, context, None),
                    )
                    disabled = sessions._role_request_payload(
                        {
                            **baseline_record,
                            "context_optimization_config": OptimizationConfig().snapshot(),
                        },
                        role,
                        context,
                    )
                    self.assertEqual(sessions._serialized_role_request(disabled), original_wire)
                    self.assertEqual(
                        sessions._role_request_payload(
                            enabled_record, role, context, enforce_limit=False
                        ),
                        baseline,
                    )

    def test_frozen_configuration_cannot_change(self):
        before = {}
        after = {"context_optimization_config": OptimizationConfig(True).snapshot()}
        with self.assertRaises(ProjectError):
            sessions._assert_session_build_immutable(before, after)


if __name__ == "__main__":
    unittest.main()
