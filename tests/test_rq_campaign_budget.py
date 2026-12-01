"""Provider-free campaign allocation and independent receipt controls."""

import hashlib
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from sigma import rq_campaign_budget as campaign
from sigma.research_budget import (
    BudgetExceeded,
    mark_unknown,
    new_ledger,
    reserve_before_dispatch,
    settle_after_response,
)


class CampaignTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name).resolve() / "campaign.json"
        self.limits = {
            "call_limit": 1,
            "input_token_limit": 20000,
            "output_tokens_per_call": 32,
            "total_output_token_limit": 32,
            "cost_limit_usd": 1.0,
            "input_price_per_million": 1.0,
            "output_price_per_million": 2.0,
        }
        self.slots = [
            {
                "slot_id": str(i),
                "kind": kind,
                "binding_sha256": str(i) * 64,
                "limits": {
                    **self.limits,
                    **({"call_limit": 2, "total_output_token_limit": 64} if i == 1 else {}),
                },
            }
            for i, kind in enumerate(("paired", "comparator", "review"), 1)
        ]
        self.plan = campaign.freeze_campaign(
            self.slots,
            total_cost_nanos=3_000_000_000,
            total_calls=4,
            total_input=60000,
            total_output=128,
        )
        self.digest = self.plan["sha256"]
        campaign.initialize(self.path, self.plan, self.digest)

    def ledger(self, number=1):
        return new_ledger(**self.slots[number - 1]["limits"], strict_output_cap=True)

    def args(self, number, ledger):
        return self.path, self.plan, self.digest, str(number), str(number) * 64, ledger

    def settled(self, number, response_id):
        ledger = self.ledger(number)
        campaign.claim_slot(*self.args(number, ledger))
        reserve_before_dispatch(ledger, call_id="call", request_body=b"{}")
        campaign.check_slot_dispatch(*self.args(number, ledger), call_id="call")
        settle_after_response(ledger, call_id="call", input_tokens=10, output_tokens=20)
        raw = json.dumps(
            {"id": response_id, "usage": {"input_tokens": 10, "output_tokens": 20}}
        ).encode()
        evidence = {"call_id": "call", "raw": raw, "sha256": hashlib.sha256(raw).hexdigest()}
        return ledger, [evidence]

    def test_cap_includes_review_and_output(self):
        for cost, output in ((2_999_999_999, 128), (3_000_000_000, 127)):
            with self.assertRaises(BudgetExceeded):
                campaign.freeze_campaign(
                    self.slots,
                    total_cost_nanos=cost,
                    total_calls=4,
                    total_input=60000,
                    total_output=output,
                )
        with self.assertRaises(FileExistsError):
            campaign.initialize(self.path, self.plan, self.digest)

    def test_concurrent_one_use(self):
        def claim():
            try:
                campaign.claim_slot(*self.args(1, self.ledger()))
                return True
            except BudgetExceeded:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(lambda _: claim(), range(2))), [False, True])
        with self.assertRaises(BudgetExceeded):
            campaign.check_slot_dispatch(*self.args(2, self.ledger(2)), call_id="unclaimed")

    def test_unknown_retains_hold_and_fences_sibling(self):
        ledger = self.ledger()
        campaign.claim_slot(*self.args(1, ledger))
        reserve_before_dispatch(ledger, call_id="unknown", request_body=b"{}")
        campaign.check_slot_dispatch(*self.args(1, ledger), call_id="unknown")
        reserve_before_dispatch(
            ledger, call_id="sibling", request_body=b"{}", allow_concurrent=True
        )
        campaign.check_slot_dispatch(*self.args(1, ledger), call_id="sibling")
        mark_unknown(ledger, call_id="unknown")
        campaign.stop_campaign(*self.args(1, ledger))
        with self.assertRaises(BudgetExceeded):
            campaign.claim_slot(*self.args(2, self.ledger(2)))
        result = campaign.reconcile_slot(*self.args(1, ledger), [])
        self.assertGreater(result["held_tokens"], 0)
        self.assertEqual(result["unknown_or_reserved_calls"], 2)
        self.assertIsNone(result["reported_tokens"])
        self.assertEqual(ledger["calls"][1]["status"], "reserved")
        with self.assertRaises(BudgetExceeded):
            campaign.claim_slot(*self.args(2, self.ledger(2)))

    def test_charged_overrun_fences_concurrent_sibling(self):
        ledger = self.ledger()
        campaign.claim_slot(*self.args(1, ledger))
        reserve_before_dispatch(ledger, call_id="overrun", request_body=b"{}")
        campaign.check_slot_dispatch(*self.args(1, ledger), call_id="overrun")
        reserve_before_dispatch(
            ledger, call_id="sibling", request_body=b"{}", allow_concurrent=True
        )
        campaign.check_slot_dispatch(*self.args(1, ledger), call_id="sibling")
        with self.assertRaises(BudgetExceeded):
            settle_after_response(ledger, call_id="overrun", input_tokens=10, output_tokens=33)
        campaign.stop_campaign(*self.args(1, ledger))
        result = campaign.reconcile_slot(*self.args(1, ledger), [])
        self.assertTrue(result["budget_exceeded"])
        self.assertEqual(result["known_tokens"], 43)
        self.assertIsNone(result["reported_tokens"])
        with self.assertRaises(BudgetExceeded):
            campaign.claim_slot(*self.args(2, self.ledger(2)))
        self.assertEqual(ledger["calls"][1]["status"], "reserved")
        self.assertGreater(result["held_tokens"], 0)

    def test_frozen_order_and_single_active_slot(self):
        with self.assertRaises(BudgetExceeded):
            campaign.claim_slot(*self.args(2, self.ledger(2)))
        ledger, receipts = self.settled(1, "first")
        with self.assertRaises(BudgetExceeded):
            campaign.claim_slot(*self.args(2, self.ledger(2)))
        campaign.reconcile_slot(*self.args(1, ledger), receipts)
        with self.assertRaises(BudgetExceeded):
            campaign.claim_slot(*self.args(3, self.ledger(3)))
        campaign.claim_slot(*self.args(2, self.ledger(2)))
        reordered = campaign.freeze_campaign(
            list(reversed(self.slots)),
            total_cost_nanos=3_000_000_000,
            total_calls=4,
            total_input=60000,
            total_output=128,
        )
        self.assertNotEqual(reordered["sha256"], self.digest)

    def test_missing_journal_cannot_reinitialize_existing_lock(self):
        self.path.unlink()
        with self.assertRaises(FileExistsError):
            campaign.initialize(self.path, self.plan, self.digest)

    def test_distinct_receipts_and_separate_review(self):
        for i in (1, 2, 3):
            ledger, receipts = self.settled(i, f"response-{i}")
            result = campaign.reconcile_slot(*self.args(i, ledger), receipts)
            self.assertEqual(result["reported_tokens"], 30)
        report = campaign.campaign_report(self.path, self.plan, self.digest)
        self.assertEqual(report["groups"]["treatment"]["reported_tokens"], 60)
        self.assertEqual(report["groups"]["review"]["reported_tokens"], 30)
        self.assertFalse(report["provider_invoice_verified"])

    def test_duplicate_receipt_across_slots_stops_campaign(self):
        a, proof = self.settled(1, "same")
        campaign.reconcile_slot(*self.args(1, a), proof)
        b, proof = self.settled(2, "same")
        with self.assertRaises(BudgetExceeded):
            campaign.reconcile_slot(*self.args(2, b), proof)
        self.assertTrue(campaign.campaign_report(self.path, self.plan, self.digest)["stopped"])

    def test_missing_receipt_suppresses_denominator(self):
        ledger, _ = self.settled(1, "not-captured")
        result = campaign.reconcile_slot(*self.args(1, ledger), [])
        self.assertEqual(result["known_tokens"], 30)
        self.assertEqual(result["missing_settled_receipts"], 1)
        self.assertIsNone(result["equivalent_cost_usd"])
        self.assertTrue(campaign.campaign_report(self.path, self.plan, self.digest)["stopped"])

    def test_exact_call_gate_one_use_under_concurrency(self):
        ledger = self.ledger()
        campaign.claim_slot(*self.args(1, ledger))
        reserve_before_dispatch(ledger, call_id="call", request_body=b"{}")

        def dispatch():
            try:
                campaign.check_slot_dispatch(*self.args(1, ledger), call_id="call")
                return True
            except BudgetExceeded:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(lambda _: dispatch(), range(2))), [False, True])
        self.assertTrue(campaign.campaign_report(self.path, self.plan, self.digest)["stopped"])
        self.assertEqual(ledger["calls"][0]["status"], "reserved")

    def test_terminal_history_cannot_drop_consumed_call(self):
        ledger = self.ledger()
        campaign.claim_slot(*self.args(1, ledger))
        reserve_before_dispatch(ledger, call_id="call", request_body=b"{}")
        campaign.check_slot_dispatch(*self.args(1, ledger), call_id="call")
        ledger["calls"].clear()
        with self.assertRaises(BudgetExceeded):
            campaign.reconcile_slot(*self.args(1, ledger), [])
        report = campaign.campaign_report(self.path, self.plan, self.digest)
        self.assertTrue(report["stopped"])
        self.assertEqual(report["groups"]["treatment"]["active_slots"], 1)

    def test_wrong_reservation_cannot_gate(self):
        ledger = self.ledger()
        campaign.claim_slot(*self.args(1, ledger))
        reserve_before_dispatch(ledger, call_id="actual", request_body=b"{}")
        with self.assertRaises(BudgetExceeded):
            campaign.check_slot_dispatch(*self.args(1, ledger), call_id="different")
        self.assertTrue(campaign.campaign_report(self.path, self.plan, self.digest)["stopped"])

    def test_binding_and_ledger_drift(self):
        ledger = self.ledger()
        ledger["total_output_token_limit"] = 33
        with self.assertRaises(BudgetExceeded):
            campaign.claim_slot(*self.args(1, ledger))


if __name__ == "__main__":
    unittest.main()
