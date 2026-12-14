"""Actual registered research auxiliary authority; offline claim and receipt only."""

import unittest
from contextlib import contextmanager
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Literal, TypedDict
from unittest.mock import patch
from uuid import uuid4

import test_provider_sponsored_route_1340 as sponsored_fixture

from sigma import (
    cloud_auth,
    cloud_research,
    cloud_workspaces,
    project_collaboration,
    projects,
    research_role_ingress,
)
from sigma import provider_settlement_proof as settlement
from sigma.inference_adapter import AttemptReceipt, Limits, UsageObservation
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_pricing import research_headroom_upper_bound
from sigma.provider_project_fence import ExecutionIdentity
from sigma.provider_registration import ExecutionBudget, ProviderRegistration
from sigma.provider_research_auxiliary import (
    ResearchAuxiliaryIntent,
    research_auxiliary_scope,
)
from sigma.provider_resolver import AttemptRequest
from sigma.provider_settlement_proof import (
    read_original_rekeyed_run_attempts,
    read_original_run_attempts,
    read_research_auxiliary_settlement,
    read_research_settlement,
)


class _ProofArgs(TypedDict):
    claim_id: str
    wire_sha256: str
    family: str
    model: str
    effort: str
    budget: tuple[int, int, Literal["all_provider", "metered"], Decimal | None]


class RegisteredAuxiliaryTests(unittest.IsolatedAsyncioTestCase):
    view: projects.ProjectView
    run_id: str
    registration: ProviderRegistration
    browser: BrowserAuthority
    owner: str

    asyncSetUp = sponsored_fixture.SponsoredRouteTests.asyncSetUp
    select = sponsored_fixture.SponsoredRouteTests.select
    wire = sponsored_fixture.SponsoredRouteTests.wire

    async def _prepare(self, budget=None):
        await self.select()
        if budget is None:
            budget = ExecutionBudget(
                4, 100000, Decimal("0.25"), "metered", Limits(10, 4096, 4096, 50)
            )
        jobs = self.registration.research_jobs(self.browser, budget=budget)
        record = {
            "id": self.run_id,
            "project_id": self.view.project.id,
            "project_path": self.view.path,
            "idempotency_key": "auxiliary-registry",
            "inference_admission_version": research_role_ingress.VERSION,
            "status": "interrupted",
        }
        if budget.cumulative_input_limit is not None:
            record["maximum_input_tokens_per_session"] = budget.cumulative_input_limit
        with cloud_research._transaction() as db:
            db.execute("DELETE FROM jobs WHERE session_id=?", (self.run_id,))
        self.assertTrue(jobs.prepare_and_claim(self.view.path, record, 1))
        return budget, jobs, record

    async def test_verified_budget_is_exact_read_only_and_rejects_cap_drift(self):
        budget, jobs, record = await self._prepare()
        before = self._ledger_snapshot()
        self.assertEqual(jobs.verified_budget(self.view.path, record), budget.auxiliary_budget())
        self.assertEqual(self._ledger_snapshot(), before)
        with cloud_research._transaction() as db:
            db.execute("UPDATE provider_job_caps_v1 SET call_limit=call_limit+1")
        tampered = self._ledger_snapshot()
        with self.assertRaisesRegex(projects.ProjectError, "budget changed"):
            jobs.verified_budget(self.view.path, record)
        self.assertEqual(self._ledger_snapshot(), tampered)
        with self.assertRaises(projects.ProjectError):
            jobs.verified_budget(self.view.path, {**record, "idempotency_key": "wrong"})
        self.assertEqual(self._ledger_snapshot(), tampered)

    async def test_registered_headroom_retains_unknown_and_preserves_next_pairs(self):
        limits = Limits(10, 4096, 4096, 50)
        tokens, dollars = research_headroom_upper_bound(limits, vertex_enabled=False)
        self.assertEqual(tokens, 4096 + 8192 + 50)
        self.assertEqual(dollars, Decimal("0.1561"))
        vertex_tokens, vertex_dollars = research_headroom_upper_bound(limits, vertex_enabled=True)
        self.assertGreater(vertex_tokens, tokens)
        self.assertGreater(vertex_dollars, dollars)
        budget = ExecutionBudget(5, 5 * tokens, 3 * dollars + Decimal("0.001"), "metered", limits)
        _, jobs, record = await self._prepare(budget)

        def headroom(required_calls=3):
            return jobs.auxiliary_headroom(self.view.path, record, required_calls=required_calls)

        before = self._ledger_snapshot()
        self.assertTrue(headroom())
        self.assertFalse(headroom(4))
        self.assertFalse(headroom(True))
        self.assertFalse(headroom(0))
        self.assertEqual(self._ledger_snapshot(), before)
        wrong = self.registration.research_jobs(self.browser, budget=replace(budget, call_limit=6))
        self.assertFalse(wrong.auxiliary_headroom(self.view.path, record, required_calls=3))
        self.assertFalse(
            jobs.auxiliary_headroom(
                self.view.path, {**record, "idempotency_key": "wrong"}, required_calls=3
            )
        )
        with projects.project_write_lock(self.view.path, advance_revision=False):
            self.assertFalse(headroom())

        settled = self._intent("settled-headroom")
        async with jobs.auxiliary_route(settled, verify_checkpoint=lambda: None) as route:
            lease = await route.authority.resolve(route.binding)
            await route.authority.before_dispatch(self.wire(route.binding), lease, "settled")
            reserved = self._ledger_snapshot()
            self.assertFalse(headroom())
            self.assertEqual(self._ledger_snapshot(), reserved)
            await route.authority.finish(
                route.binding,
                AttemptReceipt("terminal", UsageObservation(100, 10, 0, 0), 200),
                "settled",
            )
        known = self._ledger_snapshot()
        self.assertTrue(headroom())
        self.assertEqual(self._ledger_snapshot(), known)

        unknown = replace(self._intent("unknown-headroom"), purpose="obligation_curation")
        async with jobs.auxiliary_route(unknown, verify_checkpoint=lambda: None) as route:
            lease = await route.authority.resolve(route.binding)
            await route.authority.before_dispatch(self.wire(route.binding), lease, "unknown")
        retained = self._ledger_snapshot()
        self.assertFalse(headroom())
        self.assertTrue(headroom(2))
        self.assertEqual(self._ledger_snapshot(), retained)
        with cloud_research._transaction() as db:
            db.execute(
                "UPDATE provider_attempts_v1 SET conflict=1 WHERE attempt_id=?",
                (settled.attempt_id,),
            )
        conflicted = self._ledger_snapshot()
        self.assertFalse(headroom(1))
        self.assertEqual(self._ledger_snapshot(), conflicted)
        jobs.finish(self.view.path, record)
        self.assertFalse(headroom(1))

    def _intent(self, task):
        return ResearchAuxiliaryIntent(
            self.view.path,
            self.view.project.id,
            self.run_id,
            task,
            uuid4().hex,
            "reference_compiler",
            "a" * 64,
        )

    def _ledger_snapshot(self):
        with cloud_research._transaction() as db:
            return tuple(
                tuple(tuple(row) for row in db.execute(query))
                for query in (
                    "SELECT * FROM calls ORDER BY call_id",
                    "SELECT * FROM provider_attempts_v1 ORDER BY attempt_id",
                    "SELECT * FROM provider_receipt_evidence_v1 ORDER BY attempt_id,digest",
                    "SELECT * FROM provider_binding_evidence_v1 ORDER BY attempt_id",
                    "SELECT * FROM provider_job_caps_v1 ORDER BY job_id",
                )
            )

    async def test_registered_auxiliary_claim_rechecks_checkpoint_and_revocation(self):
        budget, jobs, record = await self._prepare()
        checkpoint = True

        def verify():
            if not checkpoint:
                raise projects.ProjectError("Saved auxiliary checkpoint changed.")

        def lifecycle(intent):
            return self.registration.research_auxiliary_lifecycle(
                self.browser, budget, intent, verify_checkpoint=verify
            )

        before = self._ledger_snapshot()
        async with lifecycle(self._intent("stale")) as route:
            lease = await route.authority.resolve(route.binding)
            checkpoint = False
            with self.assertRaisesRegex(projects.ProjectError, "checkpoint changed"):
                await route.authority.before_dispatch(self.wire(route.binding), lease, "stale")
        self.assertEqual(self._ledger_snapshot(), before)
        checkpoint = True
        async with lifecycle(self._intent("accepted")) as route:
            lease = await route.authority.resolve(route.binding)
            await route.authority.before_dispatch(self.wire(route.binding), lease, "accepted")
            await route.authority.finish(
                route.binding,
                AttemptReceipt("terminal", UsageObservation(100, 10, 0, 0)),
                "accepted",
            )
        after_accepted = self._ledger_snapshot()
        self.assertEqual(after_accepted[-1], before[-1])
        async with lifecycle(self._intent("revoked")) as route:
            lease = await route.authority.resolve(route.binding)
            with cloud_auth._db(cloud_auth.config()) as db:
                db.execute("DELETE FROM sessions WHERE subject=?", (self.owner,))
            with self.assertRaises(projects.ProjectError):
                await route.authority.before_dispatch(self.wire(route.binding), lease, "revoked")
        self.assertEqual(self._ledger_snapshot(), after_accepted)
        jobs.finish(self.view.path, record)
        with cloud_research._transaction() as db:
            row = db.execute(
                "SELECT p.state,c.status,p.observed_input,p.observed_output,"
                "r.input_tokens,r.output_tokens,p.charged_units "
                "FROM provider_attempts_v1 p JOIN calls c ON c.call_id=p.attempt_id "
                "JOIN provider_receipt_evidence_v1 r ON r.attempt_id=p.attempt_id "
                "AND r.digest=p.receipt_digest WHERE p.job_id=?",
                (self.run_id,),
            ).fetchone()
            self.assertEqual(tuple(row)[:6], ("settled", "usage_estimated", 100, 10, 100, 10))
            self.assertGreater(row[6], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 1)
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM admitted_research_auxiliary_intents_v1 WHERE closed=1"
                ).fetchone()[0],
                3,
            )

    async def test_closed_auxiliary_receipt_proof_is_not_role_proof(self):
        budget, jobs, record = await self._prepare()
        intent = self._intent("compiler-proof")

        def verify():
            return None

        def lifecycle(task):
            return self.registration.research_auxiliary_lifecycle(
                self.browser, budget, task, verify_checkpoint=verify
            )

        async with lifecycle(intent) as route:
            binding = route.binding
            wire = self.wire(binding)
            lease = await route.authority.resolve(binding)
            await route.authority.before_dispatch(wire, lease, "compiler-claim")
            receipt = AttemptReceipt("terminal", UsageObservation(100, 10, 0, 0), 200)
            await route.authority.finish(binding, receipt, "compiler-claim")
            kwargs: _ProofArgs = {
                "claim_id": "compiler-claim",
                "wire_sha256": wire.body_sha256,
                "family": binding.family,
                "model": binding.model,
                "effort": binding.effort,
                "budget": budget.auxiliary_budget(),
            }
            self.assertIsNone(read_research_auxiliary_settlement(intent, **kwargs))
        before = self._ledger_snapshot()
        proof = read_research_auxiliary_settlement(intent, **kwargs)
        assert proof is not None
        self.assertEqual(proof.usage, receipt.usage)
        self.assertEqual(proof.funding, binding.funding)
        self.assertEqual(proof.claim_id, "compiler-claim")
        self.assertIsNone(
            read_research_settlement(
                path=intent.path,
                project_id=intent.project_id,
                session_id=intent.session_id,
                attempt_id=intent.attempt_id,
                **kwargs,
            )
        )
        for other in (
            replace(intent, task_id="other-task"),
            replace(intent, purpose="obligation_curation"),
            replace(intent, context_sha256="b" * 64),
            replace(intent, attempt_id=uuid4().hex),
            replace(intent, session_id="other-session"),
            replace(intent, project_id="other-project"),
        ):
            with self.subTest(other=other):
                self.assertIsNone(read_research_auxiliary_settlement(other, **kwargs))
        wrong_claim = kwargs.copy()
        wrong_claim["claim_id"] = "different-claim"
        self.assertIsNone(read_research_auxiliary_settlement(intent, **wrong_claim))
        wrong_budget = kwargs.copy()
        wrong_budget["budget"] = replace(budget, call_limit=5).auxiliary_budget()
        self.assertIsNone(read_research_auxiliary_settlement(intent, **wrong_budget))
        self.assertEqual(self._ledger_snapshot(), before)

        unknown = self._intent("unknown-proof")
        async with lifecycle(unknown) as route:
            binding = route.binding
            wire = self.wire(binding)
            lease = await route.authority.resolve(binding)
            await route.authority.before_dispatch(wire, lease, "unknown-claim")
        unknown_kwargs: _ProofArgs = {
            **kwargs,
            "claim_id": "unknown-claim",
            "wire_sha256": wire.body_sha256,
            "family": binding.family,
            "model": binding.model,
            "effort": binding.effort,
        }
        retained = self._ledger_snapshot()
        self.assertIsNone(read_research_auxiliary_settlement(unknown, **unknown_kwargs))
        self.assertEqual(self._ledger_snapshot(), retained)
        jobs.finish(self.view.path, record)
        self.assertEqual(read_research_auxiliary_settlement(intent, **kwargs), proof)
        self.assertIsNone(read_research_auxiliary_settlement(unknown, **unknown_kwargs))
        original = read_original_run_attempts(
            project_id=self.view.project.id,
            session_id=self.run_id,
            idempotency_key="auxiliary-registry",
        )
        assert original is not None
        self.assertFalse(original.clean)
        self.assertEqual({item.state for item in original.attempts}, {"settled", "unknown"})

    async def test_original_run_proof_includes_auxiliary_and_missing_evidence(self):
        _, jobs, record = await self._prepare()
        intent = self._intent("original-run")
        async with jobs.auxiliary_route(intent, verify_checkpoint=lambda: None) as route:
            binding = route.binding
            lease = await route.authority.resolve(binding)
            await route.authority.before_dispatch(self.wire(binding), lease, "original")
            await route.authority.finish(
                binding,
                AttemptReceipt("terminal", UsageObservation(100, 10, 0, 0), 200),
                "original",
            )
        args = {
            "project_id": self.view.project.id,
            "session_id": self.run_id,
            "idempotency_key": "auxiliary-registry",
        }
        copied_root = {"session_id": self.run_id, "project_id": self.view.project.id}
        active = read_original_run_attempts(**args)
        assert active is not None
        self.assertFalse(active.clean)
        self.assertEqual(read_original_rekeyed_run_attempts(**copied_root), active)
        jobs.finish(self.view.path, record)
        before = self._ledger_snapshot()
        with (
            projects.project_write_lock(self.view.path, advance_revision=False),
            patch.object(cloud_auth, "current_principal", return_value=None),
        ):
            proof = read_original_run_attempts(**args)
            self.assertEqual(read_original_rekeyed_run_attempts(**copied_root), proof)
        assert proof is not None
        self.assertTrue(proof.clean)
        self.assertFalse(hasattr(proof, "idempotency_key"))
        self.assertIsNone(
            read_original_rekeyed_run_attempts(**{**copied_root, "project_id": "wrong"})
        )
        self.assertIsNone(
            read_original_rekeyed_run_attempts(**{**copied_root, "session_id": uuid4().hex})
        )
        self.assertEqual(len(proof.attempts), 1)
        original_attempt = proof.attempts[0]
        self.assertEqual(original_attempt.attempt_id, intent.attempt_id)
        self.assertEqual(original_attempt.auxiliary_purpose, intent.purpose)
        self.assertEqual(original_attempt.auxiliary_task_id, intent.task_id)
        self.assertEqual(original_attempt.auxiliary_context_sha256, intent.context_sha256)
        settled = original_attempt.settlement
        assert settled is not None
        self.assertEqual(settled.funding, binding.funding)
        self.assertEqual(settled.usage.input_tokens, 100)
        with cloud_research._transaction() as db:
            held = db.execute(
                "SELECT held_units FROM provider_attempts_v1 WHERE attempt_id=?",
                (intent.attempt_id,),
            ).fetchone()[0]
        self.assertEqual(settled.reserved_liability_units, held)
        with cloud_research._transaction() as db:
            workspace_id = db.execute(
                "SELECT workspace_id FROM admitted_research_jobs_v1 WHERE session_id=?",
                (self.run_id,),
            ).fetchone()[0]
        self.assertEqual(
            read_original_rekeyed_run_attempts(**copied_root, required_workspace_id=workspace_id),
            proof,
        )
        for invalid_workspace in ("different-workspace", ""):
            self.assertIsNone(
                read_original_rekeyed_run_attempts(
                    **copied_root, required_workspace_id=invalid_workspace
                )
            )
        self.assertIsNone(read_original_run_attempts(**{**args, "idempotency_key": "wrong"}))
        self.assertEqual(self._ledger_snapshot(), before)
        self.assertIsNone(read_original_run_attempts(**{**args, "project_id": "wrong"}))

        with cloud_research._transaction() as db:
            generation = db.execute(
                "SELECT session_generation FROM provider_binding_evidence_v1 WHERE attempt_id=?",
                (intent.attempt_id,),
            ).fetchone()[0]
            db.execute(
                "UPDATE provider_binding_evidence_v1 SET session_generation='' WHERE attempt_id=?",
                (intent.attempt_id,),
            )
        missing_binding = read_original_run_attempts(**args)
        assert missing_binding is not None
        self.assertFalse(missing_binding.clean)
        self.assertEqual(missing_binding.attempts[0].state, "unverified")
        with cloud_research._transaction() as db:
            db.execute(
                "UPDATE provider_binding_evidence_v1 SET session_generation=? WHERE attempt_id=?",
                (generation, intent.attempt_id),
            )
            orphan = uuid4().hex
            db.execute(
                "INSERT INTO admitted_research_auxiliary_intents_v1 "
                "(attempt_id,session_id,owner,workspace_id,project_id,locator,task_id,"
                "purpose,context_sha256,process_epoch,closed) "
                "SELECT ?,session_id,owner,workspace_id,project_id,locator,?,"
                "purpose,context_sha256,process_epoch,1 "
                "FROM admitted_research_auxiliary_intents_v1 WHERE attempt_id=?",
                (orphan, "orphan-task", intent.attempt_id),
            )
        orphaned = read_original_run_attempts(**args)
        assert orphaned is not None
        self.assertFalse(orphaned.clean)
        self.assertEqual(
            {attempt.attempt_id: attempt.state for attempt in orphaned.attempts},
            {intent.attempt_id: "settled", orphan: "unverified"},
        )
        with cloud_research._transaction() as db:
            db.execute(
                "DELETE FROM admitted_research_auxiliary_intents_v1 WHERE attempt_id=?", (orphan,)
            )
        self.assertEqual(read_original_run_attempts(**args), proof)
        with cloud_research._transaction() as db:
            db.execute(
                "DELETE FROM provider_receipt_evidence_v1 WHERE attempt_id=?",
                (intent.attempt_id,),
            )
        missing = read_original_run_attempts(**args)
        assert missing is not None
        self.assertFalse(missing.clean)
        self.assertEqual(missing.attempts[0].state, "unverified")
        self.assertIsNone(missing.attempts[0].settlement)
        self.assertEqual(read_original_rekeyed_run_attempts(**copied_root), missing)

    async def test_rekeyed_root_rejects_orphan_and_conflicting_original_identity(self):
        _, jobs, record = await self._prepare()
        intent = self._intent("root")
        async with jobs.auxiliary_route(intent, verify_checkpoint=lambda: None) as route:
            binding = route.binding
            lease = await route.authority.resolve(binding)
            await route.authority.before_dispatch(self.wire(binding), lease, "root")
            await route.authority.finish(
                binding,
                AttemptReceipt("terminal", UsageObservation(100, 10, 0, 0), 200),
                "root",
            )
        jobs.finish(self.view.path, record)
        args = {"session_id": self.run_id, "project_id": self.view.project.id}
        proof = read_original_rekeyed_run_attempts(**args)
        assert proof is not None
        self.assertTrue(proof.clean)
        with cloud_research._transaction() as db:
            db.execute(
                "UPDATE jobs SET idempotency_key='conflicting-key' WHERE session_id=?",
                (self.run_id,),
            )
        before = self._ledger_snapshot()
        self.assertIsNone(read_original_rekeyed_run_attempts(**args))
        self.assertEqual(self._ledger_snapshot(), before)
        with cloud_research._transaction() as db:
            db.execute(
                "UPDATE jobs SET idempotency_key=? WHERE session_id=?",
                (record["idempotency_key"], self.run_id),
            )
        self.assertEqual(read_original_rekeyed_run_attempts(**args), proof)
        with cloud_research._transaction() as db:
            db.execute("DELETE FROM admitted_research_jobs_v1 WHERE session_id=?", (self.run_id,))
        before = self._ledger_snapshot()
        self.assertIsNone(read_original_rekeyed_run_attempts(**args))
        self.assertEqual(self._ledger_snapshot(), before)

    async def test_original_run_rejects_corrupted_aggregate_envelopes(self):
        # Uses the integrated registration path so the cap must be propagated
        # to the funded lifecycle and both physical claim factories.
        budget = ExecutionBudget(
            4,
            100000,
            Decimal("0.25"),
            "metered",
            Limits(10, 4096, 4096, 50),
            cumulative_input_limit=50000,
        )
        _, jobs, record = await self._prepare(budget)
        for index in range(2):
            intent = self._intent(f"aggregate-{index}")
            async with jobs.auxiliary_route(intent, verify_checkpoint=lambda: None) as route:
                binding = route.binding
                lease = await route.authority.resolve(binding)
                await route.authority.before_dispatch(self.wire(binding), lease, f"claim-{index}")
                await route.authority.finish(
                    binding,
                    AttemptReceipt("terminal", UsageObservation(8000, 50, 0, 0), 200),
                    f"claim-{index}",
                )
        jobs.finish(self.view.path, record)
        args = {
            "project_id": self.view.project.id,
            "session_id": self.run_id,
            "idempotency_key": "auxiliary-registry",
        }
        proof = read_original_run_attempts(**args)
        assert proof is not None
        self.assertTrue(proof.clean)
        self.assertEqual(proof.cumulative_input_limit, 50000)
        self.assertEqual(len(proof.attempts), 2)
        with cloud_research._transaction() as db:
            original_cap = tuple(
                db.execute(
                    "SELECT call_limit,token_limit,cost_limit_units FROM provider_job_caps_v1"
                ).fetchone()
            )
            bounds = db.execute(
                "SELECT input_bound,output_bound,held_units FROM provider_attempts_v1"
            ).fetchall()
            single_input = max(row[0] for row in bounds)
            single_tokens = max(row[0] + row[1] for row in bounds)
            single_charge = max(row[2] for row in bounds)
        # Each reduced cap permits either attempt in isolation but not both.
        self.assertLess(single_input, 16000)
        self.assertLess(single_tokens, 16100)
        charges = [attempt.settlement for attempt in proof.attempts]
        assert all(item is not None for item in charges)
        total_charge = sum(item.charged_units or 0 for item in charges if item is not None)
        self.assertLess(single_charge, total_charge)

        def snapshot():
            with cloud_research._transaction() as db:
                return tuple(
                    tuple(tuple(row) for row in db.execute(query))
                    for query in (
                        "SELECT * FROM calls ORDER BY call_id",
                        "SELECT * FROM provider_attempts_v1 ORDER BY attempt_id",
                        "SELECT * FROM provider_receipt_evidence_v1 ORDER BY attempt_id,digest",
                        "SELECT * FROM provider_job_caps_v1",
                        "SELECT * FROM provider_job_input_caps_v1",
                        "SELECT * FROM provider_job_input_policy_v1",
                    )
                )

        def assert_rejected_without_mutation():
            before = snapshot()
            with patch.object(cloud_auth, "current_principal", return_value=None):
                self.assertIsNone(read_original_run_attempts(**args))
            self.assertEqual(snapshot(), before)

        for column, reduced, original in (
            ("call_limit", 1, original_cap[0]),
            ("token_limit", single_tokens, original_cap[1]),
            ("cost_limit_units", single_charge, original_cap[2]),
        ):
            with self.subTest(column=column):
                with cloud_research._transaction() as db:
                    db.execute(f"UPDATE provider_job_caps_v1 SET {column}=?", (reduced,))
                assert_rejected_without_mutation()
                with cloud_research._transaction() as db:
                    db.execute(f"UPDATE provider_job_caps_v1 SET {column}=?", (original,))
        with cloud_research._transaction() as db:
            db.execute("UPDATE provider_job_input_caps_v1 SET input_limit=?", (single_input,))
            db.execute("UPDATE provider_job_input_policy_v1 SET input_limit=?", (single_input,))
        assert_rejected_without_mutation()
        with cloud_research._transaction() as db:
            db.execute("UPDATE provider_job_input_caps_v1 SET input_limit=50000")
        assert_rejected_without_mutation()  # conflicting markers
        with cloud_research._transaction() as db:
            db.execute("UPDATE provider_job_input_policy_v1 SET input_limit=50000")
        self.assertEqual(read_original_run_attempts(**args), proof)
        with cloud_research._transaction() as db:
            db.execute("DELETE FROM provider_job_input_policy_v1")
        assert_rejected_without_mutation()  # positive cap without freeze evidence

    async def test_funded_job_auxiliary_ports_use_original_registered_cap(self):
        budget, jobs, record = await self._prepare()
        intent = self._intent("funded-port")

        def verify():
            return None

        async with jobs.auxiliary_route(intent, verify_checkpoint=verify) as route:
            binding = route.binding
            wire = self.wire(binding)
            lease = await route.authority.resolve(binding)
            await route.authority.before_dispatch(wire, lease, "funded-port")
            receipt = AttemptReceipt("terminal", UsageObservation(100, 10, 0, 0), 200)
            await route.authority.finish(binding, receipt, "funded-port")

            def read(authority, task):
                return authority.auxiliary_settlement(
                    task,
                    claim_id="funded-port",
                    wire_sha256=wire.body_sha256,
                    family=binding.family,
                    model=binding.model,
                    effort=binding.effort,
                )

            self.assertIsNone(read(jobs, intent))
        before = self._ledger_snapshot()
        proof = read(jobs, intent)
        assert proof is not None
        self.assertEqual(proof.usage, receipt.usage)
        self.assertEqual(proof.funding, binding.funding)
        wrong = self.registration.research_jobs(self.browser, budget=replace(budget, call_limit=5))
        self.assertIsNone(read(wrong, intent))
        self.assertIsNone(read(jobs, replace(intent, task_id="another-task")))
        with self.assertRaisesRegex(projects.ProjectError, "budget changed"):
            async with wrong.auxiliary_route(self._intent("wrong-cap"), verify_checkpoint=verify):
                self.fail("Changed budget cannot enter the auxiliary lifecycle")
        self.assertEqual(self._ledger_snapshot(), before)
        jobs.finish(self.view.path, record)
        self.assertEqual(read(jobs, intent), proof)

        # A historical read must resolve project identity before the auth
        # writer lock; it must never nest inside the domain write transaction.
        role_active = False
        original_fence = settlement.role_fence
        original_inspect = projects.inspect_project

        @contextmanager
        def fenced(browser):
            nonlocal role_active
            with original_fence(browser) as live:
                role_active = True
                try:
                    yield live
                finally:
                    role_active = False

        def inspect(path):
            self.assertFalse(role_active)
            return original_inspect(path)

        with (
            patch.object(settlement, "role_fence", fenced),
            patch.object(projects, "inspect_project", side_effect=inspect),
        ):
            self.assertEqual(read(jobs, intent), proof)
            with projects.project_write_lock(self.view.path, advance_revision=False):
                self.assertIsNone(read(jobs, intent))
        with cloud_auth._db(cloud_auth.config()) as db:
            db.execute("DELETE FROM sessions WHERE subject=?", (self.owner,))
        self.assertIsNone(read(jobs, intent))
        self.assertEqual(self._ledger_snapshot(), before)

    async def test_shared_historical_reader_orders_cold_acl_before_auth(self):
        _, jobs, record = await self._prepare()
        intent = self._intent("shared-order")
        async with jobs.auxiliary_route(intent, verify_checkpoint=lambda: None) as route:
            binding = route.binding
            wire = self.wire(binding)
            lease = await route.authority.resolve(binding)
            await route.authority.before_dispatch(wire, lease, "shared-order")
            await route.authority.finish(
                binding,
                AttemptReceipt("terminal", UsageObservation(100, 10, 0, 0), 200),
                "shared-order",
            )
        jobs.finish(self.view.path, record)

        # Move the isolated fixture to a sibling workspace and update only
        # its durable locator/ACL metadata, modelling historical shared access.
        workspace = cloud_workspaces.current()
        assert workspace is not None
        owner_path = workspace.path / ("a" * 32)
        actor_path = workspace.path / ("b" * 32)
        owner_path.mkdir()
        actor_path.mkdir()
        old_path = Path(intent.path)
        new_path = owner_path / old_path.name
        old_path.rename(new_path)
        shared = replace(intent, path=str(new_path))
        locator = "@shared/" + new_path.relative_to(workspace.path).as_posix()
        with project_collaboration._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "INSERT INTO shared_projects "
                "(path,project_id,owner_hash,owner_email,model,thinking,last_writer,updated_at) "
                "SELECT ?,project_id,'other-owner','other@example.invalid',model,thinking,"
                "last_writer,updated_at FROM shared_projects WHERE path=?",
                (str(new_path), intent.path),
            )
            db.execute(
                "INSERT INTO shared_collaborators(path,email,added_by) VALUES(?,?,?)",
                (str(new_path), workspace.email, "other@example.invalid"),
            )
            db.commit()
        with cloud_research._transaction() as db:
            db.execute(
                "UPDATE jobs SET project_relpath=? WHERE session_id=?", (locator, self.run_id)
            )
            db.execute(
                "UPDATE admitted_research_jobs_v1 SET project_relpath=? WHERE session_id=?",
                (locator, self.run_id),
            )
            db.execute(
                "UPDATE admitted_research_auxiliary_intents_v1 SET locator=? WHERE attempt_id=?",
                (locator, intent.attempt_id),
            )
        token = cloud_workspaces.bind_workspace(replace(workspace, path=actor_path))
        try:
            before = self._ledger_snapshot()
            role_active = False
            original_fence = settlement.role_fence
            original_db = project_collaboration._db
            acl_checks = 0

            @contextmanager
            def fenced(browser):
                nonlocal role_active
                with original_fence(browser) as live:
                    role_active = True
                    try:
                        yield live
                    finally:
                        role_active = False

            @contextmanager
            def acl():
                nonlocal acl_checks
                self.assertFalse(role_active)
                acl_checks += 1
                with original_db() as db:
                    yield db

            def read():
                return jobs.auxiliary_settlement(
                    shared,
                    claim_id="shared-order",
                    wire_sha256=wire.body_sha256,
                    family=binding.family,
                    model=binding.model,
                    effort=binding.effort,
                )

            with (
                patch.object(settlement, "role_fence", fenced),
                patch.object(project_collaboration, "_db", acl),
                patch.object(project_collaboration, "_SCHEMA_READY", set()),
            ):
                proof = read()
                assert proof is not None
                self.assertGreater(acl_checks, 1)
                with original_db() as db:
                    db.execute("DELETE FROM shared_collaborators WHERE path=?", (str(new_path),))
                    db.commit()
                self.assertIsNone(read())
            self.assertEqual(self._ledger_snapshot(), before)
        finally:
            cloud_workspaces.reset(token)

    async def test_worker_exit_closes_orphan_and_preserves_unknown(self):
        budget, jobs, record = await self._prepare()
        intent = self._intent("orphan")
        unsent = self._intent("unsent")

        def verify():
            return None

        # Simulate a process-local interrupted scope, before its Python finally.
        scope = research_auxiliary_scope(
            self.browser,
            intent,
            budget=budget.auxiliary_budget(),
            funding="sponsored",
            verify_checkpoint=verify,
        )
        scope.__enter__()
        unsent_scope = research_auxiliary_scope(
            self.browser,
            unsent,
            budget=budget.auxiliary_budget(),
            funding="sponsored",
            verify_checkpoint=verify,
        )
        unsent_scope.__enter__()
        route = await self.registration._resolver(self.browser).route(
            AttemptRequest(
                intent.project_id,
                intent.path,
                intent.session_id,
                intent.session_id,
                budget.call_limit,
                budget.token_limit,
                budget.cost_limit,
                budget.cost_scope,
                ExecutionIdentity("session", intent.session_id),
                intent.attempt_id,
            ),
            require_intent=lambda binding: verify(),
            research_auxiliary=intent,
        )
        lease = await route.authority.resolve(route.binding)
        await route.authority.before_dispatch(self.wire(route.binding), lease, "orphan")
        with cloud_research._transaction() as db:
            hold = tuple(
                db.execute(
                    "SELECT held_units,token_hold,binding_digest FROM provider_attempts_v1"
                ).fetchone()
            )
        caps = self._ledger_snapshot()[-1]
        jobs.finish(self.view.path, record)
        with cloud_research._transaction() as db:
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM admitted_research_auxiliary_intents_v1 WHERE closed=1"
                ).fetchone()[0],
                2,
            )
            self.assertEqual(db.execute("SELECT status FROM calls").fetchone()[0], "unknown")
            self.assertEqual(
                db.execute("SELECT state FROM provider_attempts_v1").fetchone()[0], "unknown"
            )
        self.assertTrue(jobs.prepare_and_claim(self.view.path, record, 1))
        with cloud_research._transaction() as db:
            self.assertEqual(
                tuple(
                    db.execute(
                        "SELECT held_units,token_hold,binding_digest FROM provider_attempts_v1"
                    ).fetchone()
                ),
                hold,
            )
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 1)
        self.assertEqual(self._ledger_snapshot()[-1], caps)
        with self.assertRaisesRegex(projects.ProjectError, "claim identity changed"):
            await route.authority.before_dispatch(self.wire(route.binding), lease, "escaped")
        with self.assertRaisesRegex(projects.ProjectError, "closure identity changed"):
            scope.__exit__(None, None, None)
        with self.assertRaisesRegex(projects.ProjectError, "closure identity changed"):
            unsent_scope.__exit__(None, None, None)
        with self.assertRaisesRegex(projects.ProjectError, "task already registered"):
            async with self.registration.research_auxiliary_lifecycle(
                self.browser, budget, unsent, verify_checkpoint=verify
            ):
                self.fail("Worker exit cannot recycle an unsent task")
        jobs.finish(self.view.path, record)


if __name__ == "__main__":
    unittest.main()
