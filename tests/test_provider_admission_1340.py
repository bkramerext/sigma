"""Deterministic B4 ledger tests using a temporary SQLite database.

Requires landed B1 adapter and B4 tariff helper. No live credentials or calls.
"""

import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from dataclasses import asdict, replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sigma import cloud_research
from sigma.inference_adapter import (
    AttemptReceipt,
    InferenceBinding,
    UsageObservation,
    WireAdmission,
)
from sigma.provider_accounting import (
    CandidateTariff,
    CandidateTariffs,
    Tariff,
    maximum_liability,
    ordinary_vertex_settlement_tariff,
    receipt_usage_cost,
    settlement_cache_tokens,
)
from sigma.provider_admission import (
    AdmissionPolicy,
    _binding_json,
    _digest,
    _read_tariff,
    _receipt_digest,
    _receipt_from_row,
    _units,
    finish_intent,
    historical_binding,
    reconcile_short_gemini_terminal,
    reserve_intent,
)


class AdmissionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "ledger.sqlite"
        self.workspace = SimpleNamespace(workspace_id="workspace", verified_subject="owner")
        with self.transaction() as db:
            db.execute(
                "CREATE TABLE jobs (session_id TEXT PRIMARY KEY, workspace_id TEXT, "
                "project_id TEXT,status TEXT,process_epoch TEXT,"
                "project_relpath TEXT NOT NULL DEFAULT '',job_kind TEXT NOT NULL DEFAULT 'research')"
            )
            db.execute(
                "CREATE TABLE calls (call_id TEXT PRIMARY KEY,session_id TEXT,workspace_id TEXT,"
                "amount_usd REAL,status TEXT,token_reservation INTEGER,input_tokens INTEGER,"
                "output_tokens INTEGER,created_at TEXT,updated_at TEXT,"
                "maximum_liability_usd REAL,global_cap_exempt INTEGER)"
            )
            db.execute(
                "CREATE TABLE allowance_windows (workspace_id TEXT PRIMARY KEY,reset_at TEXT)"
            )
            db.execute(
                "INSERT INTO jobs(session_id,workspace_id,project_id,status,process_epoch) "
                "VALUES ('job','workspace','project','running',?)",
                (cloud_research._PROCESS_EPOCH,),
            )
        mocks = {
            "_transaction": self.transaction,
            "_ledger_workspace": lambda: self.workspace,
            "_admin_has_unlimited_spend": lambda: False,
            "_local_default_admin_global_exempt": lambda: False,
            "_positive_int": lambda *_: 10000,
            "_spend_ceiling_decimal": lambda: Decimal(10),
            "_effective_user_spend_ceiling_decimal": lambda: Decimal(10),
            "_global_window_start": lambda: None,
        }
        for key, value in mocks.items():
            mock = patch.object(cloud_research, key, value)
            mock.start()
            self.addCleanup(mock.stop)
        self.tariff = Tariff("fixture", Decimal(2), Decimal(10), Decimal(1), Decimal(10))
        self.policy = AdmissionPolicy(
            "job",
            "workspace",
            100,
            50,
            10,
            1000,
            Decimal(10),
            self.tariff,
            True,
            session_generation="session",
        )
        self.binding = InferenceBinding(
            owner="owner",
            project="project",
            operation_id="operation",
            attempt_id="attempt",
            connection_id="connection",
            family="vertex",
            kind="gemini",
            funding="google_project",
            inference_principal="account",
            billing_project="billing",
            location="global",
            authorization_generation="generation",
            model="model",
            effort="high",
        )

    def test_cumulative_input_serializes_claims_and_retains_unknown_hold(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        policy = replace(self.policy, cumulative_input_limit=150)
        bindings = (self.binding, replace(self.binding, attempt_id="competing"))
        barrier = Barrier(2)

        def claim(binding):
            barrier.wait(timeout=5)
            try:
                reserve_intent(self.wire(binding), binding.attempt_id, policy)
            except cloud_research.CloudResearchUnavailable as exc:
                self.assertIn("cumulative input cap", str(exc))
                return None
            return binding

        with ThreadPoolExecutor(max_workers=2) as pool:
            winners = [binding for binding in pool.map(claim, bindings) if binding is not None]
        self.assertEqual(len(winners), 1)
        winner = winners[0]
        loser = next(binding for binding in bindings if binding != winner)
        finish_intent(winner, AttemptReceipt("unknown"), winner.attempt_id)
        with self.assertRaisesRegex(
            cloud_research.CloudResearchUnavailable, "cumulative input cap"
        ):
            reserve_intent(self.wire(loser), loser.attempt_id, policy)

        # Each attempt reopens the database; omitting or changing a saved cap fails.
        for new_limit in (None, 151):
            with self.assertRaisesRegex(
                cloud_research.CloudResearchUnavailable, "explicit reconciliation"
            ):
                reserve_intent(
                    self.wire(loser),
                    loser.attempt_id,
                    replace(policy, cumulative_input_limit=new_limit),
                )
        finish_intent(
            winner,
            AttemptReceipt("terminal", UsageObservation(40, 20, 0, 0), 200),
            winner.attempt_id,
        )
        reserve_intent(self.wire(loser), loser.attempt_id, policy)
        self.assertEqual(self.rows(loser.attempt_id)[0]["state"], "intent")

    def test_reopened_input_cap_and_conflicting_receipt(self):
        from sigma.provider_ordinary_budget import _saved_input_cap

        policy = replace(self.policy, cumulative_input_limit=180)
        reserve_intent(self.wire(), "claim", policy)
        receipt = AttemptReceipt("terminal", UsageObservation(40, 20, 0, 0), 200)
        finish_intent(self.binding, receipt, "claim")
        with self.transaction() as db:
            saved_limit = _saved_input_cap(db, "workspace", "job")
            self.assertIsNone(_saved_input_cap(db, "other-workspace", "job"))
        self.assertEqual(saved_limit, 180)
        finish_intent(self.binding, replace(receipt, usage=UsageObservation(41, 20, 0, 0)), "claim")
        second = replace(self.binding, attempt_id="second")
        with self.assertRaisesRegex(cloud_research.CloudResearchUnavailable, "receipt conflict"):
            reserve_intent(
                self.wire(second), "second", replace(policy, cumulative_input_limit=saved_limit)
            )
        self.assertEqual(self.rows()[0]["conflict"], 1)

    def test_cumulative_input_rejects_corrupt_terminal_evidence(self):
        policy = replace(self.policy, cumulative_input_limit=150)
        reserve_intent(self.wire(), "claim", policy)
        finish_intent(
            self.binding, AttemptReceipt("terminal", UsageObservation(40, 20, 0, 0), 200), "claim"
        )
        second = replace(self.binding, attempt_id="second")
        # Even matching stale digest columns cannot release input capacity.
        with self.transaction() as db:
            db.execute("UPDATE provider_receipt_evidence_v1 SET digest='bad'")
            db.execute("UPDATE provider_attempts_v1 SET receipt_digest='bad'")
        with self.assertRaisesRegex(cloud_research.CloudResearchUnavailable, "verified input"):
            reserve_intent(self.wire(second), "second", policy)
        # The original raw counts, charge, and liability remain recorded.
        self.assertEqual(self.rows()[0]["observed_input"], 40)

    def test_cumulative_input_rejects_changed_counts_and_missing_evidence(self):
        policy = replace(self.policy, cumulative_input_limit=150)
        reserve_intent(self.wire(), "claim", policy)
        finish_intent(
            self.binding, AttemptReceipt("terminal", UsageObservation(40, 20, 0, 0), 200), "claim"
        )
        second = replace(self.binding, attempt_id="second")
        with self.transaction() as db:
            db.execute("UPDATE provider_receipt_evidence_v1 SET input_tokens=30")
            db.execute("UPDATE provider_attempts_v1 SET observed_input=30,token_hold=50")
            db.execute("UPDATE calls SET input_tokens=30,token_reservation=50")
        with self.assertRaisesRegex(cloud_research.CloudResearchUnavailable, "verified input"):
            reserve_intent(self.wire(second), "second", policy)
        with self.transaction() as db:
            db.execute("UPDATE provider_receipt_evidence_v1 SET invalid=1")
        with self.assertRaisesRegex(cloud_research.CloudResearchUnavailable, "verified input"):
            reserve_intent(self.wire(second), "second", policy)
        with self.transaction() as db:
            db.execute("DELETE FROM provider_receipt_evidence_v1")
        with self.assertRaisesRegex(cloud_research.CloudResearchUnavailable, "verified input"):
            reserve_intent(self.wire(second), "second", policy)

    def test_cumulative_input_rejects_retroactive_caps(self):
        reserve_intent(self.wire(), "original", self.policy)
        second = replace(self.binding, attempt_id="second")
        with self.assertRaisesRegex(cloud_research.CloudResearchUnavailable, "no verified"):
            reserve_intent(
                self.wire(second), "second", replace(self.policy, cumulative_input_limit=200)
            )

    def test_legacy_binding_digest_and_explicit_sponsor_mode(self):
        legacy = asdict(self.binding)
        self.assertIsNone(legacy.pop("openai_mode"))
        self.assertEqual(legacy.pop("reasoning_mode"), "standard")
        self.assertEqual(legacy.pop("candidate_models", ()), ())
        self.assertIsNone(legacy.pop("default_candidate_model", None))
        expected = json.dumps(legacy, sort_keys=True, separators=(",", ":"))
        self.assertEqual(_binding_json(self.binding), expected)
        self.assertEqual(_digest(self.binding), hashlib.sha256(expected.encode()).hexdigest())
        self.assertEqual(InferenceBinding(**json.loads(expected)), self.binding)
        sponsored = replace(
            self.binding,
            family="openai",
            kind="chatgpt_sponsored",
            funding="sponsored",
            billing_project=None,
            location=None,
            openai_mode="chatgpt",
        )
        encoded = _binding_json(sponsored)
        self.assertEqual(json.loads(encoded)["openai_mode"], "chatgpt")
        self.assertEqual(InferenceBinding(**json.loads(encoded)), sponsored)
        self.assertNotEqual(_digest(sponsored), _digest(replace(sponsored, openai_mode="api_key")))
        self.assertNotEqual(_digest(sponsored), _digest(replace(sponsored, openai_mode=None)))

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def wire(self, binding=None):
        body = b"fixture"
        return WireAdmission(
            binding or self.binding, hashlib.sha256(body).hexdigest(), len(body), 50, body
        )

    def rows(self, attempt="attempt"):
        with self.transaction() as db:
            detail = db.execute(
                "SELECT * FROM provider_attempts_v1 WHERE attempt_id=?", (attempt,)
            ).fetchone()
            projection = db.execute("SELECT * FROM calls WHERE call_id=?", (attempt,)).fetchone()
            assert detail is not None and projection is not None
            return dict(detail), dict(projection)

    def test_legacy_receipt_migration_preserves_canonical_digest(self):
        reserve_intent(self.wire(), "claim", self.policy)
        receipt = AttemptReceipt("terminal", UsageObservation(40, 20, 0, 0), 200)
        legacy = asdict(receipt)
        self.assertIsNone(legacy.pop("observed_effective_mode"))
        self.assertIsNone(legacy.pop("observed_served_model", None))
        self.assertIsNone(legacy.pop("observed_served_effort", None))
        self.assertIsNone(legacy["usage"].pop("cache_write_input_tokens", None))
        expected = hashlib.sha256(
            json.dumps(legacy, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        finish_intent(self.binding, receipt, "claim")
        with self.transaction() as db:
            db.execute(
                "ALTER TABLE provider_receipt_evidence_v1 DROP COLUMN observed_effective_mode"
            )
            raw = db.execute("SELECT * FROM provider_receipt_evidence_v1").fetchone()
            self.assertEqual(_receipt_from_row(raw), receipt)
            self.assertEqual(raw["digest"], expected)
        finish_intent(self.binding, receipt, "claim")
        with self.transaction() as db:
            raw = db.execute("SELECT * FROM provider_receipt_evidence_v1").fetchone()
            self.assertIsNone(raw["observed_effective_mode"])
            self.assertEqual(_receipt_digest(_receipt_from_row(raw)), expected)
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM provider_receipt_evidence_v1").fetchone()[0], 1
            )
        self.assertEqual(self.rows()[0]["conflict"], 0)

    def test_pro_receipt_reopens_and_conflicts_with_same_usage_without_attestation(self):
        binding = replace(
            self.binding,
            family="openai",
            kind="chatgpt_sponsored",
            funding="sponsored",
            billing_project=None,
            location=None,
            model="gpt-6.1-sol",
            openai_mode="api_key",
            reasoning_mode="pro",
        )
        reserve_intent(self.wire(binding), "claim", self.policy)
        missing = AttemptReceipt("terminal", UsageObservation(40, 20, 0, 0), 200)
        confirmed = replace(missing, observed_effective_mode="pro")
        finish_intent(binding, confirmed, "loser")
        self.assertEqual(self.rows()[0]["state"], "intent")
        finish_intent(binding, confirmed, "claim")
        before, projected = self.rows()
        self.assertEqual(before["state"], "settled")
        self.assertEqual(before["conflict"], 0)
        self.assertEqual(before["receipt_digest"], _receipt_digest(confirmed))
        self.assertNotEqual(_receipt_digest(confirmed), _receipt_digest(missing))
        with self.transaction() as db:
            raw = db.execute("SELECT * FROM provider_receipt_evidence_v1").fetchone()
            self.assertEqual(raw["observed_effective_mode"], "pro")
            self.assertEqual(_receipt_from_row(raw), confirmed)
            self.assertEqual(_receipt_digest(_receipt_from_row(raw)), before["receipt_digest"])
        finish_intent(binding, confirmed, "claim")
        self.assertEqual(self.rows(), (before, projected))
        finish_intent(binding, missing, "claim")
        after, projection = self.rows()
        self.assertEqual(after["conflict"], 1)
        self.assertEqual(after["receipt_digest"], before["receipt_digest"])
        self.assertEqual(after["charged_units"], before["charged_units"])
        self.assertEqual(projection, projected)
        with self.transaction() as db:
            modes = db.execute(
                "SELECT observed_effective_mode FROM provider_receipt_evidence_v1 "
                "ORDER BY observed_effective_mode"
            ).fetchall()
            self.assertEqual([row[0] for row in modes], [None, "pro"])

    def test_pro_missing_attestation_settles_usage_without_manufacturing_mode(self):
        binding = replace(
            self.binding,
            family="openai",
            kind="chatgpt_sponsored",
            funding="sponsored",
            billing_project=None,
            location=None,
            model="gpt-6.1-sol",
            openai_mode="api_key",
            reasoning_mode="pro",
        )
        reserve_intent(self.wire(binding), "claim", self.policy)
        missing = AttemptReceipt("terminal", UsageObservation(40, 20, 0, 0), 200)
        finish_intent(binding, missing, "claim")
        self.assertEqual(self.rows()[0]["state"], "settled")
        with self.transaction() as db:
            raw = db.execute("SELECT * FROM provider_receipt_evidence_v1").fetchone()
            self.assertIsNone(raw["observed_effective_mode"])
            self.assertEqual(_receipt_from_row(raw), missing)
        finish_intent(binding, replace(missing, observed_effective_mode="pro"), "claim")
        self.assertEqual(self.rows()[0]["conflict"], 1)
        with self.assertRaises(cloud_research.CloudResearchUnavailable):
            reserve_intent(self.wire(binding), "second", self.policy)

    @unittest.skipUnless(
        "observed_served_model" in AttemptReceipt.__dataclass_fields__,
        "Cyan's agreed gateway receipt fields integrate with this isolated Blue patch",
    )
    def test_gateway_terminal_settlement_reopens_exact_receipt_and_legacy_stays_unchanged(self):
        binding = replace(
            self.binding,
            family="gateway",
            kind="gateway",
            funding="api_key",
            billing_project=None,
            location=None,
            model="vendor/a",
            effort="medium",
        )
        tariff = Tariff(
            "gateway-v1",
            Decimal(4),
            Decimal(10),
            Decimal(1),
            Decimal(12),
            cache_write_input_rate=Decimal(6),
        )
        policy = replace(self.policy, tariff=tariff)
        reserve_intent(self.wire(binding), "gateway-claim", policy)
        receipt = AttemptReceipt(
            "terminal",
            UsageObservation(40, 20, 10, 8, False, 5),
            200,
            observed_served_model="vendor/a",
            observed_served_effort="medium",
        )
        finish_intent(binding, receipt, "gateway-claim")
        saved, projection = self.rows()
        self.assertEqual(saved["state"], "settled")
        self.assertEqual(saved["conflict"], 0)
        self.assertEqual(projection["status"], "usage_estimated")
        self.assertEqual(saved["receipt_digest"], _receipt_digest(receipt))
        with self.transaction() as db:
            raw = db.execute(
                "SELECT r.*,g.cache_write_input_tokens,g.observed_served_model,g.observed_served_effort "
                "FROM provider_receipt_evidence_v1 r "
                "LEFT JOIN provider_receipt_gateway_evidence_v1 g "
                "ON g.attempt_id=r.attempt_id AND g.digest=r.digest "
                "WHERE r.attempt_id=?",
                (binding.attempt_id,),
            ).fetchone()
            self.assertEqual(_receipt_from_row(raw), receipt)
            self.assertEqual(raw["cache_write_input_tokens"], 5)
            self.assertEqual(raw["observed_served_model"], "vendor/a")
        finish_intent(binding, receipt, "gateway-claim")
        self.assertEqual(self.rows(), (saved, projection))
        wrong = replace(receipt, observed_served_model="vendor/b")
        finish_intent(binding, wrong, "gateway-claim")
        self.assertEqual(self.rows()[0]["conflict"], 1)
        self.assertEqual(self.rows()[0]["charged_units"], saved["charged_units"])

    def _original_job_marker(self):
        from sigma.provider_job_lifecycle import FundedResearchJobs

        with self.transaction() as db:
            db.execute("ALTER TABLE jobs ADD COLUMN idempotency_key TEXT")
            db.execute("ALTER TABLE jobs ADD COLUMN session_slot INTEGER")
            db.execute(
                "UPDATE jobs SET project_relpath='locator',idempotency_key='key',session_slot=1"
            )
            FundedResearchJobs._schema(db)
            db.execute(
                "INSERT INTO admitted_research_jobs_v1 VALUES "
                "('job','owner','workspace','project','locator','key')"
            )

    def _original_proof(self):
        from sigma.provider_settlement_proof import read_original_run_attempts

        with patch.object(cloud_research, "_database", return_value=self.path):
            return read_original_run_attempts(
                project_id="project", session_id="job", idempotency_key="key"
            )

    def test_gateway_original_run_reopens_exact_candidate_receipt(self):
        self._original_job_marker()
        binding = replace(
            self.binding,
            operation_id="job",
            family="gateway",
            kind="gateway",
            funding="api_key",
            billing_project=None,
            location=None,
            model="gateway-auto",
            candidate_models=("vendor/a", "vendor/b"),
            default_candidate_model="vendor/a",
        )
        standard = Tariff(
            "a", Decimal(2), Decimal(10), Decimal(1), Decimal(10), cache_write_input_rate=Decimal(3)
        )
        premium = Tariff(
            "b",
            Decimal(8),
            Decimal(30),
            Decimal(3),
            Decimal(30),
            cache_write_input_rate=Decimal(11),
        )
        candidates = CandidateTariffs(
            "frozen-v1",
            (
                CandidateTariff("vendor/a", "medium", standard),
                CandidateTariff("vendor/b", "high", premium),
            ),
        )
        reserve_intent(self.wire(binding), "claim", replace(self.policy, tariff=candidates))
        receipt = AttemptReceipt(
            "terminal",
            UsageObservation(40, 20, 5, 5, False, 2),
            200,
            observed_served_model="vendor/b",
            observed_served_effort="high",
        )
        finish_intent(binding, receipt, "claim")
        self.assertIsNone(receipt_usage_cost(standard, binding, receipt))
        with self.transaction() as db:
            db.execute("UPDATE jobs SET status='paused'")
        original_rows = self.rows()
        run = self._original_proof()
        assert run is not None
        self.assertTrue(run.clean)
        self.assertEqual(len(run.attempts), 1)
        proof = run.attempts[0].settlement
        assert proof is not None
        self.assertEqual(proof.model, binding.model)
        self.assertEqual(proof.observed_served_model, "vendor/b")
        self.assertEqual(proof.observed_served_effort, "high")
        self.assertEqual(proof.usage, receipt.usage)
        self.assertEqual(proof.receipt_digest, _receipt_digest(receipt))
        self.assertEqual(proof.charged_units, original_rows[0]["charged_units"])
        self.assertEqual(self.rows(), original_rows)

        # Any mismatch must prevent a clean historical run, even if the
        # legacy receipt and its ledger charged amount remain untouched.
        for field, changed, restored in (
            ("cache_write_input_tokens", 3, 2),
            ("observed_served_model", "vendor/a", "vendor/b"),
            ("observed_served_effort", "medium", "high"),
            ("digest", "unrelated", _receipt_digest(receipt)),
        ):
            with self.subTest(field=field):
                with self.transaction() as db:
                    db.execute(
                        f"UPDATE provider_receipt_gateway_evidence_v1 SET {field}=?", (changed,)
                    )
                invalid = self._original_proof()
                assert invalid is not None
                self.assertFalse(invalid.clean)
                self.assertEqual(invalid.attempts[0].state, "unverified")
                with self.transaction() as db:
                    db.execute(
                        f"UPDATE provider_receipt_gateway_evidence_v1 SET {field}=?", (restored,)
                    )
        with self.transaction() as db:
            db.execute("DELETE FROM provider_receipt_gateway_evidence_v1")
        invalid = self._original_proof()
        assert invalid is not None
        self.assertFalse(invalid.clean)
        self.assertEqual(invalid.attempts[0].state, "unverified")
        self.assertEqual(self.rows(), original_rows)

    def test_original_legacy_run_does_not_require_gateway_sidecar(self):
        self._original_job_marker()
        binding = replace(self.binding, operation_id="job")
        reserve_intent(self.wire(binding), "claim", self.policy)
        receipt = AttemptReceipt("terminal", UsageObservation(40, 20, 0, 0), 200)
        finish_intent(binding, receipt, "claim")
        with self.transaction() as db:
            db.execute("UPDATE jobs SET status='paused'")
            db.execute("DROP TABLE provider_receipt_gateway_evidence_v1")
        run = self._original_proof()
        assert run is not None
        self.assertTrue(run.clean)
        proof = run.attempts[0].settlement
        assert proof is not None
        self.assertEqual(proof.usage, receipt.usage)
        self.assertIsNone(proof.observed_served_model)
        self.assertEqual(proof.receipt_digest, _receipt_digest(receipt))

    @unittest.skipUnless(
        "observed_served_model" in AttemptReceipt.__dataclass_fields__,
        "Cyan's agreed gateway receipt fields integrate with this isolated Blue patch",
    )
    def test_candidate_maximum_hold_unknown_and_late_actual_model(self):
        binding = replace(
            self.binding,
            family="gateway",
            kind="gateway",
            funding="api_key",
            billing_project=None,
            location=None,
            model="gateway-auto",
            candidate_models=("vendor/a", "vendor/b"),
            default_candidate_model="vendor/a",
        )
        standard = Tariff(
            "a", Decimal(2), Decimal(10), Decimal(1), Decimal(10), cache_write_input_rate=Decimal(3)
        )
        expensive = Tariff(
            "b",
            Decimal(8),
            Decimal(30),
            Decimal(3),
            Decimal(30),
            cache_write_input_rate=Decimal(11),
        )
        candidates = CandidateTariffs(
            "frozen-v1",
            (
                CandidateTariff("vendor/a", "medium", standard),
                CandidateTariff("vendor/b", "high", expensive),
            ),
        )
        policy = replace(self.policy, tariff=candidates)
        reserve_intent(self.wire(binding), "claim", policy)
        before, _ = self.rows()
        self.assertEqual(
            before["held_units"],
            _units(maximum_liability(candidates, policy.input_bound, policy.output_bound)),
        )
        self.assertEqual(_read_tariff(before["tariff"]), candidates)
        unknown = AttemptReceipt(
            "terminal",
            UsageObservation(40, 20, 5, 5, False, 2),
            200,
        )
        finish_intent(binding, unknown, "claim")
        self.assertEqual(self.rows()[0]["state"], "unknown")
        self.assertEqual(self.rows()[0]["charged_units"], None)
        served = replace(unknown, observed_served_model="vendor/b", observed_served_effort="high")
        finish_intent(binding, served, "claim")
        self.assertEqual(self.rows()[0]["state"], "settled")
        self.assertEqual(self.rows()[0]["conflict"], 0)
        self.assertEqual(
            self.rows()[0]["charged_units"],
            _units(Decimal("0.000901")),
        )

    @unittest.skipUnless(
        "observed_served_model" in AttemptReceipt.__dataclass_fields__,
        "Cyan's agreed gateway receipt fields integrate with this isolated Blue patch",
    )
    def test_gateway_invalid_cache_or_unreviewed_candidate_never_settles(self):
        binding = replace(
            self.binding,
            family="gateway",
            kind="gateway",
            funding="api_key",
            billing_project=None,
            location=None,
            model="vendor/a",
        )
        tariff = Tariff(
            "gateway-v1",
            Decimal(4),
            Decimal(10),
            Decimal(1),
            Decimal(12),
            cache_write_input_rate=Decimal(6),
        )
        policy = replace(self.policy, tariff=tariff)
        reserve_intent(self.wire(binding), "claim", policy)
        invalid = AttemptReceipt(
            "terminal",
            UsageObservation(40, 20, 38, 10, False, 5),
            200,
            observed_served_model="vendor/a",
        )
        finish_intent(binding, invalid, "claim")
        self.assertEqual(self.rows()[0]["state"], "unknown")
        self.assertIsNone(self.rows()[0]["charged_units"])

    def test_claim_fence_and_monotonic_receipt(self):
        reserve_intent(self.wire(), "winning", self.policy)
        before, projection = self.rows()
        self.assertEqual(before["state"], "intent")
        self.assertEqual(projection["amount_usd"], 0)
        self.assertGreater(before["held_units"], 0)
        with self.assertRaises(cloud_research.CloudResearchUnavailable):
            reserve_intent(self.wire(), "competing", self.policy)
        receipt = AttemptReceipt("terminal", UsageObservation(40, 20, 0, 10), 200)
        finish_intent(self.binding, receipt, "competing")
        self.assertEqual(self.rows()[0], before)
        for mutator in (
            cloud_research.mark_call_not_dispatched,
            cloud_research.mark_call_provider_rejected,
            cloud_research.mark_call_unknown,
        ):
            with (
                patch.object(cloud_research, "_workspace_id", return_value="workspace"),
                self.assertRaises(cloud_research.CloudResearchUnavailable),
            ):
                mutator("job", "attempt")
        self.assertEqual(self.rows()[0], before)
        finish_intent(self.binding, AttemptReceipt("unknown"), "winning")
        unknown, projected = self.rows()
        self.assertEqual(unknown["state"], "unknown")
        self.assertEqual(unknown["held_units"], before["held_units"])
        self.assertEqual(projected["token_reservation"], 150)
        finish_intent(self.binding, receipt, "winning")
        settled, projected = self.rows()
        self.assertEqual(settled["state"], "settled")
        self.assertEqual(projected["token_reservation"], 60)
        self.assertEqual(projected["amount_usd"], 0)
        finish_intent(self.binding, AttemptReceipt("unknown"), "winning")
        finish_intent(self.binding, receipt, "winning")
        self.assertEqual(self.rows()[0], settled)

    def test_short_gemini_terminal_settlement_preserves_raw_omission(self):
        binding = replace(self.binding, model="gemini-3.7-flash")
        policy = replace(self.policy, input_bound=200)
        reserve_intent(self.wire(binding), "claim", policy)
        receipt = AttemptReceipt("terminal", UsageObservation(119, 30, None, 28), 200)
        # Reproduce the historical hold, then reconcile the same receipt without
        # another physical dispatch or a fabricated provider count.
        with patch("sigma.provider_admission.receipt_usage_cost", return_value=None):
            finish_intent(binding, receipt, "claim")
        self.assertEqual(self.rows()[0]["state"], "unknown")
        self.assertTrue(reconcile_short_gemini_terminal(binding.operation_id))
        settled, projected = self.rows()
        self.assertEqual(settled["state"], "settled")
        self.assertEqual(projected["token_reservation"], 149)
        self.assertEqual(
            settled["charged_units"],
            cloud_research._money_units(Decimal("0.000538"), upward=True),
        )
        self.assertTrue(reconcile_short_gemini_terminal(binding.operation_id))
        self.assertEqual(self.rows()[0], settled)
        with self.transaction() as db:
            rows = db.execute(
                "SELECT cached_input_tokens,digest FROM provider_receipt_evidence_v1"
            ).fetchall()
            self.assertEqual([tuple(row) for row in rows], [(None, settled["receipt_digest"])])

    def test_short_gemini_reconciliation_never_releases_failed_call(self):
        binding = replace(self.binding, model="gemini-3.7-flash")
        reserve_intent(self.wire(binding), "claim", replace(self.policy, input_bound=200))
        finish_intent(binding, AttemptReceipt("unknown", http_status=404), "claim")
        before = self.rows()
        self.assertFalse(reconcile_short_gemini_terminal(binding.operation_id))
        self.assertEqual(self.rows(), before)

    def test_short_gemini_reconciliation_keeps_incomplete_terminal_hold(self):
        binding = replace(self.binding, model="gemini-3.7-flash")
        reserve_intent(self.wire(binding), "claim", replace(self.policy, input_bound=200))
        receipt = AttemptReceipt("terminal", UsageObservation(119, None, None, None), 200)
        finish_intent(binding, receipt, "claim")

        before, projection = self.rows()
        self.assertEqual(before["state"], "unknown")
        self.assertEqual(projection["token_reservation"], 250)
        self.assertFalse(reconcile_short_gemini_terminal(binding.operation_id))
        self.assertEqual(self.rows(), (before, projection))

    def test_short_gemini_cache_rule_is_narrow(self):
        binding = replace(self.binding, model="gemini-3.7-flash")
        receipt = AttemptReceipt("terminal", UsageObservation(119, 30, None, 28), 200)
        self.assertEqual(settlement_cache_tokens(binding, receipt), 0)
        self.assertEqual(receipt_usage_cost(self.tariff, binding, receipt), Decimal("0.000538"))
        for other_binding, other_receipt in (
            (self.binding, receipt),
            (binding, replace(receipt, state="unknown")),
            (binding, replace(receipt, http_status=404)),
            (binding, replace(receipt, usage=UsageObservation(6144, 30, None, 28))),
            (binding, replace(receipt, usage=UsageObservation(None, 30, None, 28))),
            (binding, replace(receipt, usage=UsageObservation(119, None, None, 28))),
            (binding, replace(receipt, usage=UsageObservation(119, 30, None, 28, True))),
        ):
            with self.subTest(receipt=other_receipt, model=other_binding.model):
                self.assertIsNone(receipt_usage_cost(self.tariff, other_binding, other_receipt))
        explicit = replace(receipt, usage=UsageObservation(119, 30, 5, 28))
        self.assertEqual(settlement_cache_tokens(binding, explicit), 5)
        self.assertEqual(receipt_usage_cost(self.tariff, binding, explicit), Decimal("0.000533"))

    def test_reviewed_vertex_cache_minima_are_model_and_region_specific(self):
        for model, minimum in (
            ("gemini-3.5-flash", 4096),
            ("gemini-3.6-flash", 4096),
            ("gemini-3.7-flash", 6144),
            ("gemini-3.8-flash", 6144),
            ("gemini-4-argon", 4096),
            ("gemini-4-carbon", 4096),
            ("gemini-4-neon", 4096),
            ("gemini-4-hydrogen", 4096),
        ):
            with self.subTest(model=model):
                binding = replace(self.binding, model=model)
                short = AttemptReceipt("terminal", UsageObservation(minimum - 1, 30, None, 0), 200)
                at_limit = replace(short, usage=UsageObservation(minimum, 30, None, 0))
                self.assertEqual(settlement_cache_tokens(binding, short), 0)
                self.assertIsNone(settlement_cache_tokens(binding, at_limit))
                regional = replace(binding, location="us-central1")
                self.assertIsNone(settlement_cache_tokens(regional, short))

    def test_ordinary_long_gemini_missing_cache_settles_upper_estimate(self):
        binding = replace(self.binding, model="gemini-3.7-flash")
        legacy = Tariff(
            "vertex-standard-3.7-flash-global-2026-12-12-upper",
            Decimal("1.50"),
            Decimal("7.50"),
            Decimal("0.15"),
            Decimal("7.50"),
        )
        tariff = ordinary_vertex_settlement_tariff(binding, legacy)
        receipt = AttemptReceipt("terminal", UsageObservation(7000, 30, None, 28), 200)
        self.assertIsNone(receipt_usage_cost(legacy, binding, receipt))
        estimate = Decimal("0.010725")
        self.assertEqual(receipt_usage_cost(tariff, binding, receipt), estimate)
        self.assertIsNone(settlement_cache_tokens(binding, receipt))
        for cached in (0, 6144, 7000):
            observed = replace(receipt, usage=replace(receipt.usage, cached_input_tokens=cached))
            observed_cost = receipt_usage_cost(tariff, binding, observed)
            assert observed_cost is not None
            self.assertLessEqual(observed_cost, estimate)
        for invalid in (
            replace(receipt, state="unknown"),
            replace(receipt, http_status=404),
            replace(receipt, usage=replace(receipt.usage, invalid=True)),
            replace(receipt, usage=replace(receipt.usage, input_tokens=None)),
            replace(receipt, usage=replace(receipt.usage, output_tokens=None)),
            replace(receipt, usage=replace(receipt.usage, reasoning_output_tokens=31)),
        ):
            self.assertIsNone(receipt_usage_cost(tariff, binding, invalid))
        explicit = replace(receipt, usage=replace(receipt.usage, cached_input_tokens=0))
        for candidate in (receipt, explicit):
            self.assertIsNone(
                receipt_usage_cost(tariff, replace(binding, model="gemini-3.8-flash"), candidate)
            )
            self.assertIsNone(
                receipt_usage_cost(tariff, binding, replace(candidate, http_status=404))
            )
        policy = replace(self.policy, tariff=tariff, input_bound=8000, token_limit=9000)
        reserve_intent(self.wire(binding), "claim", policy)
        finish_intent(binding, receipt, "claim")
        settled, projected = self.rows()
        self.assertEqual(settled["state"], "settled")
        self.assertEqual(
            settled["charged_units"], cloud_research._money_units(estimate, upward=True)
        )
        self.assertIn(":cache-unknown-upper-v1", settled["tariff"])
        self.assertEqual(projected["token_reservation"], 7030)
        finish_intent(binding, receipt, "claim")
        self.assertEqual(self.rows()[0], settled)
        with self.transaction() as db:
            raw = db.execute(
                "SELECT cached_input_tokens FROM provider_receipt_evidence_v1 WHERE digest=?",
                (settled["receipt_digest"],),
            ).fetchone()
            self.assertEqual(tuple(raw), (None,))

    def test_short_gemini_conflicting_cache_receipts_hold(self):
        binding = replace(self.binding, model="gemini-3.7-flash")
        reserve_intent(self.wire(binding), "claim", replace(self.policy, input_bound=200))
        omitted = AttemptReceipt("terminal", UsageObservation(119, 30, None, 28), 200)
        with patch("sigma.provider_admission.receipt_usage_cost", return_value=None):
            finish_intent(binding, omitted, "claim")
        finish_intent(binding, replace(omitted, usage=UsageObservation(119, 30, 5, 28)), "claim")
        row, projection = self.rows()
        self.assertEqual(row["state"], "unknown")
        self.assertEqual(row["conflict"], 1)
        self.assertIsNone(row["charged_units"])
        self.assertEqual(projection["token_reservation"], 250)

    def test_bulk_recovery_keeps_full_liability(self):
        reserve_intent(self.wire(), "claim", self.policy)
        before, _ = self.rows()
        with self.transaction() as db:
            db.execute("UPDATE calls SET status='unknown' WHERE call_id='attempt'")
            cloud_research._reconcile_claimed_unknown(db)
        detail, projection = self.rows()
        self.assertEqual(detail["state"], "unknown")
        self.assertEqual(detail["held_units"], before["held_units"])
        self.assertEqual(projection["token_reservation"], 150)

    def test_invalid_usage_and_conflicting_terminal(self):
        reserve_intent(self.wire(), "claim", self.policy)
        finish_intent(
            self.binding, AttemptReceipt("terminal", UsageObservation(40, 20, 0, 10, True)), "claim"
        )
        self.assertEqual(self.rows()[0]["state"], "unknown")
        finish_intent(
            self.binding, AttemptReceipt("terminal", UsageObservation(120, 70, 0, 10)), "claim"
        )
        detail, projection = self.rows()
        self.assertEqual(detail["conflict"], 1)
        self.assertEqual(projection["token_reservation"], 150)
        self.assertIsNone(detail["charged_units"])
        with self.transaction() as db:
            observations = db.execute(
                "SELECT state,input_tokens,reasoning_output_tokens,invalid "
                "FROM provider_receipt_evidence_v1 ORDER BY invalid DESC"
            ).fetchall()
        self.assertEqual(
            [tuple(row) for row in observations],
            [("terminal", 40, 10, 1), ("terminal", 120, 10, 0)],
        )
        with self.assertRaises(cloud_research.CloudResearchUnavailable):
            reserve_intent(self.wire(replace(self.binding, attempt_id="next")), "new", self.policy)

    def test_actual_excess_retained_and_historical_binding_survives_switch(self):
        reserve_intent(self.wire(), "claim", self.policy)
        finish_intent(
            self.binding, AttemptReceipt("terminal", UsageObservation(120, 70, 0, 10)), "claim"
        )
        detail, projection = self.rows()
        self.assertEqual(detail["conflict"], 1)
        self.assertEqual(projection["token_reservation"], 190)
        self.assertGreater(detail["charged_units"], detail["held_units"])
        self.assertEqual(historical_binding("attempt"), self.binding)
        self.workspace.verified_subject = "foreign"
        with self.assertRaises(cloud_research.CloudResearchUnavailable):
            historical_binding("attempt")

    def test_sponsor_and_personal_funding_separation(self):
        sponsor = replace(
            self.binding,
            attempt_id="sponsor",
            connection_id="sponsor-connection",
            family="openai",
            kind="chatgpt_sponsored",
            funding="sponsored",
            billing_project=None,
            location=None,
        )
        reserve_intent(self.wire(sponsor), "s", self.policy)
        self.assertGreater(self.rows("sponsor")[1]["amount_usd"], 0)
        personal = replace(
            sponsor,
            attempt_id="personal",
            connection_id="personal-connection",
            kind="chatgpt",
            funding="personal",
        )
        # Explicit metered scope is established at job creation; it cannot
        # be inferred from prior all-provider history.
        with self.assertRaises(cloud_research.CloudResearchUnavailable):
            reserve_intent(self.wire(personal), "p", replace(self.policy, tariff=None))
        with self.transaction() as db:
            db.execute("DELETE FROM provider_job_caps_v1")
            db.execute("DELETE FROM provider_attempts_v1")
            db.execute("DELETE FROM provider_binding_evidence_v1")
            db.execute("DELETE FROM calls")
        metered = replace(self.policy, cost_scope="metered")
        reserve_intent(self.wire(personal), "p", replace(metered, tariff=None))
        reserve_intent(self.wire(sponsor), "s", metered)
        self.assertGreater(self.rows("sponsor")[1]["amount_usd"], 0)
        detail, projection = self.rows("personal")
        self.assertIsNone(detail["held_units"])
        self.assertEqual(projection["amount_usd"], 0)
        finish_intent(
            personal, AttemptReceipt("terminal", UsageObservation(40, 20, None, None)), "p"
        )
        detail, projection = self.rows("personal")
        self.assertIsNone(detail["charged_units"])
        self.assertEqual(projection["token_reservation"], 60)

    def test_job_call_token_and_cost_caps_are_immutable(self):
        reserve_intent(self.wire(), "first", self.policy)
        finish_intent(self.binding, AttemptReceipt("unknown"), "first")
        next_wire = self.wire(replace(self.binding, attempt_id="next"))
        for changed in (
            replace(self.policy, call_limit=11),
            replace(self.policy, token_limit=1001),
            replace(self.policy, cost_limit=Decimal(11)),
            replace(self.policy, cost_scope="metered"),
        ):
            with (
                self.subTest(changed=changed),
                self.assertRaisesRegex(
                    cloud_research.CloudResearchUnavailable, "Existing budget scope or ceiling"
                ),
            ):
                reserve_intent(next_wire, "next", changed)
        with self.transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 1)
        reserve_intent(next_wire, "next", self.policy)

    def test_unknown_vertex_hold_blocks_next_sponsor_at_unchanged_cap(self):
        # Each physical request holds 700,000 nano-dollars and 150 tokens.
        # The new payer alone fits, but the old unknown hold must not vanish
        # on a provider switch or be re-priced at the new payer's tariff.
        policy = replace(self.policy, cost_limit=Decimal("0.001399999"))
        reserve_intent(self.wire(), "original", policy)
        finish_intent(self.binding, AttemptReceipt("unknown"), "original")
        historical, projection = self.rows()
        self.assertEqual(historical["held_units"], 700000)
        self.assertIsNone(historical["charged_units"])
        self.assertEqual(projection["token_reservation"], 150)
        self.assertEqual(projection["amount_usd"], 0)
        sponsor = replace(
            self.binding,
            attempt_id="sponsor",
            connection_id="sponsor-connection",
            family="openai",
            kind="chatgpt_sponsored",
            funding="sponsored",
            billing_project=None,
            location=None,
        )
        with self.assertRaisesRegex(cloud_research.CloudResearchUnavailable, "Project dollar cap"):
            reserve_intent(self.wire(sponsor), "sponsor-claim", policy)
        self.assertEqual(self.rows(), (historical, projection))
        with self.transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 1)
            cap = tuple(db.execute("SELECT * FROM provider_job_caps_v1").fetchone())
        receipt = AttemptReceipt("terminal", UsageObservation(40, 20, 0, 10), 200)
        finish_intent(self.binding, receipt, "sponsor-claim")
        self.assertEqual(self.rows(), (historical, projection))
        finish_intent(self.binding, receipt, "original")
        settled, settled_projection = self.rows()
        self.assertEqual(settled["charged_units"], 280000)
        self.assertEqual(settled["held_units"], historical["held_units"])
        self.assertEqual(settled["tariff"], historical["tariff"])
        self.assertEqual(settled_projection["amount_usd"], 0)
        self.assertEqual(settled_projection["token_reservation"], 60)
        reserve_intent(self.wire(sponsor), "sponsor-claim", policy)
        self.assertEqual(self.rows(), (settled, settled_projection))
        detail, projected = self.rows("sponsor")
        self.assertEqual(detail["held_units"], 700000)
        self.assertEqual(projected["amount_usd"], 0.0007)
        with self.transaction() as db:
            self.assertEqual(
                tuple(db.execute("SELECT * FROM provider_job_caps_v1").fetchone()), cap
            )
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 2)

    def test_unknown_vertex_tokens_block_personal_even_under_metered_scope(self):
        policy = replace(self.policy, token_limit=299, cost_scope="metered")
        reserve_intent(self.wire(), "vertex-claim", policy)
        finish_intent(self.binding, AttemptReceipt("unknown"), "vertex-claim")
        original = self.rows()
        personal = replace(
            self.binding,
            attempt_id="personal",
            connection_id="personal-connection",
            family="openai",
            kind="chatgpt",
            funding="personal",
            billing_project=None,
            location=None,
        )
        personal_policy = replace(policy, tariff=None)
        with self.assertRaisesRegex(
            cloud_research.CloudResearchUnavailable, "Project call or token cap"
        ):
            reserve_intent(self.wire(personal), "personal-claim", personal_policy)
        self.assertEqual(self.rows(), original)
        with self.transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 1)
        finish_intent(
            self.binding,
            AttemptReceipt("terminal", UsageObservation(40, 20, 0, 10)),
            "vertex-claim",
        )
        settled = self.rows()
        reserve_intent(self.wire(personal), "personal-claim", personal_policy)
        self.assertEqual(self.rows(), settled)
        detail, projected = self.rows("personal")
        self.assertIsNone(detail["held_units"])
        self.assertIsNone(detail["charged_units"])
        self.assertEqual(projected["token_reservation"], 150)
        self.assertEqual(projected["amount_usd"], 0)

    def test_incomplete_legacy_cap_does_not_adopt_new_limits(self):
        reserve_intent(self.wire(), "first", self.policy)
        with self.transaction() as db:
            db.execute("UPDATE provider_job_caps_v1 SET call_limit=NULL,token_limit=NULL")
        with self.assertRaisesRegex(
            cloud_research.CloudResearchUnavailable, "Existing budget scope or ceiling"
        ):
            reserve_intent(self.wire(replace(self.binding, attempt_id="next")), "next", self.policy)

    def test_gateway_reviewed_token_bound_is_independent_of_wire_bytes(self):
        binding = replace(
            self.binding,
            family="gateway",
            kind="gateway",
            funding="api_key",
            billing_project=None,
            location=None,
            model="vendor/a",
            effort="medium",
            candidate_models=("vendor/a",),
            default_candidate_model="vendor/a",
        )
        tariff = Tariff(
            "gateway-v1",
            Decimal(4),
            Decimal(10),
            Decimal(1),
            Decimal(12),
            cache_write_input_rate=Decimal(6),
        )
        tariffs = CandidateTariffs("reviewed-v1", (CandidateTariff("vendor/a", "medium", tariff),))
        policy = replace(self.policy, tariff=tariffs, input_bound=4)
        wire = self.wire(binding)
        self.assertGreater(wire.body_bytes, policy.input_bound)
        for proof in (None, 3, True):
            with self.assertRaisesRegex(cloud_research.CloudResearchUnavailable, "billable bound"):
                reserve_intent(wire, "claim", policy, reviewed_gateway_input_bound=proof)
        with self.assertRaisesRegex(cloud_research.CloudResearchUnavailable, "billable bound"):
            reserve_intent(
                self.wire(),
                "claim",
                replace(self.policy, input_bound=4),
                reviewed_gateway_input_bound=4,
            )
        reserve_intent(wire, "claim", policy, reviewed_gateway_input_bound=4)
        held, projection = self.rows()
        self.assertEqual(held["input_bound"], 4)
        self.assertEqual(held["wire_bytes"], wire.body_bytes)
        self.assertEqual(held["token_hold"], 54)
        self.assertEqual(projection["token_reservation"], 54)
        self.assertEqual(held["held_units"], _units(maximum_liability(tariffs, 4, 50)))
        receipt = AttemptReceipt(
            "terminal",
            UsageObservation(3, 4, 0, 0, False, 0),
            200,
            observed_served_model="vendor/a",
            observed_served_effort="medium",
        )
        finish_intent(binding, receipt, "claim")
        settled, _ = self.rows()
        self.assertEqual(settled["state"], "settled")
        self.assertEqual(settled["conflict"], 0)

    def test_wrong_owner_wire_and_unknown_tariff_fail_closed(self):
        for wire, policy in (
            (self.wire(replace(self.binding, owner="other")), self.policy),
            (replace(self.wire(), body_sha256="bad"), self.policy),
            (self.wire(), replace(self.policy, tariff=None)),
            (self.wire(), replace(self.policy, complete_billable_bounds=False)),
        ):
            with self.assertRaises(cloud_research.CloudResearchUnavailable):
                reserve_intent(wire, "claim", policy)
        with self.transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)

    def test_new_provider_after_historical_attempt_preserves_evidence(self):
        reserve_intent(self.wire(), "vertex-claim", self.policy)
        finish_intent(
            self.binding,
            AttemptReceipt("terminal", UsageObservation(40, 20, 0, 10)),
            "vertex-claim",
        )
        historical = self.rows()[0]
        next_binding = replace(
            self.binding,
            attempt_id="new-attempt",
            connection_id="new-connection",
            family="openai",
            kind="chatgpt_sponsored",
            funding="sponsored",
            billing_project=None,
            location=None,
            model="new-model",
        )
        reserve_intent(self.wire(next_binding), "new-claim", self.policy)
        self.assertEqual(self.rows()[0], historical)
        self.assertEqual(self.rows("new-attempt")[0]["model"], "new-model")


class SavedIntentFenceTests(unittest.TestCase):
    def test_selection_revision_rejects_stale_claim(self):
        from sigma.provider_routing import CatalogScope, ModelEvidence, ReviewedCapability
        from sigma.provider_settings import ProviderSettings

        with tempfile.TemporaryDirectory() as directory:
            store = ProviderSettings(Path(directory) / "settings.sqlite")
            selection = store.initialize("owner")
            scope = CatalogScope("owner", "connection", "openai", "principal", None, None, "g", "r")
            capability = ReviewedCapability("model", "Model", (("high", "High"),), True, True)
            evidence = ModelEvidence(scope, "model", True, True, "available")
            receipt = store.mutate(
                "owner",
                "session",
                "preference",
                action="preference",
                expected_revision="0",
                connection_id="connection",
                verified_connections={"connection": "chatgpt"},
                model_id="model",
                thinking_id="high",
                current_scope=scope,
                capability=capability,
                evidence=evidence,
            )
            self.assertEqual(receipt["status"], "applied")
            with store.dispatch_fence(
                "owner", "connection", selection.revision, "1", "model", "high"
            ):
                pass
            store.mutate(
                "owner",
                "session",
                "select",
                action="select",
                expected_revision=selection.revision,
                connection_id="other",
                verified_connections={"other": "chatgpt"},
            )
            with (
                self.assertRaisesRegex(ValueError, "Saved provider selection changed"),
                store.dispatch_fence(
                    "owner", "connection", selection.revision, "1", "model", "high"
                ),
            ):
                self.fail("Stale claim admitted")


if __name__ == "__main__":
    unittest.main()
