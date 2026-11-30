"""Offline adapter policy and unsafe proposal regression tests."""

import unittest
from copy import deepcopy

from sigma.research_curation_requests import RequestPolicy, prepare_request, validate_result


def ledger():
    return [
        {
            "obligation_id": f"o{n:02}",
            "text": f"Check whether property {n} holds",
            "text_complete": True,
            "status": "unresolved",
            "kind": "substantive",
            "scope_assumptions": ["x > 0"],
            "importance": {"level": "nonblocking_followup" if n == 1 else "undetermined"},
            "source_refs": [{"project_id": "p", "strategy_id": "s", "artifact_id": str(n)}],
        }
        for n in range(30)
    ]


def plan(rows, **overrides):
    options = {
        "policy": RequestPolicy(enabled=True, minimum_changed_rows=2),
        "strategy_id": "s",
        "cycle": 4,
        "objective": "Investigate the stated properties",
        "question": "Find a useful discriminating test",
        "active_limit": 5,
        "model": "test-model",
        "effort": "low",
        "mode": "api_key",
        "attempts": [],
        **overrides,
    }
    return prepare_request(rows, **options)


class CurationRequestTests(unittest.TestCase):
    def test_pressure_delta_frequency_unknown_delivery_and_budget_bound(self):
        rows = ledger()
        first = plan(rows)
        self.assertEqual(first["status"], "prepared")
        self.assertLessEqual(len(first["supplied_ids"]), 24)
        self.assertLessEqual(first["payload_bytes"], 24_000)
        self.assertEqual(first["payload"]["max_output_tokens"], 1024)
        self.assertEqual(plan(rows, policy=RequestPolicy())["reason"], "disabled")
        self.assertEqual(plan(rows[:3])["reason"], "no_attention_pressure")
        attempt = {**first, "status": "dispatched_unknown"}
        self.assertEqual(plan(rows, cycle=5, attempts=[attempt])["reason"], "frequency_limit")
        changed = deepcopy(rows)
        changed[0]["source_refs"].append(
            {"project_id": "p", "strategy_id": "s", "artifact_id": "new-pointer"}
        )
        self.assertEqual(
            plan(changed, cycle=7, attempts=[attempt])["reason"], "insufficient_delta"
        )
        changed[0]["text"] += " under the additional condition"
        changed[1]["text"] += " in the finite case"
        self.assertEqual(plan(changed, cycle=7, attempts=[attempt])["status"], "prepared")
        self.assertEqual(
            plan(changed, cycle=10, attempts=[attempt, {**attempt, "cycle": 7}])["reason"],
            "call_limit",
        )
        self.assertNotIn("max_output_tokens", plan(rows, mode="chatgpt")["payload"])

    def test_exact_scoped_attention_and_atomic_rejection(self):
        rows = ledger()
        original = deepcopy(rows)
        request = plan(rows)
        action = {
            "operation": "deprioritize",
            "obligation_id": "o01",
            "exact_text": rows[1]["text"],
            "rationale": "The saved scientific review calls this a nonblocking follow-up.",
        }
        raw = {"base_revision": request["base_revision"], "groups": [], "attention": [action]}
        delta = validate_result(rows, request, raw, active_limit=5)
        self.assertEqual(delta["attention"], [action])
        self.assertEqual(rows, original)
        for invalid in (
            {"operation": "addressed"},
            {"obligation_id": "o02", "exact_text": rows[2]["text"]},
            {"obligation_id": "foreign"},
            {"exact_text": "not supplied"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_result(
                    rows, request, {**raw, "attention": [action, {**action, **invalid}]},
                    active_limit=5,
                )
        changed = deepcopy(rows)
        changed[1]["status"] = "addressed"
        with self.assertRaises(ValueError):
            validate_result(changed, request, raw, active_limit=5)
        self.assertEqual(rows, original)


if __name__ == "__main__":
    unittest.main()
