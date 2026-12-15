"""Offline native allowance and immutable settlement; no provider dispatch."""

import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from sigma import (
    chat_supervisor,
    cloud_auth,
    cloud_research,
    cloud_workspaces,
    projects,
    text_conversion_requests,
)
from sigma.projects import ProjectError
from sigma.provider_admission import FencedQuota
from sigma.provider_lifecycle import BrowserAuthority, FencedRole
from sigma.provider_native_claims import (
    complete_native_domain,
    complete_native_workspace,
    finish_native_workspace,
    replay_native_workspace,
    require_native_session_reservation,
    reserve_legacy_project_attempt,
    reserve_native_workspace,
    settle_native_workspace,
)
from sigma.provider_project_fence import ExecutionIdentity, ProjectAdmission
from sigma.provider_router import SelectedProvider
from sigma.provider_routing import CatalogScope
from sigma.provider_workspace_operations import WorkspaceOperation


class NativeClaimsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "ledger.sqlite"
        self.auth = sqlite3.connect(":memory:")
        self.addCleanup(self.auth.close)
        self.auth.execute("BEGIN IMMEDIATE")
        self.live = FencedRole(
            cloud_auth.Principal("owner", "owner@example.invalid", "member"), self.auth
        )
        workspace = cloud_workspaces.Workspace(
            "workspace", "hash", Path(directory.name), "owner@example.invalid", "owner"
        )
        self.quota = FencedQuota(workspace, False, False, 200_000_000, 200_000_000, 200, None, True)
        scope = CatalogScope("owner", "connection", "openai", "principal", None, None, "g", "v")
        self.selected = SelectedProvider(
            "connection",
            "chatgpt_sponsored",
            "openai",
            "model",
            "high",
            scope,
            "1",
            "1",
            "chatgpt",
        )
        self.payload = {"model": "model", "instructions": "fixture", "input": "fixture"}
        for mock in (
            patch.object(cloud_research, "_database", return_value=self.path),
            patch.object(cloud_research, "standalone_call_reservation", return_value=(0.1, 100)),
            patch.object(
                cloud_research, "_workspace_id", side_effect=AssertionError("ambient workspace")
            ),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def claim(
        self, operation, selected=None, *, workspace_id="workspace", resource_id="conversation"
    ):
        with patch(
            "sigma.provider_native_claims.locked_job_quota", return_value=self.quota
        ) as quota:
            attempt = reserve_native_workspace(
                self.live,
                selected or self.selected,
                operation,
                self.payload,
                50,
                operation=WorkspaceOperation(
                    workspace_id, "chat_turn", operation, resource_id, "a" * 64, "b" * 64
                ),
            )
            quota.assert_called_once_with(
                self.live,
                "owner",
                "personal" if selected is not None and selected.kind == "chatgpt" else "sponsored",
            )
            return attempt

    def calls(self):
        with cloud_research._transaction() as db:
            return [
                tuple(row)
                for row in db.execute(
                    "SELECT status,amount_usd,token_reservation FROM calls ORDER BY created_at"
                )
            ]

    def test_native_paper_claim_preserves_admission_diagnostic(self):
        import asyncio
        from contextlib import asynccontextmanager

        from sigma.provider_auxiliary_jobs import AuxiliaryJob
        from sigma.provider_managed_legacy import NativeLegacySelection

        browser = BrowserAuthority("owner", "generation", "fixture")
        registration = Mock()
        registration.funding_for.return_value = "sponsored"
        job = AuxiliaryJob(
            "job",
            "owner",
            "workspace",
            "project",
            "paper.json",
            "run",
            "paper",
            "owner",
            "key",
            "lifetime",
        )
        budget = Mock()
        payload = {
            **self.payload,
            "reasoning": {"effort": "high"},
            "stream": True,
        }
        credential = {
            "token": "fixture",
            "identity": "connection",
            "mode": "chatgpt",
            "status": "connected",
        }

        @asynccontextmanager
        async def credential_writer(_browser):
            yield credential

        for error, diagnostic in (
            (
                ProjectError("Original paper attempt allowance exhausted."),
                "Original paper attempt allowance exhausted",
            ),
            (ValueError("stale selection"), "Paper auxiliary provider selection changed"),
        ):
            with self.subTest(error=error):
                claim = Mock(side_effect=error)
                authority = NativeLegacySelection(
                    registration,
                    browser,
                    self.selected,
                    "project",
                    "/paper.json",
                    ExecutionIdentity("paper", "run"),
                    auxiliary_claim_port=claim,
                )
                with (
                    patch.object(NativeLegacySelection, "verify_context", return_value=credential),
                    patch.object(SelectedProvider, "dispatch_fence", return_value=nullcontext()),
                    patch(
                        "sigma.provider_openai_authority.sponsored_plan_credential_fence",
                        side_effect=credential_writer,
                    ),
                    patch(
                        "sigma.provider_openai_authority.context_scope",
                        return_value=self.selected.scope,
                    ),
                    patch(
                        "sigma.provider_project_fence.execution_locator", return_value="paper.json"
                    ),
                    patch(
                        "sigma.provider_project_fence.project_admission_fence",
                        return_value=nullcontext(),
                    ),
                    patch(
                        "sigma.provider_lifecycle.role_fence", return_value=nullcontext(self.live)
                    ),
                    patch("sigma.provider_lifecycle.locked_job_quota", return_value=self.quota),
                    self.assertRaisesRegex(ProjectError, diagnostic) as raised,
                ):
                    asyncio.run(
                        authority.claim_auxiliary_attempt(credential, job, budget, payload, 50)
                    )
                claim.assert_called_once_with(self.live, self.selected, job, budget, payload, 50)
                if isinstance(error, ProjectError):
                    self.assertIs(raised.exception, error)

    def test_native_paper_cap_counts_google_charge_with_zero_local_projection(self):
        from decimal import Decimal

        from sigma.inference_adapter import (
            AttemptReceipt,
            InferenceBinding,
            Limits,
            UsageObservation,
            admit_wire,
        )
        from sigma.provider_accounting import Tariff
        from sigma.provider_admission import AdmissionPolicy, finish_intent, reserve_intent
        from sigma.provider_auxiliary_jobs import AuxiliaryJob, _budget_schema, _schema
        from sigma.provider_native_claims import (
            reserve_native_auxiliary_attempt,
            settle_native_auxiliary_attempt,
        )
        from sigma.provider_registration import ExecutionBudget

        key = hashlib.sha256(repr(("workspace", "project", "paper", "run")).encode()).hexdigest()
        job = AuxiliaryJob(
            "paper-job",
            "owner",
            "workspace",
            "project",
            "paper.json",
            "run",
            "paper",
            "owner",
            key,
            "lifetime",
        )
        limits = Limits(60, 1000, 1000, 50)
        budget = ExecutionBudget(8, 1000, Decimal("0.20"), "all_provider", limits)
        proof = ProjectAdmission(
            job.owner,
            job.workspace_id,
            job.project_id,
            "/paper.json",
            job.locator,
            ExecutionIdentity("paper", job.operation_id),
            (1, 1),
        )
        payload = {
            **self.payload,
            "reasoning": {"effort": "high"},
            "store": False,
            "stream": True,
        }
        with cloud_research._transaction() as db:
            _schema(db)
            _budget_schema(db)
            db.execute(
                "INSERT INTO jobs(session_id,workspace_id,project_id,idempotency_key,status,"
                "created_at,updated_at,project_relpath,process_epoch,session_slot,job_kind) "
                "VALUES(?,?,?,?,'running',?,?,?,?,0,'auxiliary')",
                (
                    job.job_id,
                    job.workspace_id,
                    job.project_id,
                    job.key,
                    "now",
                    "now",
                    job.locator,
                    cloud_research._PROCESS_EPOCH,
                ),
            )
            db.execute(
                "INSERT INTO admitted_auxiliary_jobs_v1 VALUES(?,?,?,?,?,?,?,?)",
                (
                    job.job_id,
                    job.owner,
                    job.workspace_id,
                    job.project_id,
                    job.locator,
                    job.operation_id,
                    job.kind,
                    job.reservation_owner,
                ),
            )
            db.execute(
                "INSERT INTO admitted_auxiliary_budget_v1 VALUES(?,?,?,?,?,?)",
                (
                    job.job_id,
                    budget.call_limit,
                    budget.token_limit,
                    budget.cost_scope,
                    cloud_research._ceiling_units(Decimal("0.20")),
                    job.lifetime,
                ),
            )
        with (
            patch("sigma.provider_native_claims.current_project_admission", return_value=proof),
            patch("sigma.provider_native_claims.locked_job_quota", return_value=self.quota),
            patch.object(cloud_research, "_ledger_workspace", return_value=self.quota.workspace),
        ):
            first = reserve_native_auxiliary_attempt(
                self.live, self.selected, job, budget, payload, 50
            )
            first.dispatched = True
            settle_native_auxiliary_attempt(
                first, input_tokens=10, output_tokens=10, estimated_cost_usd=0.02
            )
            binding = InferenceBinding(
                job.owner,
                job.project_id,
                job.operation_id,
                "google-attempt",
                "google-connection",
                "vertex",
                "gemini",
                "google_project",
                "google-principal",
                "billing-project",
                "global",
                "generation",
                "gemini-fixture",
                "high",
            )
            tariff = Tariff("fixture", *([Decimal(1000)] * 4))
            policy = AdmissionPolicy(
                job.job_id,
                job.workspace_id,
                50,
                50,
                budget.call_limit,
                budget.token_limit,
                budget.cost_limit,
                tariff,
                True,
                cost_scope=budget.cost_scope,
                session_generation="generation",
                project_relpath=job.locator,
                job_kind="auxiliary",
                auxiliary_job=job,
            )
            reserve_intent(admit_wire(binding, b"{}", limits), "claim", policy, quota=self.quota)
            finish_intent(
                binding,
                AttemptReceipt("terminal", UsageObservation(50, 50, 0, 0), 200),
                "claim",
            )
            with cloud_research._transaction() as db:
                google = db.execute(
                    "SELECT c.amount_usd,p.charged_units,p.state FROM calls c "
                    "JOIN provider_attempts_v1 p ON p.attempt_id=c.call_id "
                    "WHERE c.call_id=?",
                    (binding.attempt_id,),
                ).fetchone()
                self.assertEqual(
                    tuple(google),
                    (0.0, cloud_research._ceiling_units(Decimal("0.10")), "settled"),
                )
            before = self.calls()
            self.assertEqual(len(before), 2)
            # $0.02 native + $0.10 Google + $0.10 new native > original $0.20.
            # The local sponsor projection alone would incorrectly admit it.
            with self.assertRaisesRegex(ProjectError, "Original paper all-provider cost ceiling"):
                reserve_native_auxiliary_attempt(
                    self.live, self.selected, job, budget, payload, 50
                )
            self.assertEqual(self.calls(), before)

    def test_sponsored_unknown_hold_dedupe_and_exact_settlement(self):
        first_id = str(uuid4())
        first = self.claim(first_id)
        assert first is not None
        first.dispatched = True
        with self.assertRaises(cloud_research.CloudResearchUnavailable):
            self.claim(first_id)
        finish_native_workspace(first)
        self.assertEqual(self.calls(), [("unknown", 0.1, 100)])
        with self.assertRaises(cloud_research.CloudResearchUnavailable):
            settle_native_workspace(first, input_tokens=1, output_tokens=2, estimated_cost_usd=0.01)
        second = self.claim(str(uuid4()))
        assert second is not None
        second.dispatched = True
        with self.assertRaises(cloud_research.CloudResearchUnavailable):
            self.claim(str(uuid4()))
        for _ in range(2):
            settle_native_workspace(
                second, input_tokens=12, output_tokens=3, estimated_cost_usd=0.02
            )
        finish_native_workspace(second)
        self.assertEqual(self.calls(), [("unknown", 0.1, 100), ("usage_estimated", 0.02, 15)])
        with self.assertRaises(cloud_research.CloudResearchUnavailable):
            settle_native_workspace(
                second, input_tokens=1, output_tokens=1, estimated_cost_usd=0.01
            )

    def test_personal_has_no_sponsored_liability_and_registered_collision_denied(self):
        personal = replace(self.selected, kind="chatgpt")
        operation = str(uuid4())
        attempt = self.claim(operation, personal)
        self.assertEqual(attempt.native_funding, "personal")
        self.assertEqual((attempt.job_id, attempt.call_id), ("", ""))
        attempt.dispatched = True
        for _ in range(2):
            settle_native_workspace(
                attempt, input_tokens=12, output_tokens=3, estimated_cost_usd=None
            )
        finish_native_workspace(attempt)
        with self.assertRaises(cloud_research.CloudResearchUnavailable):
            settle_native_workspace(
                attempt, input_tokens=12, output_tokens=3, estimated_cost_usd=0.02
            )
        with self.assertRaises(cloud_research.CloudResearchUnavailable):
            settle_native_workspace(
                attempt, input_tokens=12, output_tokens=4, estimated_cost_usd=None
            )
        unknown = self.claim(str(uuid4()), personal)
        unknown.dispatched = True
        finish_native_workspace(unknown)
        with cloud_research._transaction() as db:
            states = db.execute(
                "SELECT state FROM native_workspace_claims_v1 ORDER BY rowid"
            ).fetchall()
            self.assertEqual([row[0] for row in states], ["usage_reported", "unknown"])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 0)
        self.assertEqual(self.calls(), [])
        with self.assertRaises(cloud_research.CloudResearchUnavailable):
            self.claim(operation)
        with cloud_research._transaction() as db:
            db.execute("CREATE TABLE admitted_workspace_operations_v1(workspace_id, operation_id)")
            registered = str(uuid4())
            db.execute(
                "INSERT INTO admitted_workspace_operations_v1 VALUES (?,?)",
                ("workspace", registered),
            )
        with self.assertRaises(cloud_research.CloudResearchUnavailable):
            self.claim(registered)
        self.assertEqual(self.calls(), [])

    def test_authored_operation_scope_and_cross_intent_repeat(self):
        operation = str(uuid4())
        with self.assertRaisesRegex(ProjectError, "authored operation changed"):
            self.claim(operation, workspace_id="other")
        attempt = self.claim(operation)
        with self.assertRaises(cloud_research.CloudResearchUnavailable):
            self.claim(operation, resource_id="different")
        with cloud_research._transaction() as db:
            marker = db.execute(
                "SELECT authored_intent FROM native_workspace_claims_v1"
            ).fetchone()[0]
            self.assertIn('"resource_id":"conversation"', marker)
            db.execute(
                "UPDATE native_workspace_claims_v1 SET authored_intent=?",
                (marker.replace("conversation", "different"),),
            )
        with self.assertRaises(cloud_research.CloudResearchUnavailable):
            finish_native_workspace(attempt)
        self.assertEqual(self.calls(), [("reserved", 0.1, 100)])
        with cloud_research._transaction() as db:
            db.execute("UPDATE native_workspace_claims_v1 SET authored_intent=?", (marker,))
        finish_native_workspace(attempt)

    def test_frozen_identity_and_unsent_release(self):
        attempt = self.claim(str(uuid4()))
        assert attempt is not None
        assert attempt.native_claim is not None
        changed = replace(attempt, native_claim=("other", *attempt.native_claim[1:]))
        with self.assertRaises(cloud_research.CloudResearchUnavailable):
            finish_native_workspace(changed)
        self.assertEqual(self.calls(), [("reserved", 0.1, 100)])
        finish_native_workspace(attempt)
        finish_native_workspace(attempt)
        self.assertEqual(self.calls(), [("not_dispatched", 0.0, 0)])

    def test_duplicate_and_finish_reject_corrupted_closed_projection(self):
        for state in ("usage_estimated", "unknown", "not_dispatched"):
            with self.subTest(state=state):
                attempt = self.claim(str(uuid4()))
                attempt.dispatched = state != "not_dispatched"
                if state == "usage_estimated":
                    settle_native_workspace(
                        attempt, input_tokens=1, output_tokens=2, estimated_cost_usd=0.01
                    )
                finish_native_workspace(attempt)
                with cloud_research._transaction() as db:
                    original = db.execute(
                        "SELECT token_reservation FROM calls WHERE call_id=?",
                        (attempt.call_id,),
                    ).fetchone()[0]
                    db.execute(
                        "UPDATE calls SET token_reservation=? WHERE call_id=?",
                        (original + 1, attempt.call_id),
                    )
                with self.assertRaises(cloud_research.CloudResearchUnavailable):
                    finish_native_workspace(attempt)
                if state == "usage_estimated":
                    with self.assertRaises(cloud_research.CloudResearchUnavailable):
                        settle_native_workspace(
                            attempt, input_tokens=1, output_tokens=2, estimated_cost_usd=0.01
                        )
                with cloud_research._transaction() as db:
                    self.assertEqual(
                        db.execute(
                            "SELECT token_reservation FROM calls WHERE call_id=?",
                            (attempt.call_id,),
                        ).fetchone()[0],
                        original + 1,
                    )
                    db.execute(
                        "UPDATE calls SET token_reservation=? WHERE call_id=?",
                        (original, attempt.call_id),
                    )
                finish_native_workspace(attempt)
                with cloud_research._transaction() as db:
                    db.execute("DELETE FROM native_workspace_claims_v1")
                    db.execute("DELETE FROM calls")
                    db.execute("DELETE FROM jobs")

    def test_invalid_usage_never_releases_reservation(self):
        attempt = self.claim(str(uuid4()))
        assert attempt is not None
        attempt.dispatched = True
        settle_native_workspace(attempt, input_tokens=-1, output_tokens=1, estimated_cost_usd=0.0)
        finish_native_workspace(attempt)
        self.assertEqual(self.calls(), [("unknown", 0.1, 100)])

    def test_authenticated_result_publication_and_historical_replay(self):
        browser = BrowserAuthority("owner", "generation", "fixture")
        with (
            patch(
                "sigma.provider_native_claims.verified_workspace",
                return_value=self.quota.workspace,
            ),
            patch("sigma.provider_native_claims.role_fence", return_value=nullcontext(self.live)),
            patch("sigma.provider_native_claims.locked_job_quota", return_value=self.quota),
        ):
            missing = WorkspaceOperation(
                "workspace", "chat_turn", str(uuid4()), "conversation", "a" * 64, "b" * 64
            )
            self.assertIsNone(replay_native_workspace(browser, missing))
            self.assertFalse(self.path.exists())
            for kind in ("chatgpt", "chatgpt_sponsored"):
                with self.subTest(kind=kind):
                    operation = replace(missing, operation_id=str(uuid4()))
                    attempt = reserve_native_workspace(
                        self.live,
                        replace(self.selected, kind=kind),
                        operation.operation_id,
                        self.payload,
                        50,
                        operation=operation,
                    )
                    with self.assertRaises(ProjectError):
                        replay_native_workspace(browser, operation)
                    with self.assertRaises(ProjectError):
                        complete_native_workspace(browser, operation, attempt, text="unfinished")
                    attempt.dispatched = True
                    settle_native_workspace(
                        attempt,
                        input_tokens=12,
                        output_tokens=3,
                        estimated_cost_usd=None if kind == "chatgpt" else 0.02,
                    )
                    attempt.settled = True
                    finish_native_workspace(attempt)
                    result = {"text": "original answer"}
                    with self.assertRaises(ProjectError):
                        replay_native_workspace(browser, operation)
                    self.assertEqual(
                        complete_native_workspace(browser, operation, attempt, text=result["text"]),
                        result,
                    )
                    before = self.path.read_bytes()
                    self.assertEqual(
                        complete_native_workspace(browser, operation, attempt, text=result["text"]),
                        result,
                    )
                    self.assertEqual(self.path.read_bytes(), before)
                    with self.assertRaises(ProjectError):
                        complete_native_workspace(browser, operation, attempt, text="different")
                    switched = replace(operation, input_sha256="c" * 64)
                    with (
                        patch.object(cloud_research, "_PROCESS_EPOCH", "different-epoch"),
                        patch(
                            "sigma.provider_native_claims.locked_job_quota",
                            side_effect=AssertionError("current payer lookup"),
                        ),
                    ):
                        self.assertEqual(replay_native_workspace(browser, switched), result)
                        with self.assertRaises(ProjectError):
                            replay_native_workspace(
                                browser, replace(switched, semantic_v2_sha256="d" * 64)
                            )
                        with self.assertRaises(ProjectError):
                            replay_native_workspace(browser, replace(switched, resource_id="other"))
                        with self.assertRaises(ProjectError):
                            replay_native_workspace(replace(browser, owner="other"), switched)
                        self.assertEqual(self.path.read_bytes(), before)
                    with (
                        patch(
                            "sigma.provider_native_claims.role_fence",
                            side_effect=ProjectError("role revoked"),
                        ),
                        self.assertRaises(ProjectError),
                    ):
                        replay_native_workspace(browser, operation)
                    with cloud_research._transaction() as db:
                        db.execute(
                            "UPDATE native_workspace_claims_v1 SET result_text='tampered' "
                            "WHERE operation_id=?",
                            (operation.operation_id,),
                        )
                    with self.assertRaises(ProjectError):
                        replay_native_workspace(browser, operation)
                    with self.assertRaises(ProjectError):
                        complete_native_workspace(browser, operation, attempt, text=result["text"])

    def test_unknown_native_result_cannot_be_published_or_replayed(self):
        browser = BrowserAuthority("owner", "generation", "fixture")
        for kind in ("chatgpt", "chatgpt_sponsored"):
            operation = WorkspaceOperation(
                "workspace", "chat_turn", str(uuid4()), "conversation", "a" * 64, "b" * 64
            )
            attempt = self.claim(operation.operation_id, replace(self.selected, kind=kind))
            attempt.dispatched = True
            finish_native_workspace(attempt)
            attempt.settled = True
            with (
                patch(
                    "sigma.provider_native_claims.verified_workspace",
                    return_value=self.quota.workspace,
                ),
                patch(
                    "sigma.provider_native_claims.role_fence", return_value=nullcontext(self.live)
                ),
            ):
                with self.assertRaises(ProjectError):
                    complete_native_workspace(browser, operation, attempt, text="not verified")
                with self.assertRaises(ProjectError):
                    replay_native_workspace(browser, operation)
            with self.assertRaises(cloud_research.CloudResearchUnavailable):
                self.claim(operation.operation_id, replace(self.selected, kind=kind))

    def test_native_supervisor_and_lean_domain_results(self):
        browser = BrowserAuthority("owner", "generation", "fixture")
        assessment = json.dumps(
            {
                "rubric": {name: 0 for name in chat_supervisor.RUBRIC},
                "assessment": "Fixture assessment",
                "action": "continue",
                "recipient": None,
                "guidance": "",
                "breakthrough_candidate": False,
                "breakthrough_invalidated": False,
            }
        )
        entered = []

        @contextmanager
        def source_fence():
            entered.append("source")
            yield

        with (
            patch(
                "sigma.provider_native_claims.verified_workspace",
                return_value=self.quota.workspace,
            ),
            patch("sigma.provider_native_claims.role_fence", return_value=nullcontext(self.live)),
            patch("sigma.provider_native_claims.locked_job_quota", return_value=self.quota),
        ):
            for kind in ("chat_supervisor", "lean_analysis"):
                with self.subTest(kind=kind):
                    resource = str(uuid4()) if kind == "chat_supervisor" else "standalone"
                    operation = WorkspaceOperation(
                        "workspace", kind, str(uuid4()), resource, "a" * 64, "b" * 64
                    )
                    personal = kind == "lean_analysis"
                    selected = replace(
                        self.selected, kind="chatgpt" if personal else "chatgpt_sponsored"
                    )
                    attempt = reserve_native_workspace(
                        self.live,
                        selected,
                        operation.operation_id,
                        self.payload,
                        50,
                        operation=operation,
                    )
                    with self.assertRaises(ProjectError):
                        replay_native_workspace(browser, operation, resource_fence=source_fence)
                    attempt.dispatched = True
                    settle_native_workspace(
                        attempt,
                        input_tokens=12,
                        output_tokens=3,
                        estimated_cost_usd=None if personal else 0.02,
                    )
                    attempt.settled = True
                    finish_native_workspace(attempt)
                    text = assessment if kind == "chat_supervisor" else "Lean explanation"
                    expected = (
                        chat_supervisor.parse_assessment(assessment)
                        if kind == "chat_supervisor"
                        else {
                            "type": "complete",
                            "text": text,
                            "saved": False,
                            "entry": None,
                            "sources": [{"path": "fixture.lean"}],
                        }
                    )
                    publish = Mock(return_value=expected)
                    if not personal:
                        with self.assertRaises(ProjectError):
                            complete_native_domain(
                                browser,
                                operation,
                                attempt,
                                text="invalid supervisor JSON",
                                publish=publish,
                                resource_fence=source_fence,
                            )
                        publish.assert_not_called()
                    if personal:
                        with self.assertRaises(ProjectError):
                            complete_native_domain(
                                browser,
                                operation,
                                attempt,
                                text=text,
                                publish=publish,
                                resource_fence=nullcontext,
                            )
                        publish.assert_not_called()
                    self.assertEqual(
                        complete_native_domain(
                            browser,
                            operation,
                            attempt,
                            text=text,
                            publish=publish,
                            resource_fence=source_fence,
                        ),
                        expected,
                    )
                    self.assertEqual(
                        complete_native_domain(
                            browser,
                            operation,
                            attempt,
                            text=text,
                            publish=publish,
                            resource_fence=source_fence,
                        ),
                        expected,
                    )
                    publish.assert_called_once_with(text)
                    self.assertEqual(
                        replay_native_workspace(
                            browser,
                            replace(operation, input_sha256="c" * 64),
                            resource_fence=source_fence,
                        ),
                        expected,
                    )
                    with self.assertRaises(ProjectError):
                        replay_native_workspace(
                            browser,
                            replace(operation, semantic_v2_sha256="d" * 64),
                            resource_fence=source_fence,
                        )
                    with cloud_research._transaction() as db:
                        db.execute(
                            "UPDATE native_workspace_claims_v1 SET result_source_text='changed' "
                            "WHERE operation_id=?",
                            (operation.operation_id,),
                        )
                    with self.assertRaises(ProjectError):
                        replay_native_workspace(browser, operation, resource_fence=source_fence)
            self.assertEqual(self.calls(), [("usage_estimated", 0.02, 15)])
        self.assertTrue(entered)

    def _project_claim_fixture(self):
        path = str(self.quota.workspace.path / "fixture.sigma")
        proof = ProjectAdmission(
            "owner",
            "workspace",
            "project-id",
            path,
            "fixture.sigma",
            ExecutionIdentity("preview", str(uuid4())),
            projects._file_lock_owner(),
        )
        payload = {
            **self.payload,
            "reasoning": {"effort": self.selected.effort},
            "stream": True,
        }
        return proof, payload

    def test_native_project_claim_requires_original_live_fence_and_exact_payer(self):
        proof, payload = self._project_claim_fixture()
        with (
            patch("sigma.provider_native_claims.current_project_admission") as current,
            patch(
                "sigma.provider_native_claims.locked_job_quota", return_value=self.quota
            ) as quota,
        ):
            for invalid in (
                None,
                replace(proof, owner="other"),
                replace(proof, project_id="other"),
                replace(proof, path="/unrelated.sigma"),
                replace(proof, locator=""),
                replace(proof, execution=ExecutionIdentity("session", str(uuid4()))),
            ):
                current.return_value = invalid
                with self.assertRaises(ProjectError):
                    reserve_legacy_project_attempt(
                        self.live, self.selected, proof.project_id, proof.path, payload, 50
                    )
            quota.assert_not_called()
            current.return_value = proof
            # Invalid generations cannot be constructed, so exercise that
            # boundary separately from the valid-but-mismatched claim inputs.
            with self.assertRaisesRegex(ValueError, "Invalid catalog scope"):
                replace(self.selected.scope, authorization_generation="")
            for invalid in (
                replace(self.selected, model="other"),
                replace(self.selected, scope=replace(self.selected.scope, owner="other")),
                replace(
                    self.selected,
                    scope=replace(self.selected.scope, connection_id="other-connection"),
                ),
            ):
                with self.assertRaises(ProjectError):
                    reserve_legacy_project_attempt(
                        self.live, invalid, proof.project_id, proof.path, payload, 50
                    )
            with self.assertRaises(ProjectError):
                reserve_legacy_project_attempt(
                    self.live,
                    self.selected,
                    proof.project_id,
                    proof.path,
                    {**payload, "max_output_tokens": 50},
                    50,
                )
            current.return_value = replace(proof, workspace_id="other")
            with self.assertRaises(ProjectError):
                reserve_legacy_project_attempt(
                    self.live, self.selected, proof.project_id, proof.path, payload, 50
                )
            current.return_value = proof
            self.assertIsNone(
                reserve_legacy_project_attempt(
                    self.live,
                    replace(self.selected, kind="chatgpt"),
                    proof.project_id,
                    proof.path,
                    payload,
                    50,
                )
            )
            quota.assert_called_with(self.live, "owner", "personal")
            self.assertFalse(self.path.exists())
            self.auth.rollback()
            with self.assertRaises(ProjectError):
                reserve_legacy_project_attempt(
                    self.live, self.selected, proof.project_id, proof.path, payload, 50
                )
            self.assertFalse(self.path.exists())

    def test_native_project_claim_settles_without_current_scope_or_workspace(self):
        proof, payload = self._project_claim_fixture()
        with (
            patch("sigma.provider_native_claims.current_project_admission", return_value=proof),
            patch("sigma.provider_native_claims.locked_job_quota", return_value=self.quota),
        ):
            attempt = reserve_legacy_project_attempt(
                self.live, self.selected, proof.project_id, proof.path, payload, 50
            )
            unknown = reserve_legacy_project_attempt(
                self.live, self.selected, proof.project_id, proof.path, payload, 50
            )
            with self.assertRaises(cloud_research.CloudResearchUnavailable):
                reserve_legacy_project_attempt(
                    self.live, self.selected, proof.project_id, proof.path, payload, 50
                )
        assert attempt is not None and unknown is not None
        assert attempt.native_project_claim is not None
        self.assertIsNone(attempt.native_claim)
        self.assertEqual(
            (attempt.native_project_claim.job_id, attempt.native_project_claim.call_id),
            (attempt.job_id, attempt.call_id),
        )
        with self.assertRaises(cloud_research.CloudResearchUnavailable):
            cloud_research.finish_provider_attempt(
                replace(attempt, job_id=unknown.job_id, call_id=unknown.call_id)
            )
        self.assertEqual(attempt.native_project_claim.locator, proof.locator)
        self.assertEqual(attempt.native_funding, "sponsored")
        with cloud_research._transaction() as db:
            jobs = db.execute(
                "SELECT workspace_id,project_id,project_relpath,job_kind,session_slot FROM jobs"
            ).fetchall()
            self.assertEqual(
                [tuple(row) for row in jobs],
                [("workspace", proof.project_id, proof.locator, "auxiliary", 0)] * 2,
            )
            self.assertIsNone(
                db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='native_workspace_claims_v1'"
                ).fetchone()
            )
            with self.assertRaises(cloud_research.CloudResearchUnavailable):
                cloud_research._reject_claimed_provider_call(db, attempt.call_id)
        # No scope/role/credential or ambient workspace may be consulted.
        self.auth.rollback()
        attempt.dispatched = unknown.dispatched = True
        response = {"usage": {"input_tokens": 12, "output_tokens": 3}}
        with (
            patch(
                "sigma.provider_native_claims.locked_job_quota",
                side_effect=AssertionError("current quota lookup"),
            ),
            patch("sigma.research_sessions._estimate_cost", return_value=0.02),
        ):
            for _ in range(2):
                cloud_research.settle_provider_attempt(attempt, response)
                cloud_research.finish_provider_attempt(attempt)
            cloud_research.finish_provider_attempt(unknown)
            changed = replace(
                attempt,
                native_project_claim=replace(attempt.native_project_claim, locator="other"),
            )
            with self.assertRaises(cloud_research.CloudResearchUnavailable):
                cloud_research.finish_provider_attempt(changed)
            with self.assertRaises(cloud_research.CloudResearchUnavailable):
                cloud_research.settle_provider_attempt(
                    attempt, {"usage": {"input_tokens": 13, "output_tokens": 3}}
                )
        self.assertEqual(
            sorted(self.calls()), [("unknown", 0.1, 100), ("usage_estimated", 0.02, 15)]
        )
        with cloud_research._transaction() as db:
            db.execute(
                "UPDATE jobs SET project_relpath='tampered' WHERE session_id=?", (attempt.job_id,)
            )
        with self.assertRaises(cloud_research.CloudResearchUnavailable):
            cloud_research.finish_provider_attempt(attempt)

    def test_native_session_uses_existing_job_and_reserved_call_only(self):
        proof, _payload = self._project_claim_fixture()
        session_id, call_id, key = str(uuid4()), uuid4().hex, str(uuid4())
        proof = replace(proof, execution=ExecutionIdentity("session", session_id))
        Path(proof.path).mkdir()
        authority = Mock()
        authority.browser = BrowserAuthority("owner", "generation", "fixture")
        authority.selected = self.selected
        authority.project_id = proof.project_id
        authority.path = proof.path
        authority.execution = ExecutionIdentity("session", key)
        authority.registration.store.dispatch_fence.return_value = nullcontext()
        record = {
            "id": session_id,
            "project_id": proof.project_id,
            "project_path": proof.path,
            "idempotency_key": key,
            "mode": "chatgpt",
            "funding_source": "sponsored_chatgpt",
            "managed_native_execution": True,
            "cost_status": "available",
            "call_limit": 2,
            "maximum_estimated_cost_usd": 0.25,
            "duration_limit_minutes": 1,
        }
        with (
            patch(
                "sigma.provider_managed_legacy.current_native_selection",
                return_value=authority,
            ),
            patch.object(cloud_workspaces, "current", return_value=self.quota.workspace),
            patch.object(cloud_research, "_workspace_id", return_value="workspace"),
            patch("sigma.provider_lifecycle.role_fence", return_value=nullcontext(self.live)),
            patch("sigma.provider_lifecycle.locked_job_quota", return_value=self.quota),
            patch("sigma.provider_native_claims.locked_job_quota", return_value=self.quota),
            patch("sigma.provider_native_claims.current_project_admission", return_value=proof),
            patch(
                "sigma.cloud_sponsor.inference_provider",
                side_effect=AssertionError("ambient provider"),
            ),
            patch.object(
                cloud_research,
                "_spend_ceiling_decimal",
                side_effect=AssertionError("ambient allowance"),
            ),
        ):
            self.assertTrue(cloud_research.billing_enabled())
            cloud_research.prepare_job(record)
            self.assertTrue(cloud_research.claim_job(session_id))
            cloud_research.reserve_call(session_id, call_id, 0.1, 100)
            before = self.path.read_bytes()
            require_native_session_reservation(self.live, self.selected, session_id, call_id)
            self.assertEqual(self.path.read_bytes(), before)
            self.assertEqual(self.calls(), [("reserved", 0.1, 100)])
            with self.assertRaises(cloud_research.CloudResearchUnavailable):
                require_native_session_reservation(self.live, self.selected, session_id, "other")
            with (
                patch(
                    "sigma.provider_native_claims.locked_job_quota",
                    return_value=replace(self.quota, user_cap_units=1),
                ),
                self.assertRaises(cloud_research.CloudResearchUnavailable),
            ):
                require_native_session_reservation(self.live, self.selected, session_id, call_id)
            personal = replace(self.selected, kind="chatgpt")
            authority.selected = personal
            self.assertFalse(cloud_research.billing_enabled())
            with self.assertRaises(cloud_research.CloudResearchUnavailable):
                require_native_session_reservation(self.live, personal, session_id, call_id)
            cloud_research.mark_call_unknown(session_id, call_id)
            before = self.path.read_bytes()
            require_native_session_reservation(self.live, personal, session_id, uuid4().hex)
            self.assertEqual(self.path.read_bytes(), before)
            self.assertEqual(self.calls(), [("unknown", 0.1, 100)])

    def test_native_conversion_journal_original_receipt_and_replay(self):
        proof, payload = self._project_claim_fixture()
        context = json.dumps(
            {"source_format": "plain", "target_format": "markdown", "text": "Fixture source"}
        )
        payload = {**payload, "input": [{"role": "user", "content": context}]}
        authority = Mock()
        authority.browser = BrowserAuthority("owner", "generation", "fixture")
        authority.project_id = proof.project_id
        authority.path = proof.path
        raw = {
            "status": "completed",
            "model": self.selected.model,
            "usage": {"input_tokens": 12, "output_tokens": 3},
            "output": [
                {
                    "type": "message",
                    "content": [
                        {
                            "type": "output_text",
                            "text": json.dumps({"body": "Fixture result", "warnings": []}),
                        }
                    ],
                }
            ],
        }
        with (
            patch.object(cloud_workspaces, "current", return_value=self.quota.workspace),
            patch.object(
                text_conversion_requests, "project_write_lock", return_value=nullcontext()
            ),
            patch.object(text_conversion_requests, "_check_owner"),
            patch("sigma.provider_lifecycle.role_fence", return_value=nullcontext(self.live)),
            patch("sigma.provider_managed_legacy.current_native_selection", return_value=authority),
            patch("sigma.provider_native_claims.locked_job_quota", return_value=self.quota),
            patch("sigma.provider_native_claims.current_project_admission") as current,
            patch("sigma.research_sessions._estimate_cost", return_value=0.02),
        ):
            for kind in ("chatgpt_sponsored", "chatgpt"):
                with self.subTest(kind=kind):
                    selected = replace(self.selected, kind=kind)
                    operation_id = uuid4().hex
                    execution = ExecutionIdentity("text_conversion", operation_id)
                    current.return_value = replace(proof, execution=execution)
                    authority.execution, authority.selected = execution, selected
                    marker = {
                        "operation_id": operation_id,
                        "attempt_id": uuid4().hex,
                        "status": "pending",
                        "creator": "owner@example.invalid",
                        "owner": "owner",
                        "locator": proof.locator,
                        "project_id": proof.project_id,
                        "connection_id": selected.connection_id,
                        "family": "openai",
                        "model": selected.model,
                        "effort": selected.effort,
                        "scope": "session-transcript",
                        "strategy_id": None,
                        "session_id": "session",
                        "field_path": "field",
                        "qa_id": None,
                        "target": "markdown",
                        "source_format": "plain",
                        "source_digest": hashlib.sha256(b"Fixture source").hexdigest(),
                        "input_sha256": hashlib.sha256(context.encode()).hexdigest(),
                    }
                    authored = {
                        key: value
                        for key, value in marker.items()
                        if key
                        not in (
                            "operation_id",
                            "attempt_id",
                            "status",
                            "connection_id",
                            "family",
                            "model",
                            "effort",
                        )
                    }
                    verify = Mock()
                    self.assertIsNone(
                        text_conversion_requests.reserve(
                            proof.path, operation_id, marker, verify, native=True
                        )
                    )
                    with self.assertRaises(ProjectError):
                        text_conversion_requests.reserve(proof.path, operation_id, marker, verify)
                    with self.assertRaises(ProjectError):
                        text_conversion_requests.replay_completed(
                            proof.path, operation_id, authored, verify, browser=authority.browser
                        )
                    attempt = reserve_legacy_project_attempt(
                        self.live, selected, proof.project_id, proof.path, payload, 8000
                    )
                    if attempt is not None:
                        attempt.dispatched = True
                        cloud_research.settle_provider_attempt(attempt, raw)
                        cloud_research.finish_provider_attempt(attempt)
                    provenance = {
                        "provider": "openai",
                        "model": selected.model,
                        "reasoning_effort": selected.effort,
                    }
                    result = {
                        "body": "Fixture result",
                        "warnings": [],
                        "source_digest": marker["source_digest"],
                        "provenance": provenance,
                    }
                    publish = Mock(return_value=result)
                    self.assertEqual(
                        text_conversion_requests.complete_native(
                            proof.path,
                            marker,
                            publish,
                            verify,
                            attempt=attempt,
                            raw=raw,
                            payload=payload,
                            provenance=provenance,
                        ),
                        result,
                    )
                    before = self.path.read_bytes()
                    with patch.object(cloud_research, "_PROCESS_EPOCH", "historical-replay"):
                        self.assertEqual(
                            text_conversion_requests.replay_completed(
                                proof.path,
                                operation_id,
                                authored,
                                verify,
                                browser=authority.browser,
                            ),
                            result,
                        )
                    self.assertEqual(self.path.read_bytes(), before)
                    publish.assert_called_once_with()
                    # Request context and project membership remain unchanged.
                    # Expired/revoked live authority must fail before source or ledger reads.
                    for reason in (
                        "Provider session authorization changed.",
                        "Provider authorization revoked.",
                    ):
                        with (
                            patch(
                                "sigma.provider_lifecycle.role_fence",
                                side_effect=ProjectError(reason),
                            ),
                            self.assertRaises(ProjectError),
                        ):
                            text_conversion_requests.replay_completed(
                                proof.path,
                                operation_id,
                                authored,
                                verify,
                                browser=authority.browser,
                            )
                        self.assertEqual(self.path.read_bytes(), before)
                    with self.assertRaises(ProjectError):
                        text_conversion_requests.replay_completed(
                            proof.path,
                            operation_id,
                            {**authored, "creator": "different@example.invalid"},
                            verify,
                            browser=authority.browser,
                        )
                    self.assertEqual(self.path.read_bytes(), before)
                    with self.assertRaises(ProjectError):
                        text_conversion_requests.replay_completed(
                            proof.path,
                            operation_id,
                            {**authored, "scope": "project"},
                            verify,
                            browser=authority.browser,
                        )
                    with cloud_research._transaction() as db:
                        db.execute(
                            "UPDATE registered_text_conversion_v1 SET native_receipt_sha='bad' "
                            "WHERE operation_id=?",
                            (operation_id,),
                        )
                    with self.assertRaises(ProjectError):
                        text_conversion_requests.replay_completed(
                            proof.path, operation_id, authored, verify, browser=authority.browser
                        )
            self.assertEqual(self.calls(), [("usage_estimated", 0.02, 15)])
