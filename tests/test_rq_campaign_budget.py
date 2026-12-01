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
    settle_rejected,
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

    def reserve(self, ledger, call_id, *, concurrent=False):
        row = reserve_before_dispatch(
            ledger, call_id=call_id, request_body=b"{}", allow_concurrent=concurrent
        )
        row["request_body_sha256"] = hashlib.sha256(b"{}").hexdigest()
        row["purpose"] = "role"
        return row

    def capture(self, number, call_id, raw, *, status=200):
        campaign.capture_slot_receipt(
            self.path,
            self.plan,
            self.digest,
            str(number),
            str(number) * 64,
            call_id=call_id,
            raw=raw,
            sha256=hashlib.sha256(raw).hexdigest(),
            http_status=status,
        )

    def settled(self, number, response_id):
        ledger = self.ledger(number)
        campaign.claim_slot(*self.args(number, ledger))
        self.reserve(ledger, "call")
        campaign.check_slot_dispatch(*self.args(number, ledger), call_id="call")
        raw = json.dumps(
            {"id": response_id, "usage": {"input_tokens": 10, "output_tokens": 20}}
        ).encode()
        self.capture(number, "call", raw)
        settle_after_response(ledger, call_id="call", input_tokens=10, output_tokens=20)
        campaign.observe_slot_ledger(*self.args(number, ledger))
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
        self.reserve(ledger, "unknown")
        campaign.check_slot_dispatch(*self.args(1, ledger), call_id="unknown")
        self.reserve(ledger, "sibling", concurrent=True)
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
        self.reserve(ledger, "overrun")
        campaign.check_slot_dispatch(*self.args(1, ledger), call_id="overrun")
        self.reserve(ledger, "sibling", concurrent=True)
        campaign.check_slot_dispatch(*self.args(1, ledger), call_id="sibling")
        raw = json.dumps(
            {"id": "overrun", "usage": {"input_tokens": 10, "output_tokens": 33}}
        ).encode()
        self.capture(1, "overrun", raw)
        self.assertTrue(campaign.campaign_report(self.path, self.plan, self.digest)["stopped"])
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

    def test_capture_overrun_fences_before_settlement(self):
        ledger = self.ledger()
        campaign.claim_slot(*self.args(1, ledger))
        row = self.reserve(ledger, "overrun")
        campaign.check_slot_dispatch(*self.args(1, ledger), call_id="overrun")
        self.reserve(ledger, "sibling", concurrent=True)
        raw = json.dumps(
            {
                "id": "overrun",
                "usage": {
                    "input_tokens": row["input_token_bound"] + 1,
                    "output_tokens": 1,
                },
            }
        ).encode()
        self.capture(1, "overrun", raw)
        self.assertEqual(ledger["calls"][0]["status"], "reserved")
        self.assertTrue(campaign.campaign_report(self.path, self.plan, self.digest)["stopped"])
        with self.assertRaises(BudgetExceeded):
            campaign.check_slot_dispatch(*self.args(1, ledger), call_id="sibling")
        self.assertEqual(ledger["calls"][1]["status"], "reserved")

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
        for i in (1, 2):
            ledger, receipts = self.settled(i, f"response-{i}")
            result = campaign.reconcile_slot(*self.args(i, ledger), receipts)
            self.assertEqual(result["reported_tokens"], 30)
        ledger = self.ledger(3)
        campaign.claim_slot(*self.args(3, ledger))
        proof = self.human_attestation()
        campaign.reconcile_human_review(
            *self.args(3, ledger),
            attestation_bytes=proof,
            expected_attestation_sha256=hashlib.sha256(proof).hexdigest(),
            review_bytes=b"independent review",
            expected_review_sha256=hashlib.sha256(b"independent review").hexdigest(),
            expected_reviewer_id="independent-human",
        )
        report = campaign.campaign_report(self.path, self.plan, self.digest)
        self.assertEqual(report["groups"]["treatment"]["reported_tokens"], 60)
        self.assertEqual(report["groups"]["review"]["reported_tokens"], 0)
        self.assertFalse(report["provider_invoice_verified"])

    def test_duplicate_receipt_across_slots_stops_campaign(self):
        a, proof = self.settled(1, "same")
        campaign.reconcile_slot(*self.args(1, a), proof)
        with self.assertRaises(BudgetExceeded):
            self.settled(2, "same")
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
        self.reserve(ledger, "call")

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
        self.reserve(ledger, "call")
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
        self.reserve(ledger, "actual")
        with self.assertRaises(BudgetExceeded):
            campaign.check_slot_dispatch(*self.args(1, ledger), call_id="different")
        self.assertTrue(campaign.campaign_report(self.path, self.plan, self.digest)["stopped"])

    def human_attestation(self, **updates):
        return json.dumps(
            {
                "version": "rq-human-review-zero-provider-v1",
                "slot_id": "3",
                "binding_sha256": "3" * 64,
                "reviewer_id": "independent-human",
                "review_sha256": hashlib.sha256(b"independent review").hexdigest(),
                "provider_calls": 0,
                "provider_input_tokens": 0,
                "provider_output_tokens": 0,
                "provider_cost_nanos": 0,
                **updates,
            }
        ).encode()

    def ready_review(self):
        for i in (1, 2):
            ledger, receipts = self.settled(i, f"response-{i}")
            campaign.reconcile_slot(*self.args(i, ledger), receipts)
        ledger = self.ledger(3)
        campaign.claim_slot(*self.args(3, ledger))
        return ledger

    def test_model_review_transport_denied(self):
        ledger = self.ready_review()
        self.reserve(ledger, "review")
        with self.assertRaises(BudgetExceeded):
            campaign.check_slot_dispatch(*self.args(3, ledger), call_id="review")
        self.assertTrue(campaign.campaign_report(self.path, self.plan, self.digest)["stopped"])

    def test_unknown_review_cannot_be_counted_zero(self):
        ledger = self.ready_review()
        proof = self.human_attestation(provider_calls=1)
        with self.assertRaises(BudgetExceeded):
            campaign.reconcile_human_review(
                *self.args(3, ledger),
                attestation_bytes=proof,
                expected_attestation_sha256=hashlib.sha256(proof).hexdigest(),
                review_bytes=b"independent review",
                expected_review_sha256=hashlib.sha256(b"independent review").hexdigest(),
                expected_reviewer_id="independent-human",
            )
        report = campaign.campaign_report(self.path, self.plan, self.digest)
        self.assertIsNone(report["groups"]["review"]["reported_tokens"])
        self.assertTrue(report["stopped"])

    def test_first_observed_settlement_must_match_captured_usage(self):
        ledger = self.ledger()
        campaign.claim_slot(*self.args(1, ledger))
        self.reserve(ledger, "first")
        campaign.check_slot_dispatch(*self.args(1, ledger), call_id="first")
        raw = json.dumps(
            {"id": "response", "usage": {"input_tokens": 10, "output_tokens": 20}}
        ).encode()
        self.capture(1, "first", raw)
        settle_after_response(ledger, call_id="first", input_tokens=1, output_tokens=1)
        with self.assertRaises(BudgetExceeded):
            campaign.observe_slot_ledger(*self.args(1, ledger))
        self.assertTrue(campaign.campaign_report(self.path, self.plan, self.digest)["stopped"])

    def test_prior_settled_row_cannot_be_reduced(self):
        ledger, _ = self.settled(1, "original")
        row = ledger["calls"][0]
        row.update(input_tokens=1, output_tokens=1, cost_bound_usd=0.000003)
        self.reserve(ledger, "new")
        with self.assertRaises(BudgetExceeded):
            campaign.check_slot_dispatch(*self.args(1, ledger), call_id="new")
        self.assertTrue(campaign.campaign_report(self.path, self.plan, self.digest)["stopped"])

    def test_reservation_hash_mutation_denied(self):
        ledger = self.ledger()
        campaign.claim_slot(*self.args(1, ledger))
        row = self.reserve(ledger, "first")
        campaign.check_slot_dispatch(*self.args(1, ledger), call_id="first")
        row["request_body_sha256"] = "a" * 64
        self.reserve(ledger, "second", concurrent=True)
        with self.assertRaises(BudgetExceeded):
            campaign.check_slot_dispatch(*self.args(1, ledger), call_id="second")

    def test_receipt_replacement_denied(self):
        ledger, receipts = self.settled(1, "original")
        raw = json.dumps(
            {"id": "replacement", "usage": {"input_tokens": 10, "output_tokens": 20}}
        ).encode()
        receipts[0].update(raw=raw, sha256=hashlib.sha256(raw).hexdigest())
        with self.assertRaises(BudgetExceeded):
            campaign.reconcile_slot(*self.args(1, ledger), receipts)
        self.assertTrue(campaign.campaign_report(self.path, self.plan, self.digest)["stopped"])

    def test_capture_failure_stop_without_ledger(self):
        ledger = self.ledger()
        campaign.claim_slot(*self.args(1, ledger))
        self.reserve(ledger, "first")
        campaign.check_slot_dispatch(*self.args(1, ledger), call_id="first")
        campaign.stop_claim(self.path, self.plan, self.digest, "1", "1" * 64)
        self.reserve(ledger, "sibling", concurrent=True)
        with self.assertRaises(BudgetExceeded):
            campaign.check_slot_dispatch(*self.args(1, ledger), call_id="sibling")
        self.assertEqual(ledger["calls"][0]["status"], "reserved")

    def test_first_overrun_cannot_underreport_charge(self):
        ledger = self.ledger()
        campaign.claim_slot(*self.args(1, ledger))
        self.reserve(ledger, "overrun")
        campaign.check_slot_dispatch(*self.args(1, ledger), call_id="overrun")
        raw = json.dumps(
            {"id": "overrun", "usage": {"input_tokens": 10, "output_tokens": 33}}
        ).encode()
        self.capture(1, "overrun", raw)
        with self.assertRaises(BudgetExceeded):
            settle_after_response(ledger, call_id="overrun", input_tokens=10, output_tokens=33)
        ledger["calls"][0]["cost_bound_usd"] = 0.0
        with self.assertRaises(BudgetExceeded):
            campaign.observe_slot_ledger(*self.args(1, ledger))
        with self.assertRaises(BudgetExceeded):
            campaign.reconcile_slot(*self.args(1, ledger), [])
        report = campaign.campaign_report(self.path, self.plan, self.digest)
        self.assertTrue(report["stopped"])
        self.assertEqual(report["groups"]["treatment"]["active_slots"], 1)
        self.assertIsNone(report["groups"]["treatment"]["equivalent_cost_usd"])

    def test_captured_success_cannot_be_rejected(self):
        ledger = self.ledger()
        campaign.claim_slot(*self.args(1, ledger))
        self.reserve(ledger, "call")
        campaign.check_slot_dispatch(*self.args(1, ledger), call_id="call")
        raw = json.dumps(
            {"id": "success", "usage": {"input_tokens": 10, "output_tokens": 20}}
        ).encode()
        self.capture(1, "call", raw)
        settle_rejected(ledger, call_id="call")
        with self.assertRaises(BudgetExceeded):
            campaign.observe_slot_ledger(*self.args(1, ledger))
        with self.assertRaises(BudgetExceeded):
            campaign.reconcile_slot(*self.args(1, ledger), [])
        self.assertTrue(campaign.campaign_report(self.path, self.plan, self.digest)["stopped"])

    def test_public_reader_revalidates_without_writes(self):
        ledger, receipts = self.settled(1, "first")
        with self.assertRaises(BudgetExceeded):
            campaign.read_reconciled_slot(*self.args(1, ledger), receipts)
        result = campaign.reconcile_slot(*self.args(1, ledger), receipts)
        saved = self.path.read_bytes()
        self.assertEqual(campaign.read_reconciled_slot(*self.args(1, ledger), receipts), result)
        with self.assertRaises(BudgetExceeded):
            campaign.read_reconciled_slot(*self.args(1, ledger), [])
        ledger["calls"][0]["cost_bound_usd"] = 0.0
        with self.assertRaises(BudgetExceeded):
            campaign.read_reconciled_slot(*self.args(1, ledger), receipts)
        self.assertEqual(self.path.read_bytes(), saved)

    def test_public_reader_rejects_incomplete_terminal(self):
        ledger, _ = self.settled(1, "first")
        campaign.reconcile_slot(*self.args(1, ledger), [])
        saved = self.path.read_bytes()
        with self.assertRaises(BudgetExceeded):
            campaign.read_reconciled_slot(*self.args(1, ledger), [])
        self.assertEqual(self.path.read_bytes(), saved)

    def test_review_digest_must_match_independent_import(self):
        ledger = self.ready_review()
        proof = self.human_attestation()
        with self.assertRaises(BudgetExceeded):
            campaign.reconcile_human_review(
                *self.args(3, ledger),
                attestation_bytes=proof,
                expected_attestation_sha256=hashlib.sha256(proof).hexdigest(),
                review_bytes=b"substituted review",
                expected_review_sha256=hashlib.sha256(b"substituted review").hexdigest(),
                expected_reviewer_id="independent-human",
            )
        report = campaign.campaign_report(self.path, self.plan, self.digest)
        self.assertTrue(report["stopped"])
        self.assertIsNone(report["groups"]["review"]["reported_tokens"])

    def live_boundary_fixture(self, ledger):
        # This synthetic context exercises actual receipt/gate/observer ports,
        # never the authorized runner, provider, or a positive admission gate.
        from sigma import rq_bounded_admission as bounded

        directory = self.path.parent / "slot"
        directory.mkdir(mode=0o700)
        state = {
            "binding": {
                "slot_id": "1",
                "sha256": "1" * 64,
                "physical_slot_id": "physical",
            },
            "journal": self.path,
            "plan": self.plan,
            "plan_sha256": self.digest,
            "authorization_sha256": "a" * 64,
            "directory": directory,
            "receipts": [],
            "receipt_status": {},
            "capture_failed": False,
        }
        record = {
            bounded.KEY: {
                "slot_id": "physical",
                "live_binding_sha256": "1" * 64,
                "manifest_digest": "a" * 64,
            },
            "hard_budget_ledger": ledger,
        }
        campaign.claim_slot(*self.args(1, ledger))
        return state, record

    def test_live_ports_exact_bytes_and_terminal_reader(self):
        from sigma import rq_live_calibration as live

        ledger = self.ledger()
        state, record = self.live_boundary_fixture(ledger)
        raw = b' { "id": "wire", "usage": {"input_tokens": 10, "output_tokens": 20} }\n'
        with live._activate(state):
            self.reserve(ledger, "first")
            live.gate_live_dispatch(record, "first")
            live.capture_live_receipt("first", raw, 200)
            settle_after_response(ledger, call_id="first", input_tokens=10, output_tokens=20)
            live.observe_saved_live_budget(record)
        filename = hashlib.sha256(b"first").hexdigest()
        self.assertEqual((state["directory"] / (filename + ".response")).read_bytes(), raw)
        receipt = json.loads((state["directory"] / (filename + ".receipt.json")).read_bytes())
        self.assertEqual(receipt["sha256"], hashlib.sha256(raw).hexdigest())
        accounting = live._reconcile(state, ledger)
        self.assertEqual(accounting["reported_tokens"], 30)
        saved = self.path.read_bytes()
        self.assertEqual(
            campaign.read_reconciled_slot(*self.args(1, ledger), state["receipts"]), accounting
        )
        self.assertEqual(self.path.read_bytes(), saved)

    def test_live_capture_collision_fences_sibling_and_preserves_hold(self):
        from sigma import rq_bounded_admission as bounded
        from sigma import rq_live_calibration as live

        ledger = self.ledger()
        state, record = self.live_boundary_fixture(ledger)
        with live._activate(state):
            self.reserve(ledger, "first")
            live.gate_live_dispatch(record, "first")
            self.reserve(ledger, "sibling", concurrent=True)
            live.gate_live_dispatch(record, "sibling")
            filename = hashlib.sha256(b"first").hexdigest()
            collision = state["directory"] / (filename + ".response")
            collision.write_bytes(b"prior evidence")
            collision.chmod(0o600)
            with self.assertRaises(FileExistsError):
                live.capture_live_receipt("first", b"replacement", 200)
            self.assertTrue(state["capture_failed"])
            self.assertEqual(collision.read_bytes(), b"prior evidence")
            self.assertTrue(campaign.campaign_report(self.path, self.plan, self.digest)["stopped"])
            with self.assertRaises(bounded.BoundedDispatchDenied):
                live.gate_live_dispatch(record, "sibling")
            mark_unknown(ledger, call_id="first")
            live.observe_saved_live_budget(record)
        accounting = live._reconcile(state, ledger)
        self.assertEqual(accounting["unknown_or_reserved_calls"], 2)
        self.assertGreater(accounting["held_tokens"], 0)
        self.assertIsNone(accounting["reported_tokens"])
        self.assertEqual(ledger["calls"][1]["status"], "reserved")
        with self.assertRaises(BudgetExceeded):
            campaign.claim_slot(*self.args(2, self.ledger(2)))

    def test_live_observer_fences_mutated_settlement(self):
        from sigma import rq_bounded_admission as bounded
        from sigma import rq_live_calibration as live

        ledger = self.ledger()
        state, record = self.live_boundary_fixture(ledger)
        raw = b'{"id":"wire","usage":{"input_tokens":10,"output_tokens":20}}'
        with live._activate(state):
            self.reserve(ledger, "first")
            live.gate_live_dispatch(record, "first")
            live.capture_live_receipt("first", raw, 200)
            settle_after_response(ledger, call_id="first", input_tokens=10, output_tokens=20)
            live.observe_saved_live_budget(record)
            self.reserve(ledger, "sibling")
            ledger["calls"][0]["cost_bound_usd"] = 0.0
            with self.assertRaises(BudgetExceeded):
                live.observe_saved_live_budget(record)
            with self.assertRaises(bounded.BoundedDispatchDenied):
                live.gate_live_dispatch(record, "sibling")
        self.assertTrue(campaign.campaign_report(self.path, self.plan, self.digest)["stopped"])

    def test_public_human_review_reader_revalidates_exact_accounting(self):
        ledger = self.ready_review()
        proof = self.human_attestation()
        args = self.args(3, ledger)
        kwargs = {
            "attestation_bytes": proof,
            "expected_attestation_sha256": hashlib.sha256(proof).hexdigest(),
            "review_bytes": b"independent review",
            "expected_review_sha256": hashlib.sha256(b"independent review").hexdigest(),
            "expected_reviewer_id": "independent-human",
        }
        with self.assertRaises(BudgetExceeded):
            campaign.read_reconciled_human_review(*args, **kwargs)
        expected = campaign.reconcile_human_review(*args, **kwargs)
        before = self.path.read_bytes()
        self.assertEqual(campaign.read_reconciled_human_review(*args, **kwargs), expected)
        with self.assertRaises(BudgetExceeded):
            campaign.read_reconciled_human_review(
                *args, **{**kwargs, "expected_reviewer_id": "other"}
            )
        self.assertEqual(self.path.read_bytes(), before)
        state = json.loads(before)
        state["claims"]["3"]["accounting"]["held_tokens"] = 10
        self.path.write_text(json.dumps(state))
        changed = self.path.read_bytes()
        with self.assertRaises(BudgetExceeded):
            campaign.read_reconciled_human_review(*args, **kwargs)
        self.assertEqual(self.path.read_bytes(), changed)

    def test_review_output_cannot_be_reused_across_slots(self):
        self.path = self.path.parent / "two-reviews.json"
        self.slots.append({**self.slots[2], "slot_id": "4", "binding_sha256": "4" * 64})
        self.plan = campaign.freeze_campaign(
            self.slots,
            total_cost_nanos=4_000_000_000,
            total_calls=5,
            total_input=80000,
            total_output=160,
        )
        self.digest = self.plan["sha256"]
        campaign.initialize(self.path, self.plan, self.digest)
        ledger = self.ready_review()
        raw = b"independent review"
        digest = hashlib.sha256(raw).hexdigest()
        proof = self.human_attestation()
        campaign.reconcile_human_review(
            *self.args(3, ledger),
            attestation_bytes=proof,
            expected_attestation_sha256=hashlib.sha256(proof).hexdigest(),
            review_bytes=raw,
            expected_review_sha256=digest,
            expected_reviewer_id="independent-human",
        )
        second = self.ledger(4)
        campaign.claim_slot(*self.args(4, second))
        reattested = self.human_attestation(
            slot_id="4", binding_sha256="4" * 64, reviewer_id="another"
        )
        with self.assertRaises(BudgetExceeded):
            campaign.reconcile_human_review(
                *self.args(4, second),
                attestation_bytes=reattested,
                expected_attestation_sha256=hashlib.sha256(reattested).hexdigest(),
                review_bytes=raw,
                expected_review_sha256=digest,
                expected_reviewer_id="another",
            )
        report = campaign.campaign_report(self.path, self.plan, self.digest)
        self.assertTrue(report["stopped"])
        self.assertIsNone(report["groups"]["review"]["reported_tokens"])
        self.assertEqual(report["groups"]["review"]["closed_slots"], 1)

    def test_blocked_all_settled_is_not_review_eligible(self):
        ledger, receipts = self.settled(1, "first")
        ledger["blocked_reason"] = "Independent integrity fence"
        result = campaign.reconcile_slot(*self.args(1, ledger), receipts)
        self.assertEqual(result["known_tokens"], 30)
        before = self.path.read_bytes()
        with self.assertRaises(BudgetExceeded):
            campaign.read_reconciled_slot(*self.args(1, ledger), receipts)
        self.assertEqual(self.path.read_bytes(), before)
        with self.assertRaises(BudgetExceeded):
            campaign.claim_slot(*self.args(2, self.ledger(2)))

    def test_aggregate_known_unknown_and_unclosed_escrow(self):
        ledger = self.ledger()
        campaign.claim_slot(*self.args(1, ledger))
        self.reserve(ledger, "known")
        campaign.check_slot_dispatch(*self.args(1, ledger), call_id="known")
        self.reserve(ledger, "unknown", concurrent=True)
        campaign.check_slot_dispatch(*self.args(1, ledger), call_id="unknown")
        raw = b'{"id":"known","usage":{"input_tokens":10,"output_tokens":20}}'
        self.capture(1, "known", raw)
        settle_after_response(ledger, call_id="known", input_tokens=10, output_tokens=20)
        campaign.observe_slot_ledger(*self.args(1, ledger))
        held = ledger["calls"][1]["cost_bound_usd"]
        held_tokens = (
            ledger["calls"][1]["input_token_bound"] + ledger["calls"][1]["output_token_reservation"]
        )
        mark_unknown(ledger, call_id="unknown")
        campaign.observe_slot_ledger(*self.args(1, ledger))
        campaign.reconcile_slot(
            *self.args(1, ledger),
            [{"call_id": "known", "raw": raw, "sha256": hashlib.sha256(raw).hexdigest()}],
        )
        report = campaign.campaign_report(self.path, self.plan, self.digest)
        treatment = report["groups"]["treatment"]
        self.assertEqual(treatment["known_tokens"], 30)
        self.assertEqual(treatment["known_equivalent_cost_usd"], 0.00005)
        self.assertEqual(treatment["held_tokens"], held_tokens)
        self.assertEqual(treatment["held_equivalent_cost_usd"], round(held, 9))
        self.assertEqual(treatment["unclosed_allocated_cost_nanos"], 1_000_000_000)
        self.assertEqual(report["groups"]["review"]["unclosed_allocated_cost_nanos"], 1_000_000_000)
        self.assertIsNone(treatment["equivalent_cost_usd"])
        self.assertIsNone(report["groups"]["review"]["equivalent_cost_usd"])
        self.assertTrue(report["stopped"])

    def test_unsettled_captured_overrun_retains_larger_liability(self):
        ledger = self.ledger()
        campaign.claim_slot(*self.args(1, ledger))
        self.reserve(ledger, "overrun")
        campaign.check_slot_dispatch(*self.args(1, ledger), call_id="overrun")
        row = ledger["calls"][0]
        inp = row["input_token_bound"] + 10
        out = row["output_token_reservation"] + 2
        raw = json.dumps(
            {"id": "overrun", "usage": {"input_tokens": inp, "output_tokens": out}}
        ).encode()
        self.capture(1, "overrun", raw)
        mark_unknown(ledger, call_id="overrun")
        result = campaign.reconcile_slot(*self.args(1, ledger), [])
        self.assertEqual(result["known_tokens"], 0)
        self.assertEqual(result["held_tokens"], inp + out)
        self.assertTrue(result["budget_exceeded"])
        self.assertEqual(
            result["held_equivalent_cost_usd"], round((inp + 2 * out) / 1_000_000, 9)
        )
        self.assertIsNone(result["reported_tokens"])
        self.assertTrue(campaign.campaign_report(self.path, self.plan, self.digest)["stopped"])

    def test_unknown_even_without_blocked_reason_fences_campaign(self):
        ledger = self.ledger()
        campaign.claim_slot(*self.args(1, ledger))
        self.reserve(ledger, "unknown")
        campaign.check_slot_dispatch(*self.args(1, ledger), call_id="unknown")
        self.reserve(ledger, "sibling", concurrent=True)
        mark_unknown(ledger, call_id="unknown")
        ledger["blocked_reason"] = None
        campaign.observe_slot_ledger(*self.args(1, ledger))
        self.assertTrue(campaign.campaign_report(self.path, self.plan, self.digest)["stopped"])
        with self.assertRaises(BudgetExceeded):
            campaign.check_slot_dispatch(*self.args(1, ledger), call_id="sibling")

    def test_binding_and_ledger_drift(self):
        ledger = self.ledger()
        ledger["total_output_token_limit"] = 33
        with self.assertRaises(BudgetExceeded):
            campaign.claim_slot(*self.args(1, ledger))


if __name__ == "__main__":
    unittest.main()
