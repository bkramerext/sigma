"""Offline actual signed-in sponsored selection, route and claim regressions."""

import asyncio
import hashlib
import json
import os
import tempfile
import time
import unittest
from contextlib import contextmanager
from dataclasses import replace
from decimal import Decimal, localcontext
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi import FastAPI
from pydantic import BaseModel

from sigma import (
    cloud_auth,
    cloud_research,
    cloud_workspaces,
    login_sessions,
    openai_connection,
    paper_inference,
    project_collaboration,
    projects,
    proposals,
    provider_resolver,
    research_role_ingress,
    research_role_scheduler,
    research_sessions,
    strategy_inference_ingress,
)
from sigma.context_optimization import OptimizationConfig
from sigma.inference_adapter import (
    AttemptReceipt,
    CredentialLease,
    Limits,
    UsageObservation,
    WireAdmission,
    dispatch_openai,
)
from sigma.provider_admission import _binding_json, _units, historical_binding
from sigma.provider_inventory import make_snapshot_fence, opaque_connection_id
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_project_fence import ExecutionIdentity, execution_locator
from sigma.provider_registration import ExecutionBudget, ProviderRegistration
from sigma.provider_resolver import AttemptRequest, RouteResolver, reviewed_policy
from sigma.provider_router import VerifiedSession, _authorized, _inventory
from sigma.research_role_scheduler import RoleIdentity


class SponsoredRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        env = patch.dict(
            os.environ,
            {
                "SIGMA_CLOUD_AUTH_ENABLED": "1",
                "SIGMA_CLOUD_AUTH_LOCAL": "1",
                "SIGMA_CLOUD_AUTH_HOME": str(root / "auth"),
                "SIGMA_CLOUD_PUBLIC_ORIGIN": "http://localhost:9999",
                "SIGMA_CLOUD_ADMIN_CONTACT_EMAIL": "admin@example.invalid",
                "SIGMA_CLOUD_SPONSORED_ENABLED": "1",
                "SIGMA_CLOUD_INFERENCE_PROVIDER": "api_key",
                "SIGMA_CLOUD_OPENAI_API_KEY": "fixture-provider-key-123456789",
                "SIGMA_CLOUD_GLOBAL_SPEND_CEILING_USD": "10",
                "SIGMA_CLOUD_USER_SPEND_CEILING_USD": "5",
                "SIGMA_CLOUD_USER_TOKEN_BUDGET": "1000000",
                "SIGMA_MOCK_AUTH": "0",
                "SIGMA_AUTH_HOME": str(root / "credential-store"),
            },
            clear=True,
        )
        env.start()
        self.addCleanup(env.stop)
        self.raw = uuid4().hex
        self.owner = "signed-in-owner"
        self.email = "member@example.invalid"
        cfg = cloud_auth.config()
        assert cfg.database is not None and not cfg.error
        with cloud_auth._db(cfg) as db:
            db.execute(
                "INSERT INTO grants(kind,value,role,active,updated_at) VALUES ('email',?,'member',1,?)",
                (self.email, cloud_auth._now()),
            )
            login_sessions.issue(
                db, self.raw, self.owner, self.email, cloud_auth._now(), persistent=True
            )
        self.browser = BrowserAuthority.verify(self.raw)
        self.principal = cloud_auth.resolve_session(self.raw)
        assert self.principal is not None
        workspace = cloud_workspaces.Workspace(
            "workspace", "owner-hash", root, self.email, self.owner
        )
        token = cloud_workspaces.bind_workspace(workspace)
        self.addCleanup(cloud_workspaces.reset, token)
        for target, name, value in (
            (cloud_auth, "current_principal", self.principal),
            (cloud_workspaces, "storage_root", root),
        ):
            fixture = patch.object(target, name, return_value=value)
            fixture.start()
            self.addCleanup(fixture.stop)
        key = hashlib.sha256(
            ("api_key" + os.environ["SIGMA_CLOUD_OPENAI_API_KEY"]).encode()
        ).hexdigest()
        state = openai_connection._CredentialState(
            result={"status": "connected", "checked_at": "fixture", "ttl_seconds": 300},
            checked_at=time.monotonic(),
            known={"gpt-6.1-sol"},
            last_verified_at=time.monotonic(),
        )
        cache = patch.dict(openai_connection._credential_states, {key: state}, clear=True)
        cache.start()
        self.addCleanup(cache.stop)
        network = patch.object(
            openai_connection, "_check", side_effect=AssertionError("No provider network call")
        )
        network.start()
        self.addCleanup(network.stop)
        self.view = projects.initialize_project(
            root / "fixture.sigma", "Fixture", "Question", research_mode="mathematical"
        )
        project_collaboration.register_owner(self.view)
        self.run_id = str(uuid4())
        project_collaboration.reserve_execution_run(
            self.view.path, "session", self.run_id, 0, model="gpt-6.1-sol", thinking="high"
        )
        project_collaboration.note_execution_artifact_author(
            self.view.path, "session", self.run_id, self.run_id
        )
        locator = execution_locator(self.browser, self.view.path)
        with cloud_research._transaction() as db:
            now = cloud_research._now()
            db.execute(
                "INSERT INTO jobs(session_id,workspace_id,project_id,idempotency_key,"
                "status,created_at,updated_at,project_relpath,process_epoch,job_kind)"
                " VALUES(?,?,?,?,'running',?,?,?,?,'research')",
                (
                    self.run_id,
                    "workspace",
                    self.view.project.id,
                    "fixture",
                    now,
                    now,
                    locator,
                    cloud_research._PROCESS_EPOCH,
                ),
            )
        self.registration = ProviderRegistration(root)
        self.store = self.registration.store
        self.snapshot = make_snapshot_fence(self.browser, self.registration.cache)
        self.session = VerifiedSession(self.owner, self.browser.generation)
        self.connection = opaque_connection_id(
            self.owner, "chatgpt_sponsored", "cloud_service_api_key:owner-hash"
        )
        self.resolver = RouteResolver(
            self.browser,
            self.store,
            self.snapshot,
            lambda request, wire, principal: reviewed_policy(
                self.browser, request, wire, principal
            ),
        )
        self.request = AttemptRequest(
            self.view.project.id,
            self.view.path,
            self.run_id,
            self.run_id,
            10,
            100000,
            Decimal("0.25"),
            "metered",
            ExecutionIdentity("session", self.run_id),
        )

    async def select(self):
        async with self.snapshot(self.session, self.connection) as snapshot:
            inventory = _inventory(self.store, self.session, snapshot)
            self.assertEqual(inventory["effective_connection_id"], self.connection)
            assert snapshot.scope is not None
            capability, evidence = next(
                pair for pair in snapshot.models if pair[0].model_id == "gpt-6.1-sol"
            )
            result = self.store.mutate(
                self.owner,
                self.browser.generation,
                str(uuid4()),
                action="preference",
                expected_revision="0",
                connection_id=self.connection,
                model_id="gpt-6.1-sol",
                thinking_id="high",
                verified_connections=_authorized(snapshot),
                current_scope=snapshot.scope,
                capability=capability,
                evidence=evidence,
            )
            self.assertEqual(result["status"], "applied")
        return await self.resolver.route(self.request)

    def wire(self, binding):
        body = b'{"model":"gpt-6.1-sol","max_output_tokens":50}'
        return WireAdmission(binding, hashlib.sha256(body).hexdigest(), len(body), 50, body)

    async def test_registered_proposal_accepted_and_replay(self):
        await self.select()
        request_id = str(uuid4())
        lifecycle = self.registration.proposal_lifecycle(
            self.browser,
            ExecutionBudget(1, 200000, Decimal("0.25"), "metered", Limits(5, 200000, 20000, 1000)),
        )
        sends = []

        async def handler(request):
            sends.append(request)
            return httpx.Response(
                200,
                json={
                    "status": "completed",
                    "model": "gpt-6.1-sol",
                    "output": [
                        {
                            "type": "message",
                            "content": [
                                {
                                    "type": "output_text",
                                    "text": json.dumps(
                                        {
                                            "title": "Test a construction",
                                            "summary": "Check a specific construction.",
                                            "approach": "Compare the boundary conditions.",
                                        }
                                    ),
                                }
                            ],
                        }
                    ],
                    "usage": {
                        "input_tokens": 100,
                        "output_tokens": 10,
                        "input_tokens_details": {"cached_tokens": 0},
                        "output_tokens_details": {"reasoning_tokens": 0},
                    },
                },
            )

        async def adapter(prepared, **kwargs):
            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handler))

        with (
            patch.object(
                strategy_inference_ingress, "dispatch_proposal_openai", side_effect=adapter
            ),
            patch.object(proposals, "auth_context", side_effect=AssertionError("Legacy auth")),
        ):
            action, reservation = proposals.begin_admitted_inference(
                self.view.path, self.view.project.id, request_id
            )
            self.assertEqual(action, "run")
            async with lifecycle(
                self.view.path, self.view.project.id, request_id, reservation["owner"]
            ) as route:
                accepted = await proposals.generate_proposal(
                    self.view.path,
                    expected_project_id=self.view.project.id,
                    infer_strategy=True,
                    request_id=request_id,
                    inference_owner=reservation["owner"],
                    admitted_route=route,
                )
            replay_action, _ = proposals.begin_admitted_inference(
                self.view.path, self.view.project.id, request_id
            )
        self.assertEqual(accepted["inference_status"], "completed")
        self.assertEqual(replay_action, "return")
        self.assertEqual(len(sends), 1)
        with cloud_research._transaction() as db:
            row = db.execute(
                "SELECT a.owner,a.workspace_id,a.project_id,a.operation_id,a.kind,j.status,"
                "p.funding,p.state,p.operation_id FROM admitted_auxiliary_jobs_v1 a "
                "JOIN jobs j ON a.job_id=j.session_id "
                "JOIN provider_attempts_v1 p ON p.job_id=a.job_id"
            ).fetchone()
            self.assertEqual(
                tuple(row),
                (
                    self.owner,
                    "workspace",
                    self.view.project.id,
                    request_id,
                    "proposal",
                    "terminal",
                    "sponsored",
                    "settled",
                    request_id,
                ),
            )
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 1)

    async def test_registered_proposal_clean_no_call_retry_and_marker_denial(self):
        await self.select()
        request_id = str(uuid4())
        lifecycle = self.registration.proposal_lifecycle(
            self.browser,
            ExecutionBudget(1, 200000, Decimal("0.25"), "metered", Limits(5, 200000, 20000, 1000)),
        )
        path, project_id = self.view.path, self.view.project.id
        action, reservation = proposals.begin_admitted_inference(path, project_id, request_id)
        self.assertEqual(action, "run")
        with self.assertRaisesRegex(projects.ProjectError, "Fixture pre-wire failure"):
            async with lifecycle(path, project_id, request_id, reservation["owner"]):
                raise projects.ProjectError("Fixture pre-wire failure")
        action, retry = proposals.begin_admitted_inference(path, project_id, request_id)
        self.assertEqual(action, "run")
        self.assertNotEqual(retry["owner"], reservation["owner"])
        async with lifecycle(path, project_id, request_id, retry["owner"]) as route:
            proposals._mark_admitted_dispatched(path, request_id, retry["owner"], route.binding)
            lease = await route.authority.resolve(route.binding)
            with cloud_research._transaction() as db:
                db.execute("UPDATE admitted_auxiliary_jobs_v1 SET reservation_owner='wrong-owner'")
            try:
                with self.assertRaisesRegex(
                    projects.ProjectError, "Auxiliary job ownership changed"
                ):
                    await route.authority.before_dispatch(
                        self.wire(route.binding), lease, "tampered-marker"
                    )
                with cloud_research._transaction() as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)
            finally:
                with cloud_research._transaction() as db:
                    db.execute(
                        "UPDATE admitted_auxiliary_jobs_v1 SET reservation_owner=?",
                        (retry["owner"],),
                    )
        with cloud_research._transaction() as db:
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM admitted_auxiliary_jobs_v1").fetchone()[0], 1
            )

    async def test_paper_continuation_precheck_is_exact_and_nonmutating(self):
        from sigma.provider_auxiliary_jobs import validate_paper_continuation_budget
        from sigma.provider_project_fence import execution_locator

        await self.select()
        run_id = uuid4().hex
        path, project_id = self.view.path, self.view.project.id
        locator = execution_locator(self.browser, path)
        budget = ExecutionBudget(2, 100000, Decimal("0.25"), "metered", Limits(10, 4096, 4096, 50))

        def precheck(
            selected_budget=budget,
            *,
            selected_locator=locator,
            selected_run=run_id,
            selected_project=project_id,
            selected_browser=self.browser,
        ):
            validate_paper_continuation_budget(
                selected_browser,
                selected_project,
                selected_locator,
                selected_run,
                budget=selected_budget.auxiliary_budget(),
            )

        with self.assertRaisesRegex(projects.ProjectError, "existing funded job"):
            precheck()
        project_collaboration.reserve_execution_run(
            path, "paper", run_id, 0, model="gpt-6.1-sol", thinking="high"
        )
        async with self.registration.paper_lifecycle(
            self.browser,
            project_id=project_id,
            project_path=path,
            run_id=run_id,
            budget=budget,
        ):
            with self.assertRaisesRegex(projects.ProjectError, "requires reconciliation"):
                precheck()

        def snapshot():
            with cloud_research._transaction() as db:
                job_id = db.execute(
                    "SELECT job_id FROM admitted_auxiliary_jobs_v1 "
                    "WHERE kind='paper' AND operation_id=?",
                    (run_id,),
                ).fetchone()[0]
                return (
                    tuple(
                        db.execute(
                            "SELECT * FROM admitted_auxiliary_budget_v1 WHERE job_id=?",
                            (job_id,),
                        ).fetchone()
                    ),
                    tuple(
                        db.execute("SELECT * FROM jobs WHERE session_id=?", (job_id,)).fetchone()
                    ),
                    db.execute("SELECT COUNT(*) FROM admitted_auxiliary_jobs_v1").fetchone()[0],
                    db.execute("SELECT COUNT(*) FROM admitted_auxiliary_budget_v1").fetchone()[0],
                    db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0],
                )

        before = snapshot()
        precheck()
        self.assertEqual(snapshot(), before)
        for changed in (
            replace(budget, call_limit=3),
            replace(budget, token_limit=100001),
            replace(budget, cost_limit=Decimal("0.26")),
            replace(budget, cost_scope="all_provider"),
        ):
            with self.assertRaisesRegex(projects.ProjectError, "requires reconciliation"):
                precheck(changed)
            self.assertEqual(snapshot(), before)
        with self.assertRaisesRegex(projects.ProjectError, "requires reconciliation"):
            precheck(selected_locator=locator + "-other")
        self.assertEqual(snapshot(), before)
        with self.assertRaisesRegex(projects.ProjectError, "existing funded job"):
            precheck(selected_run=uuid4().hex)
        self.assertEqual(snapshot(), before)
        with self.assertRaisesRegex(projects.ProjectError, "existing funded job"):
            precheck(selected_project=uuid4().hex)
        self.assertEqual(snapshot(), before)
        with self.assertRaisesRegex(projects.ProjectError, "authorization changed"):
            precheck(selected_browser=replace(self.browser, owner="different-owner"))
        self.assertEqual(snapshot(), before)

    async def test_neutral_auxiliary_jobs_separate_liability_and_preserve_caps(self):
        from typing import Literal

        from sigma.inference_adapter import InferenceBinding
        from sigma.provider_accounting import Tariff
        from sigma.provider_admission import AdmissionPolicy, finish_intent, reserve_intent
        from sigma.provider_auxiliary_jobs import (
            AuxiliaryFunding,
            finish_auxiliary,
            start_auxiliary,
            validate_paper_continuation_budget,
        )
        from sigma.provider_lifecycle import locked_job_quota, role_fence
        from sigma.provider_project_fence import project_admission_fence

        path, project_id = self.view.path, self.view.project.id
        locator = execution_locator(self.browser, path)
        caps: tuple[int, int, Literal["all_provider", "metered"], Decimal | None] = (
            2,
            100000,
            "metered",
            Decimal("0.25"),
        )
        fundings: tuple[Literal["personal", "google_project"], ...] = (
            "personal",
            "google_project",
        )
        for funding in fundings:
            operation = uuid4().hex
            identity = ExecutionIdentity("proposal", operation)
            with (
                patch.dict(os.environ, {"SIGMA_CLOUD_SPONSORED_ENABLED": "0"}),
                project_admission_fence(self.browser, project_id, path, identity, locator),
            ):
                job = start_auxiliary(
                    self.browser,
                    project_id,
                    locator,
                    operation,
                    "proposal",
                    self.owner,
                    budget=caps,
                    funding=funding,
                )
                binding = InferenceBinding(
                    self.owner,
                    project_id,
                    operation,
                    uuid4().hex,
                    "fixture-connection",
                    "vertex" if funding == "google_project" else "openai",
                    "gemini" if funding == "google_project" else "chatgpt",
                    funding,
                    "fixture-provider-subject",
                    "fixture-billing-project" if funding == "google_project" else None,
                    "global" if funding == "google_project" else None,
                    "fixture-generation",
                    "fixture-model",
                    "high",
                )
                wire = self.wire(binding)
                tariff = (
                    Tariff("fixture", Decimal(2), Decimal(10), Decimal(1), Decimal(10))
                    if funding == "google_project"
                    else None
                )
                policy = AdmissionPolicy(
                    job.job_id,
                    job.workspace_id,
                    100,
                    50,
                    2,
                    100000,
                    Decimal("0.25"),
                    tariff,
                    True,
                    "metered",
                    self.browser.generation,
                    locator,
                    "auxiliary",
                    job,
                )
                # Ledger-only test: synthetic exact binding and tariff are fixture
                # evidence, not an authorization source or provider transport.
                with role_fence(self.browser) as live:
                    quota = locked_job_quota(live, self.owner, funding)
                    self.assertIsNone(quota.global_cap_units)
                    self.assertIsNone(quota.user_cap_units)
                    with self.assertRaisesRegex(projects.ProjectError, "budget changed"):
                        reserve_intent(wire, "changed", replace(policy, call_limit=3), quota=quota)
                    reserve_intent(wire, "fixture-claim", policy, quota=quota)
                with cloud_research._transaction() as db:
                    row = db.execute(
                        "SELECT funding,held_units,state FROM provider_attempts_v1 "
                        "WHERE attempt_id=?",
                        (binding.attempt_id,),
                    ).fetchone()
                    self.assertEqual((row["funding"], row["state"]), (funding, "intent"))
                    if funding == "personal":
                        self.assertIsNone(row["held_units"])
                    else:
                        self.assertGreater(row["held_units"], 0)
                    projection = db.execute(
                        "SELECT amount_usd,maximum_liability_usd FROM calls WHERE call_id=?",
                        (binding.attempt_id,),
                    ).fetchone()
                    self.assertEqual(tuple(projection), (0, 0))
                finish_intent(
                    binding,
                    AttemptReceipt("terminal", UsageObservation(40, 10, 0, 0)),
                    "fixture-claim",
                )
                finish_auxiliary(job)
                with cloud_research._transaction() as db:
                    row = db.execute(
                        "SELECT p.state,p.charged_units,c.amount_usd,c.maximum_liability_usd "
                        "FROM provider_attempts_v1 p JOIN calls c ON p.attempt_id=c.call_id "
                        "WHERE p.attempt_id=?",
                        (binding.attempt_id,),
                    ).fetchone()
                    self.assertEqual(row["state"], "settled")
                    self.assertEqual(tuple(row)[2:], (0, 0))
                    if funding == "personal":
                        self.assertIsNone(row["charged_units"])
                    else:
                        self.assertGreater(row["charged_units"], 0)

        def start(
            funding: AuxiliaryFunding,
            budget: tuple[int, int, Literal["all_provider", "metered"], Decimal | None] = caps,
        ):
            operation = uuid4().hex
            with project_admission_fence(
                self.browser, project_id, path, ExecutionIdentity("proposal", operation), locator
            ):
                return start_auxiliary(
                    self.browser,
                    project_id,
                    locator,
                    operation,
                    "proposal",
                    self.owner,
                    budget=budget,
                    funding=funding,
                )

        with cloud_research._transaction() as db:
            jobs_before = db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        with self.assertRaisesRegex(projects.ProjectError, "Subscription dollar liability"):
            start("personal", (2, 100000, "all_provider", Decimal("0.25")))
        with patch.dict(os.environ, {"SIGMA_LOCAL_SPONSORED_TEST_MODE": "1"}):
            for funding in fundings:
                with self.assertRaisesRegex(projects.ProjectError, "Sponsored connection required"):
                    start(funding)
        with (
            patch.dict(os.environ, {"SIGMA_CLOUD_SPONSORED_ENABLED": "0"}),
            self.assertRaisesRegex(projects.ProjectError, "funding authorization"),
        ):
            start("sponsored")
        with patch.dict(os.environ, {"SIGMA_CLOUD_USER_TOKEN_BUDGET": "100"}):
            for funding in fundings:
                with self.assertRaisesRegex(projects.ProjectError, "allowance exhausted"):
                    start(funding)
        with cloud_research._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], jobs_before)

        # A stopped paper retains the same immutable cap across a newly
        # verified payer choice, without adopting a historical unowned job.
        paper_run = uuid4().hex
        project_collaboration.reserve_execution_run(
            path, "paper", paper_run, 0, model="gpt-6.1-sol", thinking="high"
        )
        paper_execution = ExecutionIdentity("paper", paper_run)
        with patch.dict(os.environ, {"SIGMA_CLOUD_SPONSORED_ENABLED": "0"}):
            with project_admission_fence(self.browser, project_id, path, paper_execution, locator):
                paper_job = start_auxiliary(
                    self.browser,
                    project_id,
                    locator,
                    paper_run,
                    "paper",
                    self.owner,
                    budget=caps,
                    funding="google_project",
                )

            def paper_claim(job, funding: Literal["personal", "google_project"]):
                binding = InferenceBinding(
                    self.owner,
                    project_id,
                    paper_run,
                    uuid4().hex,
                    "fixture-connection",
                    "vertex" if funding == "google_project" else "openai",
                    "gemini" if funding == "google_project" else "chatgpt",
                    funding,
                    "fixture-provider-subject",
                    "fixture-billing-project" if funding == "google_project" else None,
                    "global" if funding == "google_project" else None,
                    "fixture-generation",
                    "fixture-model",
                    "high",
                )
                tariff = (
                    Tariff("fixture", Decimal(2), Decimal(10), Decimal(1), Decimal(10))
                    if funding == "google_project"
                    else None
                )
                policy = AdmissionPolicy(
                    job.job_id,
                    job.workspace_id,
                    100,
                    50,
                    2,
                    100000,
                    Decimal("0.25"),
                    tariff,
                    True,
                    "metered",
                    self.browser.generation,
                    locator,
                    "auxiliary",
                    job,
                )
                with (
                    project_admission_fence(
                        self.browser, project_id, path, paper_execution, locator
                    ),
                    role_fence(self.browser) as live,
                ):
                    reserve_intent(
                        self.wire(binding),
                        binding.attempt_id,
                        policy,
                        quota=locked_job_quota(live, self.owner, funding),
                    )
                return binding

            first = paper_claim(paper_job, "google_project")
            finish_intent(
                first,
                AttemptReceipt("terminal", UsageObservation(40, 10, 0, 0)),
                first.attempt_id,
            )
            finish_auxiliary(paper_job)

            def paper_snapshot():
                with cloud_research._transaction() as db:
                    return tuple(
                        tuple(tuple(row) for row in db.execute(query, (paper_job.job_id,)))
                        for query in (
                            "SELECT * FROM jobs WHERE session_id=?",
                            "SELECT * FROM admitted_auxiliary_jobs_v1 WHERE job_id=?",
                            "SELECT * FROM admitted_auxiliary_budget_v1 WHERE job_id=?",
                            "SELECT * FROM provider_job_caps_v1 WHERE job_id=?",
                            "SELECT * FROM calls WHERE session_id=? ORDER BY call_id",
                            "SELECT * FROM provider_attempts_v1 WHERE job_id=? ORDER BY attempt_id",
                            (
                                "SELECT r.* FROM provider_receipt_evidence_v1 r "
                                "JOIN provider_attempts_v1 p ON r.attempt_id=p.attempt_id "
                                "WHERE p.job_id=? ORDER BY r.attempt_id,r.digest"
                            ),
                            (
                                "SELECT b.* FROM provider_binding_evidence_v1 b "
                                "JOIN provider_attempts_v1 p ON b.attempt_id=p.attempt_id "
                                "WHERE p.job_id=? ORDER BY b.attempt_id"
                            ),
                        )
                    )

            original = paper_snapshot()
            self.assertEqual(len(original[4]), 1)
            self.assertEqual(len(original[6]), 1)
            with cloud_research._transaction() as db:
                first_row = db.execute(
                    "SELECT charged_units,state FROM provider_attempts_v1 WHERE attempt_id=?",
                    (first.attempt_id,),
                ).fetchone()
                self.assertEqual(first_row["state"], "settled")
                self.assertGreater(first_row["charged_units"], 0)
            validate_paper_continuation_budget(
                self.browser, project_id, locator, paper_run, budget=caps, funding="personal"
            )
            with self.assertRaisesRegex(projects.ProjectError, "requires reconciliation"):
                validate_paper_continuation_budget(
                    self.browser,
                    project_id,
                    locator,
                    paper_run,
                    budget=(3, 100000, "metered", Decimal("0.25")),
                    funding="google_project",
                )
            with project_admission_fence(self.browser, project_id, path, paper_execution, locator):
                resumed = start_auxiliary(
                    self.browser,
                    project_id,
                    locator,
                    paper_run,
                    "paper",
                    self.owner,
                    budget=caps,
                    continue_paper=True,
                    funding="personal",
                )
            self.assertEqual(resumed.job_id, paper_job.job_id)
            self.assertNotEqual(resumed.lifetime, paper_job.lifetime)
            continued = paper_snapshot()
            self.assertEqual(continued[1], original[1])
            self.assertEqual(continued[2][0][:-1], original[2][0][:-1])
            self.assertEqual(continued[3:], original[3:])
            second = paper_claim(resumed, "personal")
            with self.assertRaisesRegex(
                cloud_research.CloudResearchUnavailable, "call or token cap"
            ):
                paper_claim(resumed, "google_project")
            finish_auxiliary(resumed)
            with cloud_research._transaction() as db:
                self.assertEqual(
                    db.execute(
                        "SELECT status FROM calls WHERE call_id=?", (second.attempt_id,)
                    ).fetchone()[0],
                    "unknown",
                )
            unresolved = paper_snapshot()
            self.assertEqual(len(unresolved[4]), 2)
            self.assertEqual(unresolved[6], original[6])
            with self.assertRaisesRegex(projects.ProjectError, "requires reconciliation"):
                validate_paper_continuation_budget(
                    self.browser, project_id, locator, paper_run, budget=caps, funding="personal"
                )
            self.assertEqual(paper_snapshot(), unresolved)
            with (
                project_admission_fence(self.browser, project_id, path, paper_execution, locator),
                self.assertRaisesRegex(projects.ProjectError, "requires reconciliation"),
            ):
                start_auxiliary(
                    self.browser,
                    project_id,
                    locator,
                    paper_run,
                    "paper",
                    self.owner,
                    budget=caps,
                    continue_paper=True,
                    funding="google_project",
                )
            self.assertEqual(paper_snapshot(), unresolved)

    async def test_agentic_route_adapter_cannot_replace_claim_authority_or_caps(self):
        from unittest.mock import Mock

        from sigma.agentic import AdmittedAgenticRoute, AgenticAttempt
        from sigma.provider_agentic_lifecycle import agentic_run_scope
        from sigma.provider_resolver import AdmittedRoute

        await self.select()
        path, project_id = self.view.path, self.view.project.id
        budget = ExecutionBudget(2, 100000, Decimal("0.25"), "metered", Limits(10, 4096, 4096, 50))
        with self.assertRaisesRegex(projects.ProjectError, "reviewed execution parity"):
            agentic_run_scope(self.browser, budget, self.resolver, funding="google_project")

        def bad_limits(route: AdmittedRoute):
            return AdmittedAgenticRoute(
                route.binding, route.authority, limits=replace(budget.limits, output_tokens=51)
            )

        def bad_binding(route: AdmittedRoute):
            return AdmittedAgenticRoute(
                replace(route.binding, attempt_id=uuid4().hex),
                route.authority,
                limits=budget.limits,
            )

        def bad_authority(route: AdmittedRoute):
            return AdmittedAgenticRoute(route.binding, Mock(), limits=budget.limits)

        for adapter in (bad_limits, bad_binding, bad_authority):
            run_id = uuid4().hex
            scope = agentic_run_scope(self.browser, budget, self.resolver, adapt_route=adapter)
            first = AgenticAttempt(path, project_id, run_id, "explore", uuid4().hex, 1)
            async with scope(path, project_id, run_id, 2) as owned:
                owned.record_intent(first)
                with self.assertRaisesRegex(projects.ProjectError, "route authority changed"):
                    async with owned.lifecycle(first):
                        self.fail("Route adaptation cannot replace trusted authority")
        with cloud_research._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)

    async def test_agentic_run_intent_is_cumulative_and_never_reopened(self):
        from sigma.agentic import AgenticAttempt
        from sigma.provider_agentic_lifecycle import agentic_run_scope

        await self.select()
        path, project_id = self.view.path, self.view.project.id
        run_id = uuid4().hex
        budget = ExecutionBudget(2, 100000, Decimal("0.25"), "metered", Limits(10, 4096, 4096, 50))
        scope = agentic_run_scope(self.browser, budget, self.resolver)
        first = AgenticAttempt(path, project_id, run_id, "explore", uuid4().hex, 1)
        second = AgenticAttempt(path, project_id, run_id, "challenge", uuid4().hex, 2)
        with self.assertRaisesRegex(projects.ProjectError, "budget changed"):
            async with scope(path, project_id, run_id, 3):
                self.fail("Run budget cannot be raised")
        async with scope(path, project_id, run_id, 2) as owned:
            with self.assertRaisesRegex(projects.ProjectError, "not reserved"):
                async with owned.lifecycle(first):
                    self.fail("Missing domain intent")
            with self.assertRaisesRegex(projects.ProjectError, "out of sequence"):
                owned.record_intent(second)
            with self.assertRaisesRegex(projects.ProjectError, "identity changed"):
                owned.record_intent(replace(first, project_id=uuid4().hex))
            with self.assertRaisesRegex(projects.ProjectError, "identity changed"):
                owned.record_intent(replace(first, run_id=uuid4().hex))
            with self.assertRaisesRegex(projects.ProjectError, "identity changed"):
                owned.record_intent(replace(first, attempt_id="not-a-uuid"))

            async def foreign_task():
                owned.record_intent(first)

            with self.assertRaisesRegex(projects.ProjectError, "not active"):
                await asyncio.create_task(foreign_task())
            owned.record_intent(first)
            with self.assertRaisesRegex(projects.ProjectError, "already active"):
                owned.record_intent(second)
            with self.assertRaisesRegex(projects.ProjectError, "not reserved"):
                async with owned.lifecycle(replace(first, role="challenge")):
                    self.fail("Different role must not consume the saved intent")
            async with owned.lifecycle(first) as route:
                lease = await route.authority.resolve(route.binding)
                await route.authority.before_dispatch(
                    self.wire(route.binding), lease, "agentic-one"
                )
                with self.assertRaisesRegex(
                    cloud_research.CloudResearchUnavailable, "already claimed"
                ):
                    await route.authority.before_dispatch(
                        self.wire(route.binding), lease, "agentic-replay"
                    )
                await route.authority.finish(
                    route.binding,
                    AttemptReceipt("terminal", UsageObservation(100, 10, 0, 0)),
                    "agentic-one",
                )
            with self.assertRaisesRegex(projects.ProjectError, "not reserved"):
                async with owned.lifecycle(first):
                    self.fail("Replay of first attempt")
            owned.record_intent(second)
            async with owned.lifecycle(second) as route:
                lease = await route.authority.resolve(route.binding)
                await route.authority.before_dispatch(
                    self.wire(route.binding), lease, "agentic-two"
                )
                # Simulate cancellation after wire claim: finally must retain liability.
        with cloud_research._transaction() as db:
            row = db.execute(
                "SELECT a.job_id,j.status FROM admitted_auxiliary_jobs_v1 a "
                "JOIN jobs j ON a.job_id=j.session_id WHERE a.kind='agentic'"
            ).fetchone()
            self.assertEqual(row["status"], "terminal")
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM calls WHERE session_id=?", (row["job_id"],)
                ).fetchone()[0],
                2,
            )
            self.assertEqual(
                db.execute(
                    "SELECT status FROM calls WHERE call_id=?", (second.attempt_id,)
                ).fetchone()[0],
                "unknown",
            )
        with self.assertRaises(projects.ProjectError):
            async with scope(path, project_id, run_id, 2):
                self.fail("A terminal agentic run cannot be reopened")
        with self.assertRaisesRegex(projects.ProjectError, "not active"):
            owned.record_intent(second)
        with self.assertRaisesRegex(projects.ProjectError, "binding changed"):
            await route.authority.before_dispatch(self.wire(route.binding), lease, "escaped-route")
        empty_run = uuid4().hex
        async with scope(path, project_id, empty_run, 2):
            pass
        with self.assertRaisesRegex(projects.ProjectError, "already admitted"):
            async with scope(path, project_id, empty_run, 2):
                self.fail("Even a zero-call run cannot be recycled")

    async def test_registered_paper_continuation_preserves_budget_history_and_lifetime(self):
        await self.select()
        run_id = str(uuid4())
        path, project_id = self.view.path, self.view.project.id
        project_collaboration.reserve_execution_run(
            path, "paper", run_id, 0, model="gpt-6.1-sol", thinking="high"
        )
        budget = ExecutionBudget(2, 100000, Decimal("0.25"), "metered", Limits(10, 4096, 4096, 50))

        def lifecycle(selected_budget=budget, *, resume=False):
            return self.registration.paper_lifecycle(
                self.browser,
                project_id=project_id,
                project_path=path,
                run_id=run_id,
                budget=selected_budget,
                continue_paper=resume,
            )

        async def settle(route, claim_id):
            lease = await route.authority.resolve(route.binding)
            await route.authority.before_dispatch(self.wire(route.binding), lease, claim_id)
            await route.authority.finish(
                route.binding, AttemptReceipt("terminal", UsageObservation(100, 10, 0, 0)), claim_id
            )

        async with lifecycle() as resolver:
            first = await resolver(project_id, path, "Fixture")
            stale = await resolver(project_id, path, "Fixture")
            await settle(first, "first-paper-claim")
        with cloud_research._transaction() as db:
            job_id = db.execute("SELECT job_id FROM admitted_auxiliary_jobs_v1").fetchone()[0]
            lifetime = db.execute("SELECT lifetime FROM admitted_auxiliary_budget_v1").fetchone()[0]
        with self.assertRaisesRegex(
            projects.ProjectError, "Paper continuation requires reconciliation"
        ):
            async with lifecycle(replace(budget, call_limit=3), resume=True):
                self.fail("Continuation must not increase its saved budget")
        async with lifecycle(resume=True) as resolver:
            with cloud_research._transaction() as db:
                self.assertEqual(
                    db.execute("SELECT job_id FROM admitted_auxiliary_jobs_v1").fetchone()[0],
                    job_id,
                )
                self.assertNotEqual(
                    db.execute("SELECT lifetime FROM admitted_auxiliary_budget_v1").fetchone()[0],
                    lifetime,
                )
            stale_lease = await stale.authority.resolve(stale.binding)
            with self.assertRaisesRegex(projects.ProjectError, "Auxiliary job ownership changed"):
                await stale.authority.before_dispatch(
                    self.wire(stale.binding), stale_lease, "stale-lifetime"
                )
            second = await resolver(project_id, path, "Fixture")
            await settle(second, "second-paper-claim")
            third = await resolver(project_id, path, "Fixture")
            lease = await third.authority.resolve(third.binding)
            with self.assertRaisesRegex(
                cloud_research.CloudResearchUnavailable, "Project call or token cap"
            ):
                await third.authority.before_dispatch(
                    self.wire(third.binding), lease, "third-paper-claim"
                )
        with cloud_research._transaction() as db:
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM provider_attempts_v1 WHERE job_id=? AND state='settled'",
                    (job_id,),
                ).fetchone()[0],
                2,
            )
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 2)
            db.execute("DELETE FROM calls WHERE call_id=?", (first.binding.attempt_id,))
        with self.assertRaisesRegex(
            projects.ProjectError, "Auxiliary history requires reconciliation"
        ):
            async with lifecycle(resume=True):
                self.fail("Orphaned attempt evidence must block continuation")
        with cloud_research._transaction() as db:
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM provider_attempts_v1 WHERE job_id=?", (job_id,)
                ).fetchone()[0],
                2,
            )

    async def test_registered_paper_atomic_marker_denial(self):
        await self.select()
        run_id = str(uuid4())
        path, project_id = self.view.path, self.view.project.id
        project_collaboration.reserve_execution_run(
            path, "paper", run_id, 0, model="gpt-6.1-sol", thinking="high"
        )
        budget = ExecutionBudget(10, 100000, Decimal("0.25"), "metered", Limits(10, 4096, 4096, 50))
        async with self.registration.paper_lifecycle(
            self.browser, project_id=project_id, project_path=path, run_id=run_id, budget=budget
        ) as resolver:
            route = await resolver(project_id, path, "Fixture")
            lease = await route.authority.resolve(route.binding)
            with cloud_research._transaction() as db:
                db.execute("UPDATE admitted_auxiliary_jobs_v1 SET operation_id='wrong-operation'")
            try:
                with self.assertRaisesRegex(
                    projects.ProjectError, "Auxiliary job ownership changed"
                ):
                    await route.authority.before_dispatch(
                        self.wire(route.binding), lease, "tampered-marker"
                    )
                with cloud_research._transaction() as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)
            finally:
                with cloud_research._transaction() as db:
                    db.execute("UPDATE admitted_auxiliary_jobs_v1 SET operation_id=?", (run_id,))
        with cloud_research._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)

    async def test_registered_proposal_cancel_during_route_resolution(self):
        await self.select()
        request_id = str(uuid4())
        lifecycle = self.registration.proposal_lifecycle(
            self.browser,
            ExecutionBudget(1, 200000, Decimal("0.25"), "metered", Limits(5, 200000, 20000, 1000)),
        )
        entered = asyncio.Event()

        async def wait_for_route(*args, **kwargs):
            entered.set()
            await asyncio.Event().wait()

        action, reservation = proposals.begin_admitted_inference(
            self.view.path, self.view.project.id, request_id
        )
        self.assertEqual(action, "run")

        async def execute():
            async with lifecycle(
                self.view.path, self.view.project.id, request_id, reservation["owner"]
            ):
                self.fail("Cancelled resolution must never yield a route")

        with patch.object(RouteResolver, "route", wait_for_route):
            task = asyncio.create_task(execute())
            await asyncio.wait_for(entered.wait(), timeout=5)
            await proposals.cancel_inference(self.view.path, self.view.project.id, request_id)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            replay_action, replay = proposals.begin_admitted_inference(
                self.view.path, self.view.project.id, request_id
            )
        self.assertEqual(replay_action, "return")
        self.assertEqual(replay["status"], "cancelled")
        with cloud_research._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)
            row = db.execute(
                "SELECT j.status FROM jobs j JOIN admitted_auxiliary_jobs_v1 a "
                "ON j.session_id=a.job_id"
            ).fetchone()
            self.assertEqual(row[0], "terminal")
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM admitted_auxiliary_jobs_v1").fetchone()[0], 1
            )

    async def test_registered_scheduler_stop_wins_at_project_fence(self):
        await self.select()
        strategy = projects.create_strategy(
            self.view.path, "Saved approach", "Check the boundary conditions."
        ).project.strategies[0]
        research_sessions.save_limits(
            self.view.path,
            {**research_sessions.DEFAULT_LIMITS, "research_rounds": 2, "model_calls": 4},
        )
        selection = research_role_scheduler.AdmittedSelection(
            self.connection, "gpt-6.1-sol", "high"
        )
        with patch.object(OptimizationConfig, "for_new_session", return_value=OptimizationConfig()):
            started = await research_sessions.start_session(
                self.view.path,
                strategy.id,
                str(uuid4()),
                self.view.project.id,
                self.connection,
                _admitted_selection=selection,
            )
        run_id = started["id"]
        # Remove the isolated legacy fixture to leave the real funded job alone.
        with cloud_research._transaction() as db:
            db.execute("DELETE FROM jobs WHERE session_id=?", (self.run_id,))
        budget = ExecutionBudget(
            4, 1000000, Decimal("0.25"), "metered", Limits(30, 500000, 1000000, 4000)
        )
        resolver = self.registration.research_resolver(self.browser, budget)
        lifecycle = self.registration.research_jobs(self.browser, budget=budget)
        actual_fence = provider_resolver.project_admission_fence
        stopped = False

        @contextmanager
        def stop_before_fence(*args):
            nonlocal stopped
            # Competing process wins the real project lock after scheduler precheck.
            with projects.project_write_lock(self.view.path):
                record = research_sessions._read(self.view.path, run_id)
                record["status"] = "stopped"
                record["stopped_at"] = research_sessions._now()
                research_sessions._save(self.view.path, record)
            stopped = True
            with actual_fence(*args):
                yield

        async def fixture(prepared, **kwargs):
            async def handler(_request):
                raise AssertionError("Stopped intent reached transport")

            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handler))

        with (
            patch.object(provider_resolver, "project_admission_fence", stop_before_fence),
            patch.object(research_role_ingress, "dispatch_openai", side_effect=fixture),
        ):
            await research_role_scheduler.run_admitted_portfolio(
                self.view.path, run_id, resolver, lifecycle=lifecycle
            )
        self.assertTrue(stopped)
        self.assertEqual(cloud_research.job_status(run_id), "paused")
        with cloud_research._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)

    async def test_registered_direct_key_proposal_paper_and_workspace(self):
        from sigma.inference_adapter import prepare_openai
        from sigma.provider_api_key import configure_key
        from sigma.provider_workspace_operations import (
            WorkspaceJob,
            WorkspaceOperation,
            complete_workspace,
            finish_workspace,
            replay_workspace,
            semantic_digest,
            start_workspace,
        )

        self.registration = ProviderRegistration(
            self.store._path.parent, bounded_vertex_admission=True
        )
        self.store = self.registration.store
        self.snapshot = self.registration.snapshot_fence(self.browser)
        key = "fixture-user-direct-key-not-a-real-secret"
        workspace = cloud_workspaces.current()
        assert workspace is not None
        direct_id = opaque_connection_id(
            self.owner, "chatgpt", f"cloud_personal_api_key:{workspace.subject_hash}"
        )
        app = FastAPI()
        app.include_router(self.registration.router())
        prefix = "/api/ai/providers"

        async def discover(token, mode):
            self.assertEqual((token, mode), (key, "api_key"))
            return openai_connection._CatalogResult({"status": "connected"}, {"gpt-6.1-sol"})

        sends = []

        async def answer(request, text):
            self.assertEqual(request.url.host, "api.openai.com")
            self.assertEqual(request.headers["authorization"], f"Bearer {key}")
            self.assertNotIn(key.encode(), request.content)
            sends.append(request.url)
            return httpx.Response(
                200,
                json={
                    "status": "completed",
                    "model": "gpt-6.1-sol",
                    "output": [
                        {
                            "type": "message",
                            "content": [{"type": "output_text", "text": text}],
                        }
                    ],
                    "usage": {
                        "input_tokens": 100,
                        "output_tokens": 10,
                        "input_tokens_details": {"cached_tokens": 0},
                        "output_tokens_details": {"reasoning_tokens": 0},
                    },
                },
            )

        async def proposal_answer(request):
            return await answer(
                request,
                json.dumps(
                    {
                        "title": "Test a construction",
                        "summary": "Check a specific construction.",
                        "approach": "Compare the boundary conditions.",
                    }
                ),
            )

        async def proposal_adapter(prepared, **kwargs):
            return await dispatch_openai(
                prepared, **kwargs, transport=httpx.MockTransport(proposal_answer)
            )

        async def paper_answer(request):
            return await answer(request, json.dumps({"value": "paper evidence"}))

        async def workspace_answer(request):
            return await answer(request, "workspace evidence")

        class Fixture(BaseModel):
            value: str

        def payload(binding):
            return {
                "model": binding.model,
                "reasoning": {"effort": binding.effort},
                "store": False,
                "stream": False,
                "max_output_tokens": 50,
                "input": [{"role": "user", "content": "Fixture"}],
            }

        budget = ExecutionBudget(
            1, 200000, Decimal("0.25"), "metered", Limits(10, 200000, 20000, 50)
        )
        path, project_id = self.view.path, self.view.project.id
        with (
            patch.object(openai_connection, "_check", side_effect=discover),
            patch.object(cloud_auth, "_raw_session", return_value=self.raw),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://localhost:9999",
                headers={"Origin": "http://localhost:9999"},
            ) as client:
                initial = await client.get(prefix)
                self.assertEqual(initial.status_code, 200, initial.text)
                configured = await configure_key(
                    self.browser,
                    self.store,
                    key=key,
                    expected_revision=initial.json()["revision"],
                    expected_key_revision="0",
                )
                chosen = await client.post(
                    prefix + "/select",
                    json={
                        "operation_id": str(uuid4()),
                        "expected_revision": initial.json()["revision"],
                        "connection_id": direct_id,
                        "slot": "primary",
                    },
                )
                self.assertEqual(chosen.json()["status"], "applied", chosen.text)
                catalog = await client.get(f"{prefix}/{direct_id}/models")
                self.assertEqual(catalog.status_code, 200, catalog.text)
                preference = await client.put(
                    f"{prefix}/{direct_id}/preferences",
                    json={
                        "operation_id": str(uuid4()),
                        "expected_revision": catalog.json()["revision"],
                        "expected_selection_revision": chosen.json()["revision"],
                        "model_id": "gpt-6.1-sol",
                        "thinking_id": "high",
                    },
                )
                self.assertEqual(preference.json()["status"], "applied", preference.text)

            request_id = str(uuid4())
            lifecycle = self.registration.proposal_lifecycle(
                self.browser, replace(budget, limits=replace(budget.limits, output_tokens=1000))
            )
            with (
                patch.object(
                    strategy_inference_ingress,
                    "dispatch_proposal_openai",
                    side_effect=proposal_adapter,
                ),
                patch.object(proposals, "auth_context", side_effect=AssertionError("Legacy auth")),
            ):
                action, reservation = proposals.begin_admitted_inference(
                    path, project_id, request_id
                )
                self.assertEqual(action, "run")
                async with lifecycle(path, project_id, request_id, reservation["owner"]) as route:
                    self.assertEqual(route.binding.funding, "api_key")
                    accepted = await proposals.generate_proposal(
                        path,
                        expected_project_id=project_id,
                        infer_strategy=True,
                        request_id=request_id,
                        inference_owner=reservation["owner"],
                        admitted_route=route,
                    )
                replay_action, _ = proposals.begin_admitted_inference(path, project_id, request_id)
                self.assertEqual(replay_action, "return")
                self.assertEqual(accepted["inference_status"], "completed")
            self.assertEqual(len(sends), 1)

            paper_id = str(uuid4())
            project_collaboration.reserve_execution_run(
                path, "paper", paper_id, 0, model="gpt-6.1-sol", thinking="high"
            )
            async with self.registration.paper_lifecycle(
                self.browser,
                project_id=project_id,
                project_path=path,
                run_id=paper_id,
                budget=budget,
            ) as resolver:
                route = await resolver(project_id, path, "Fixture")
                self.assertEqual(route.binding.funding, "api_key")
                result = await paper_inference.dispatch(
                    replace(route, openai_transport=httpx.MockTransport(paper_answer)),
                    payload(route.binding),
                    Fixture,
                    10,
                    20000,
                )
                self.assertEqual(result.value.model_dump(), {"value": "paper evidence"})
                self.assertEqual(result.usage["input_tokens"], 100)
            self.assertEqual(len(sends), 2)

            selected = await self.registration.workspace_selection(self.browser)
            operation = WorkspaceOperation(
                workspace.workspace_id,
                "chat_turn",
                str(uuid4()),
                str(uuid4()),
                semantic_digest({"text": "Fixture", "model": selected.model}),
                semantic_digest({"text": "Fixture"}),
            )
            job = start_workspace(self.browser, operation, selected, budget)
            assert isinstance(job, WorkspaceJob)
            workspace_route = await self.registration.workspace_route(self.browser, job, budget)
            self.assertEqual(workspace_route.binding.funding, "api_key")
            observations = []
            try:
                await dispatch_openai(
                    prepare_openai(
                        workspace_route.binding, payload(workspace_route.binding), budget.limits
                    ),
                    limits=budget.limits,
                    authority=workspace_route.authority,
                    transport=httpx.MockTransport(workspace_answer),
                    on_observation=observations.append,
                )
                self.assertEqual(len(observations), 1)
                published = complete_workspace(
                    self.browser, job, lambda: {"text": "workspace evidence"}, observations[0]
                )
            finally:
                finish_workspace(job)
            self.assertEqual(len(sends), 3)
            self.assertEqual(replay_workspace(self.browser, operation), published)
            await configure_key(
                self.browser,
                self.store,
                key=None,
                expected_revision=self.store.selection(self.owner).revision,
                expected_key_revision=configured["revision"],
            )
            self.assertEqual(replay_workspace(self.browser, operation), published)
            self.assertEqual(len(sends), 3)
            with cloud_research._transaction() as db:
                rows = db.execute(
                    "SELECT p.attempt_id,p.funding,p.state,p.charged_units,c.amount_usd "
                    "FROM provider_attempts_v1 p JOIN calls c ON p.attempt_id=c.call_id"
                ).fetchall()
                self.assertEqual(len(rows), 3)
                for row in rows:
                    self.assertEqual((row["funding"], row["state"]), ("api_key", "settled"))
                    self.assertGreater(row["charged_units"], 0)
                    self.assertEqual(row["amount_usd"], 0)
                self.assertNotIn(key, "\n".join(db.iterdump()))
            # historical_binding opens its own ledger transaction.
            for row in rows:
                binding = historical_binding(row["attempt_id"])
                assert binding is not None
                self.assertEqual(binding.connection_id, direct_id)
                self.assertEqual(binding.authorization_generation, configured["revision"])

    async def test_registered_direct_key_dispatch_rotation_and_unknown(self):
        # Integration fixture: real owner custody, inventory, explicit slot
        # selection, registered resolver, native wire and durable settlement.
        # Only upstream model discovery and generation are synthetic.
        from sigma.inference_adapter import prepare_openai
        from sigma.provider_api_key import configure_key, key_status
        from sigma.provider_router import read_selection

        # Direct key inventory is enabled only in the explicit registered path.
        self.registration = ProviderRegistration(
            self.store._path.parent, bounded_vertex_admission=True
        )
        self.store = self.registration.store
        self.snapshot = self.registration.snapshot_fence(self.browser)
        key = "fixture-user-direct-key-not-a-real-secret"
        workspace = cloud_workspaces.current()
        assert workspace is not None
        direct_id = opaque_connection_id(
            self.owner, "chatgpt", f"cloud_personal_api_key:{workspace.subject_hash}"
        )
        self.assertNotEqual(direct_id, self.connection)
        app = FastAPI()
        app.include_router(self.registration.router())
        prefix = "/api/ai/providers"

        async def discover(token, mode):
            self.assertEqual((token, mode), (key, "api_key"))
            return openai_connection._CatalogResult(
                {"status": "connected", "checked_at": "fixture", "ttl_seconds": 300},
                {"gpt-6.1-sol"},
            )

        with (
            patch.object(openai_connection, "_check", side_effect=discover),
            patch.object(cloud_auth, "_raw_session", return_value=self.raw),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://localhost:9999",
                headers={"Origin": "http://localhost:9999"},
            ) as client:
                initial = await client.get(prefix)
                self.assertEqual(initial.status_code, 200, initial.text)
                prior = initial.json()
                key_meta = await key_status(self.browser)
                self.assertFalse(key_meta["configured"])
                configured = await configure_key(
                    self.browser,
                    self.store,
                    key=key,
                    expected_revision=prior["revision"],
                    expected_key_revision=key_meta["revision"],
                )
                self.assertTrue(configured["configured"])
                self.assertNotIn(key, json.dumps(configured))
                inventory = await client.get(prefix)
                self.assertEqual(inventory.status_code, 200, inventory.text)
                dto = inventory.json()
                self.assertNotIn(key, inventory.text)
                self.assertEqual(dto["effective_connection_id"], prior["effective_connection_id"])
                direct = next(c for c in dto["connections"] if c["connection_id"] == direct_id)
                self.assertEqual(direct["provider"], "chatgpt")
                self.assertEqual(direct["connection_method"], "api_key")
                chosen = await client.post(
                    prefix + "/select",
                    json={
                        "operation_id": str(uuid4()),
                        "expected_revision": dto["revision"],
                        "connection_id": direct_id,
                        "slot": "secondary",
                    },
                )
                self.assertEqual(chosen.json()["status"], "applied", chosen.text)
                catalog = await client.get(
                    f"{prefix}/{direct_id}/models", params={"slot": "secondary"}
                )
                self.assertEqual(catalog.status_code, 200, catalog.text)
                self.assertNotIn(key, catalog.text)
                preference = await client.put(
                    f"{prefix}/{direct_id}/preferences",
                    json={
                        "operation_id": str(uuid4()),
                        "expected_revision": catalog.json()["revision"],
                        "model_id": "gpt-6.1-sol",
                        "thinking_id": "high",
                        "slot": "secondary",
                    },
                )
                self.assertEqual(preference.json()["status"], "applied", preference.text)

            selected = await read_selection(
                self.store, self.snapshot, self.session, slot="secondary"
            )
            self.assertEqual(selected.connection_id, direct_id)
            self.assertEqual(selected.transport_mode, "api_key")
            self.assertEqual(selected.scope.authorization_generation, configured["revision"])
            resolver = self.registration._resolver(self.browser)
            self.assertEqual(self.registration.funding_for(selected), "api_key")
            limits = Limits(10, 4096, 4096, 50)
            sends = []

            async def upstream(request):
                sends.append(request.url)
                self.assertEqual(request.url.host, "api.openai.com")
                self.assertEqual(request.url.path, "/v1/responses")
                self.assertEqual(request.headers["authorization"], f"Bearer {key}")
                self.assertNotIn(key.encode(), request.content)
                return httpx.Response(
                    200,
                    json={
                        "status": "completed",
                        "model": "gpt-6.1-sol",
                        "output": [
                            {
                                "type": "message",
                                "content": [{"type": "output_text", "text": "Fixture"}],
                            }
                        ],
                        "usage": {
                            "input_tokens": 100,
                            "output_tokens": 10,
                            "input_tokens_details": {"cached_tokens": 0},
                            "output_tokens_details": {"reasoning_tokens": 0},
                        },
                    },
                )

            async def uncertain(request):
                sends.append(request.url)
                self.assertEqual(request.headers["authorization"], f"Bearer {key}")
                raise httpx.ReadTimeout("Synthetic lost response")

            async def new_route():
                return await resolver.route(
                    replace(self.request, slot="secondary", attempt_id=uuid4().hex)
                )

            def prepared(route):
                return prepare_openai(
                    route.binding,
                    {
                        "model": route.binding.model,
                        "reasoning": {"effort": route.binding.effort},
                        "store": False,
                        "stream": False,
                        "max_output_tokens": 50,
                        "input": [{"role": "user", "content": "Fixture"}],
                    },
                    limits,
                )

            settled = await new_route()
            self.assertEqual(
                (settled.binding.kind, settled.binding.funding), ("api_key", "api_key")
            )
            self.assertEqual(settled.binding.connection_id, direct_id)
            response = await dispatch_openai(
                prepared(settled),
                limits=limits,
                authority=settled.authority,
                transport=httpx.MockTransport(upstream),
            )
            self.assertEqual(response["status"], "completed")
            self.assertEqual(len(sends), 1)
            lost = await new_route()
            with self.assertRaises(httpx.ReadTimeout):
                await dispatch_openai(
                    prepared(lost),
                    limits=limits,
                    authority=lost.authority,
                    transport=httpx.MockTransport(uncertain),
                )
            self.assertEqual(len(sends), 2)

            stale = await new_route()
            lease = await stale.authority.resolve(stale.binding)
            # Re-enrolling the same key still invalidates the old generation.
            current = self.store.selection(self.owner)
            rotated = await configure_key(
                self.browser,
                self.store,
                key=key,
                expected_revision=current.revision,
                expected_key_revision=configured["revision"],
            )
            self.assertNotEqual(rotated["revision"], configured["revision"])
            with self.assertRaises(projects.ProjectError):
                await stale.authority.before_dispatch(prepared(stale).admission, lease, "stale-key")
            removed = await configure_key(
                self.browser,
                self.store,
                key=None,
                expected_revision=current.revision,
                expected_key_revision=rotated["revision"],
            )
            self.assertFalse(removed["configured"])
            with self.assertRaises(projects.ProjectError):
                await new_route()  # no substitution to Sponsored or Personal
            self.assertEqual(len(sends), 2)
            self.assertEqual(historical_binding(settled.binding.attempt_id), settled.binding)
            self.assertEqual(historical_binding(lost.binding.attempt_id), lost.binding)
            with cloud_research._transaction() as db:
                rows = db.execute(
                    "SELECT p.attempt_id,p.funding,p.state,p.held_units,p.charged_units,"
                    "c.amount_usd,c.maximum_liability_usd FROM provider_attempts_v1 p "
                    "JOIN calls c ON p.attempt_id=c.call_id"
                ).fetchall()
                self.assertEqual(len(rows), 2)
                by_id = {row["attempt_id"]: row for row in rows}
                known = by_id[settled.binding.attempt_id]
                unknown = by_id[lost.binding.attempt_id]
                self.assertEqual((known["funding"], known["state"]), ("api_key", "settled"))
                self.assertGreater(known["charged_units"], 0)
                self.assertEqual((unknown["funding"], unknown["state"]), ("api_key", "unknown"))
                self.assertGreater(unknown["held_units"], 0)
                self.assertIsNone(unknown["charged_units"])
                for row in rows:
                    self.assertEqual((row["amount_usd"], row["maximum_liability_usd"]), (0, 0))
                self.assertNotIn(key, "\n".join(db.iterdump()))

    async def test_registered_router_and_research_claim(self):
        app = FastAPI()
        app.include_router(self.registration.router())
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://localhost:9999"
        ) as client:
            with patch.object(cloud_auth, "_raw_session", return_value=self.raw):
                response = await client.get("/api/ai/providers")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["effective_connection_id"], self.connection)
                self.assertEqual(response.headers["cache-control"], "no-store")
                await self.select()
                budget = ExecutionBudget(
                    10, 100000, Decimal("0.25"), "metered", Limits(10, 4096, 4096, 50)
                )
                resolver = self.registration.research_resolver(self.browser, budget)
                identity = RoleIdentity(
                    self.view.path,
                    self.view.project.id,
                    self.run_id,
                    "strategy",
                    "investigator",
                    1,
                    "registered-attempt",
                )
                route = await resolver(identity)
                self.assertEqual(route.binding.attempt_id, identity.attempt_id)
                self.assertEqual(route.binding.operation_id, self.run_id)
                self.assertEqual(route.limits, budget.limits)
                lease = await route.authority.resolve(route.binding)
                self.store.mutate(
                    self.owner,
                    self.browser.generation,
                    str(uuid4()),
                    action="select",
                    expected_revision=response.json()["revision"],
                    connection_id=self.connection,
                    verified_connections={self.connection: "chatgpt_sponsored"},
                )
                with self.assertRaises(projects.ProjectError):
                    await route.authority.before_dispatch(self.wire(route.binding), lease, "claim")
                with cloud_research._transaction() as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)
                with cloud_auth._db(cloud_auth.config()) as db:
                    db.execute("DELETE FROM sessions WHERE subject=?", (self.owner,))
                response = await client.get("/api/ai/providers")
                self.assertEqual(response.status_code, 401)

    async def test_funded_registered_queue_stop_and_no_legacy_adoption(self):
        lifecycle = self.registration.research_jobs(
            self.browser,
            budget=ExecutionBudget(
                self.request.call_limit,
                self.request.token_limit,
                self.request.cost_limit,
                self.request.cost_scope,
                Limits(10, 4096, 4096, 50),
            ),
        )
        record = {
            "id": self.run_id,
            "idempotency_key": "funded-owned",
            "project_id": self.view.project.id,
            "project_path": self.view.path,
            "inference_admission_version": research_role_ingress.VERSION,
            "status": "stopped",
        }
        with self.assertRaisesRegex(projects.ProjectError, "ownership changed"):
            lifecycle.prepare_and_claim(self.view.path, record, 1)
        with cloud_research._transaction() as db:
            db.execute("DELETE FROM jobs WHERE session_id=?", (self.run_id,))
        lifecycle.finish(self.view.path, record)
        competing = {**record, "id": str(uuid4()), "idempotency_key": "competitor"}
        self.assertTrue(lifecycle.prepare_and_claim(self.view.path, competing, 1))
        self.assertFalse(lifecycle.prepare_and_claim(self.view.path, record, 1))
        self.assertEqual(cloud_research.job_status(self.run_id), "queued")
        lifecycle.finish(self.view.path, record)
        lifecycle.finish(self.view.path, record)
        self.assertEqual(cloud_research.job_status(self.run_id), "paused")
        lifecycle.finish(self.view.path, competing)
        self.assertTrue(lifecycle.prepare_and_claim(self.view.path, record, 1))
        self.assertEqual(cloud_research.job_status(self.run_id), "running")
        lifecycle.finish(self.view.path, {**record, "status": "completed"})
        self.assertEqual(cloud_research.job_status(self.run_id), "terminal")
        with cloud_research._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)

    async def test_research_auxiliary_intents_share_registered_job_budget_and_close(self):
        from sigma.provider_accounting import Tariff
        from sigma.provider_admission import AdmissionPolicy, finish_intent, reserve_intent
        from sigma.provider_lifecycle import locked_job_quota, role_fence
        from sigma.provider_project_fence import project_admission_fence
        from sigma.provider_research_auxiliary import (
            ResearchAuxiliaryIntent,
            research_auxiliary_scope,
        )

        route = await self.select()
        path, project_id = self.view.path, self.view.project.id
        locator = execution_locator(self.browser, path)
        execution = ExecutionIdentity("session", self.run_id)
        budget = ExecutionBudget(3, 100000, Decimal("0.25"), "metered", Limits(10, 4096, 4096, 50))
        lifecycle = self.registration.research_jobs(self.browser, budget=budget)
        record = {
            "id": self.run_id,
            "idempotency_key": "funded-auxiliary",
            "project_id": project_id,
            "project_path": path,
            "inference_admission_version": research_role_ingress.VERSION,
            "status": "interrupted",
        }

        def intent(purpose, task_id):
            return ResearchAuxiliaryIntent(
                path, project_id, self.run_id, task_id, uuid4().hex, purpose, "a" * 64
            )

        def verify():
            self.assertEqual(self.view.project.id, project_id)

        def scope(value, selected_budget=budget):
            return research_auxiliary_scope(
                self.browser,
                value,
                budget=selected_budget.auxiliary_budget(),
                funding="sponsored",
                verify_checkpoint=verify,
            )

        def claim(attempt_id, value=None, *, calls=3):
            binding = replace(route.binding, attempt_id=attempt_id)
            policy = AdmissionPolicy(
                self.run_id,
                "workspace",
                100,
                50,
                calls,
                100000,
                Decimal("0.25"),
                Tariff("fixture", Decimal(2), Decimal(10), Decimal(1), Decimal(10)),
                True,
                "metered",
                self.browser.generation,
                locator,
                "research",
                research_auxiliary=value,
            )
            with (
                project_admission_fence(self.browser, project_id, path, execution, locator),
                role_fence(self.browser) as live,
            ):
                reserve_intent(
                    self.wire(binding),
                    attempt_id,
                    policy,
                    quota=locked_job_quota(live, self.owner, "sponsored"),
                )
            return binding

        def settle(binding):
            finish_intent(
                binding,
                AttemptReceipt("terminal", UsageObservation(40, 10, 0, 0)),
                binding.attempt_id,
            )

        compiler = intent("reference_compiler", "compiler.1")
        curation = intent("obligation_curation", "branch.1")
        unsent = intent("obligation_curation", "branch.2")
        with (
            self.assertRaisesRegex(
                projects.ProjectError, "not durably registered|ownership changed"
            ),
            scope(compiler),
        ):
            self.fail("A legacy job cannot authorize auxiliary inference")
        with cloud_research._transaction() as db:
            db.execute("DELETE FROM jobs WHERE session_id=?", (self.run_id,))
        self.assertTrue(lifecycle.prepare_and_claim(path, record, 1))
        settle(claim(uuid4().hex))
        with (
            self.assertRaisesRegex(projects.ProjectError, "budget changed"),
            scope(compiler, replace(budget, call_limit=4)),
        ):
            self.fail("New auxiliary budget must not replace the existing cap")
        with self.assertRaisesRegex(projects.ProjectError, "not registered"):
            claim(compiler.attempt_id, compiler)
        with scope(compiler):
            with self.assertRaisesRegex(projects.ProjectError, "exact registered intent"):
                claim(compiler.attempt_id)
            with self.assertRaisesRegex(projects.ProjectError, "claim identity changed"):
                claim(compiler.attempt_id, replace(compiler, context_sha256="b" * 64))
            with self.assertRaisesRegex(projects.ProjectError, "budget changed"):
                claim(compiler.attempt_id, compiler, calls=4)
            binding = claim(compiler.attempt_id, compiler)
            with self.assertRaisesRegex(cloud_research.CloudResearchUnavailable, "already claimed"):
                claim(compiler.attempt_id, compiler)
            settle(binding)
        with self.assertRaisesRegex(projects.ProjectError, "claim identity changed"):
            claim(compiler.attempt_id, compiler)
        with (
            self.assertRaisesRegex(projects.ProjectError, "task already registered"),
            scope(replace(compiler, attempt_id=uuid4().hex)),
        ):
            self.fail("A logical task cannot be registered again")
        with self.assertRaises(asyncio.CancelledError), scope(curation):
            claim(curation.attempt_id, curation)
            raise asyncio.CancelledError
        with (
            scope(unsent),
            self.assertRaisesRegex(cloud_research.CloudResearchUnavailable, "call or token cap"),
        ):
            claim(unsent.attempt_id, unsent)
        with self.assertRaisesRegex(projects.ProjectError, "claim identity changed"):
            claim(unsent.attempt_id, unsent)
        with (
            self.assertRaisesRegex(projects.ProjectError, "task already registered"),
            scope(replace(unsent, attempt_id=uuid4().hex)),
        ):
            self.fail("An unsent task must not be recycled")
        with cloud_research._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 1)
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM calls WHERE session_id=?", (self.run_id,)
                ).fetchone()[0],
                3,
            )
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM admitted_research_auxiliary_intents_v1 WHERE closed=1"
                ).fetchone()[0],
                3,
            )
            row = db.execute(
                "SELECT p.state,p.held_units,p.token_hold,c.status FROM provider_attempts_v1 p "
                "JOIN calls c ON p.attempt_id=c.call_id WHERE p.attempt_id=?",
                (curation.attempt_id,),
            ).fetchone()
            self.assertEqual(
                (row["state"], row["token_hold"], row["status"]), ("unknown", 150, "unknown")
            )
            self.assertGreater(row["held_units"], 0)
        lifecycle.finish(path, record)

    async def test_settled_research_proof_requires_exact_ledger_and_original_cap(self):
        from sigma.provider_settlement_proof import read_research_settlement

        budget = ExecutionBudget(
            self.request.call_limit,
            self.request.token_limit,
            self.request.cost_limit,
            self.request.cost_scope,
            Limits(10, 4096, 4096, 50),
        )
        lifecycle = self.registration.research_jobs(self.browser, budget=budget)
        record = {
            "id": self.run_id,
            "idempotency_key": "funded-settlement-proof",
            "project_id": self.view.project.id,
            "project_path": self.view.path,
            "inference_admission_version": research_role_ingress.VERSION,
            "status": "interrupted",
        }
        with cloud_research._transaction() as db:
            db.execute("DELETE FROM jobs WHERE session_id=?", (self.run_id,))
        self.assertTrue(lifecycle.prepare_and_claim(self.view.path, record, 1))
        route = await self.select()
        binding = route.binding
        wire = self.wire(binding)
        lease = await route.authority.resolve(binding)
        args = {
            "path": self.view.path,
            "project_id": binding.project,
            "session_id": self.run_id,
            "attempt_id": binding.attempt_id,
            "claim_id": "proof-claim",
            "wire_sha256": wire.body_sha256,
            "family": binding.family,
            "model": binding.model,
            "effort": binding.effort,
            "budget": budget.auxiliary_budget(),
        }
        self.assertIsNone(read_research_settlement(**args))
        await route.authority.before_dispatch(wire, lease, "proof-claim")
        self.assertIsNone(read_research_settlement(**args))
        await route.authority.finish(binding, AttemptReceipt("unknown"), "proof-claim")
        self.assertIsNone(read_research_settlement(**args))
        usage = UsageObservation(40, 10, 0, 0)
        await route.authority.finish(binding, AttemptReceipt("terminal", usage, 200), "proof-claim")
        proof = read_research_settlement(**args)
        assert proof is not None
        self.assertEqual(proof.usage, usage)
        self.assertEqual(proof.funding, "sponsored")
        self.assertGreater(proof.charged_units or 0, 0)
        with cloud_research._transaction() as db:
            held = db.execute(
                "SELECT held_units FROM provider_attempts_v1 WHERE attempt_id=?",
                (binding.attempt_id,),
            ).fetchone()[0]
        self.assertEqual(proof.reserved_liability_units, held)
        self.assertGreater(held, proof.charged_units or 0)
        for changes in (
            {"claim_id": "other-claim"},
            {"attempt_id": uuid4().hex},
            {"wire_sha256": "a" * 64},
            {"project_id": "other-project"},
            {"session_id": uuid4().hex},
            {"family": "vertex"},
            {"model": "other-model"},
            {"effort": "other-effort"},
            {"budget": replace(budget, call_limit=budget.call_limit + 1).auxiliary_budget()},
        ):
            with self.subTest(changes=changes):
                self.assertIsNone(read_research_settlement(**{**args, **changes}))
        lifecycle.finish(self.view.path, record)
        with patch.dict(os.environ, {"SIGMA_CLOUD_SPONSORED_ENABLED": "0"}):
            self.assertEqual(read_research_settlement(**args), proof)
        # The proof is historical, not contingent on the old payer's availability.
        # Corrupting a single receipt projection or accounting row denies proof.
        for table, field, value, original in (
            ("provider_receipt_evidence_v1", "cached_input_tokens", 1, 0),
            ("provider_attempts_v1", "conflict", 1, 0),
            ("provider_attempts_v1", "held_units", held + 1, held),
            ("calls", "token_reservation", 51, 50),
        ):
            key = "call_id" if table == "calls" else "attempt_id"
            where = f"{key}=?"
            params = [binding.attempt_id]
            if table == "provider_receipt_evidence_v1":
                where += " AND digest=?"
                params.append(proof.receipt_digest)
            with cloud_research._transaction() as db:
                db.execute(f"UPDATE {table} SET {field}=? WHERE {where}", (value, *params))
            self.assertIsNone(read_research_settlement(**args))
            with cloud_research._transaction() as db:
                db.execute(f"UPDATE {table} SET {field}=? WHERE {where}", (original, *params))
            self.assertEqual(read_research_settlement(**args), proof)
        await route.authority.finish(
            binding, AttemptReceipt("terminal", UsageObservation(41, 10, 0, 0), 200), "proof-claim"
        )
        self.assertIsNone(read_research_settlement(**args))

    async def test_settled_research_proof_preserves_mixed_funding_and_rejects_auxiliary(self):
        from sigma.provider_accounting import Tariff
        from sigma.provider_admission import AdmissionPolicy, finish_intent, reserve_intent
        from sigma.provider_lifecycle import locked_job_quota, role_fence
        from sigma.provider_project_fence import project_admission_fence
        from sigma.provider_research_auxiliary import (
            ResearchAuxiliaryIntent,
            research_auxiliary_scope,
        )
        from sigma.provider_settlement_proof import read_research_settlement

        route = await self.select()
        path, project_id = self.view.path, self.view.project.id
        locator = execution_locator(self.browser, path)
        execution = ExecutionIdentity("session", self.run_id)
        budget = ExecutionBudget(6, 100000, Decimal("0.25"), "metered", Limits(10, 4096, 4096, 50))
        record = {
            "id": self.run_id,
            "idempotency_key": "mixed-settlement-proof",
            "project_id": project_id,
            "project_path": path,
            "inference_admission_version": research_role_ingress.VERSION,
            "status": "interrupted",
        }
        lifecycle = self.registration.research_jobs(self.browser, budget=budget)
        with cloud_research._transaction() as db:
            db.execute("DELETE FROM jobs WHERE session_id=?", (self.run_id,))
        self.assertTrue(lifecycle.prepare_and_claim(path, record, 1))
        tariff = Tariff("fixture", Decimal(2), Decimal(10), Decimal(1), Decimal(10))

        def claim(funding, *, intent=None, incomplete=False):
            if funding == "google_project":
                binding = replace(
                    route.binding,
                    attempt_id=uuid4().hex,
                    family="vertex",
                    kind="gemini",
                    funding=funding,
                    connection_id="fixture-google",
                    inference_principal="fixture-google-subject",
                    billing_project="fixture-project",
                    location="global",
                    model="gemini-3.5-flash",
                    openai_mode=None,
                )
            elif funding == "personal":
                binding = replace(
                    route.binding,
                    attempt_id=uuid4().hex,
                    kind="chatgpt",
                    funding=funding,
                    connection_id="fixture-personal",
                    inference_principal="fixture-personal-subject",
                    openai_mode=None,
                )
            elif funding == "api_key":
                binding = replace(
                    route.binding,
                    attempt_id=uuid4().hex,
                    kind="api_key",
                    funding=funding,
                    connection_id="fixture-direct-key",
                    inference_principal="cloud_personal_api_key:owner-hash",
                    authorization_generation="fixture-direct-key-generation",
                    openai_mode=None,
                )
            else:
                assert intent is not None
                binding = replace(route.binding, attempt_id=intent.attempt_id)
            wire = self.wire(binding)
            policy = AdmissionPolicy(
                self.run_id,
                "workspace",
                100,
                50,
                6,
                100000,
                Decimal("0.25"),
                None if funding == "personal" else tariff,
                True,
                "metered",
                self.browser.generation,
                locator,
                "research",
                research_auxiliary=intent,
            )
            with (
                project_admission_fence(self.browser, project_id, path, execution, locator),
                role_fence(self.browser) as live,
            ):
                reserve_intent(
                    wire,
                    binding.attempt_id,
                    policy,
                    quota=locked_job_quota(live, self.owner, funding),
                )
            usage = UsageObservation(40, None if incomplete else 10, 0, 0)
            finish_intent(binding, AttemptReceipt("terminal", usage, 200), binding.attempt_id)
            args = {
                "path": path,
                "project_id": project_id,
                "session_id": self.run_id,
                "attempt_id": binding.attempt_id,
                "claim_id": binding.attempt_id,
                "wire_sha256": wire.body_sha256,
                "family": binding.family,
                "model": binding.model,
                "effort": binding.effort,
                "budget": budget.auxiliary_budget(),
            }
            return args

        google = claim("google_project")
        personal = claim("personal")
        unknown = claim("google_project", incomplete=True)
        direct = claim("api_key")
        direct_unknown = claim("api_key", incomplete=True)
        compiler = ResearchAuxiliaryIntent(
            path, project_id, self.run_id, "compiler.1", uuid4().hex, "reference_compiler", "a" * 64
        )
        with research_auxiliary_scope(
            self.browser,
            compiler,
            budget=budget.auxiliary_budget(),
            funding="sponsored",
            verify_checkpoint=lambda: None,
        ):
            auxiliary = claim("sponsored", intent=compiler)
        first = read_research_settlement(**google)
        second = read_research_settlement(**personal)
        direct_proof = read_research_settlement(**direct)
        assert first is not None and second is not None and direct_proof is not None
        self.assertEqual(direct_proof.funding, "api_key")
        self.assertGreater(direct_proof.charged_units or 0, 0)
        self.assertEqual(direct_proof.usage, first.usage)
        direct_binding = historical_binding(direct["attempt_id"])
        assert direct_binding is not None
        self.assertEqual((direct_binding.kind, direct_binding.funding), ("api_key", "api_key"))
        self.assertEqual(direct_binding.effective_openai_mode(), "api_key")
        self.assertEqual(direct_binding.connection_id, "fixture-direct-key")
        self.assertEqual(direct_binding.authorization_generation, "fixture-direct-key-generation")
        self.assertNotIn("openai_mode", _binding_json(direct_binding))
        self.assertIsNone(read_research_settlement(**direct_unknown))
        self.assertEqual((first.funding, second.funding), ("google_project", "personal"))
        self.assertGreater(first.charged_units or 0, 0)
        self.assertIsNone(second.charged_units)
        self.assertIsNone(second.reserved_liability_units)
        # Google-project liability is stored in original provider units, not
        # in the Sponsored USD call projection (which must remain zero).
        with cloud_research._transaction() as db:
            held = db.execute(
                "SELECT held_units FROM provider_attempts_v1 WHERE attempt_id=?",
                (google["attempt_id"],),
            ).fetchone()[0]
        self.assertEqual(first.reserved_liability_units, held)
        self.assertGreater(held, first.charged_units or 0)
        self.assertEqual(first.usage, second.usage)
        self.assertIsNone(read_research_settlement(**unknown))
        self.assertIsNone(read_research_settlement(**auxiliary))
        with cloud_research._transaction() as db:
            rows = db.execute(
                "SELECT p.funding,p.state,c.amount_usd,c.maximum_liability_usd "
                "FROM provider_attempts_v1 p JOIN calls c ON p.attempt_id=c.call_id "
                "WHERE p.job_id=? ORDER BY p.funding,p.state",
                (self.run_id,),
            ).fetchall()
            self.assertEqual(len(rows), 6)
            direct_rows = [row for row in rows if row["funding"] == "api_key"]
            self.assertEqual({row["state"] for row in direct_rows}, {"settled", "unknown"})
            self.assertEqual(len(direct_rows), 2)
            for row in rows:
                if row["funding"] != "sponsored":
                    self.assertEqual(tuple(row)[2:], (0, 0))
        lifecycle.finish(path, record)
        self.assertEqual(read_research_settlement(**google), first)
        self.assertEqual(read_research_settlement(**personal), second)
        self.assertEqual(read_research_settlement(**direct), direct_proof)
        self.assertEqual(historical_binding(direct["attempt_id"]), direct_binding)
        self.assertIsNone(read_research_settlement(**direct_unknown))

    async def test_registered_funded_unknown_hold_on_worker_exit(self):
        lifecycle = self.registration.research_jobs(
            self.browser,
            budget=ExecutionBudget(
                self.request.call_limit,
                self.request.token_limit,
                self.request.cost_limit,
                self.request.cost_scope,
                Limits(10, 4096, 4096, 50),
            ),
        )
        record = {
            "id": self.run_id,
            "idempotency_key": "funded-unknown",
            "project_id": self.view.project.id,
            "project_path": self.view.path,
            "inference_admission_version": research_role_ingress.VERSION,
            "status": "interrupted",
        }
        with cloud_research._transaction() as db:
            db.execute("DELETE FROM jobs WHERE session_id=?", (self.run_id,))
        self.assertTrue(lifecycle.prepare_and_claim(self.view.path, record, 1))
        route = await self.select()
        lease = await route.authority.resolve(route.binding)
        await route.authority.before_dispatch(self.wire(route.binding), lease, "claim")
        with cloud_research._transaction() as db:
            before = db.execute("SELECT held_units,token_hold FROM provider_attempts_v1").fetchone()
            self.assertIsNotNone(before)
        # Save/receipt interruption: no outcome is known and the worker is exiting.
        lifecycle.finish(self.view.path, record)
        self.assertEqual(cloud_research.job_status(self.run_id), "interrupted")
        with cloud_research._transaction() as db:
            row = db.execute(
                "SELECT state,held_units,token_hold FROM provider_attempts_v1"
            ).fetchone()
            self.assertEqual(tuple(row), ("unknown", *tuple(before)))
            self.assertEqual(db.execute("SELECT status FROM calls").fetchone()[0], "unknown")
        self.assertTrue(lifecycle.prepare_and_claim(self.view.path, record, 1))
        with self.assertRaisesRegex(
            cloud_research.CloudResearchUnavailable, "Provider attempt already claimed"
        ):
            await route.authority.before_dispatch(self.wire(route.binding), lease, "replay")
        lifecycle.finish(self.view.path, record)

    async def test_auto_rejects_changed_reviewed_dispatch_priority(self):
        route = await self.select()
        lease = await route.authority.resolve(route.binding)
        with (
            patch.object(
                provider_resolver,
                "supported_dispatch_kinds",
                return_value=frozenset({"chatgpt", "chatgpt_sponsored"}),
            ),
            self.assertRaisesRegex(projects.ProjectError, "Saved provider selection changed"),
        ):
            await route.authority.before_dispatch(self.wire(route.binding), lease, "claim")
        with cloud_research._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)

    async def test_registered_funded_job_lifecycle(self):
        record = {
            "id": self.run_id,
            "idempotency_key": "funded-lifecycle",
            "project_id": self.view.project.id,
            "project_path": self.view.path,
            "mode": "api_key",
            "cost_status": "available",
            "call_limit": 10,
            "duration_limit_minutes": 10,
            "maximum_estimated_cost_usd": 0.25,
            "max_concurrent_sessions": 1,
        }
        # Replace the direct ledger fixture with the actual admission path.
        with cloud_research._transaction() as db:
            db.execute("DELETE FROM jobs WHERE session_id=?", (self.run_id,))
        cloud_research.prepare_job(record)
        self.assertEqual(cloud_research.job_status(self.run_id), "queued")
        await self.select()
        identity = RoleIdentity(
            self.view.path,
            self.view.project.id,
            self.run_id,
            "strategy",
            "investigator",
            1,
            "funded-attempt",
        )
        # Exercise the ledger in isolation; registered dispatch requires a scheduler checkpoint.
        route = await self.resolver.route(replace(self.request, attempt_id=identity.attempt_id))
        lease = await route.authority.resolve(route.binding)
        with self.assertRaisesRegex(
            cloud_research.CloudResearchUnavailable, "Provider attempt has no active authorized job"
        ):
            await route.authority.before_dispatch(self.wire(route.binding), lease, "queued-claim")
        self.assertTrue(cloud_research.claim_job(self.run_id, project_limit=1))
        self.assertFalse(cloud_research.claim_job(self.run_id, project_limit=1))
        await route.authority.before_dispatch(self.wire(route.binding), lease, "running-claim")
        cloud_research.sync_job({**record, "status": "stopped"})
        self.assertEqual(cloud_research.job_status(self.run_id), "stopping")
        successor = await self.resolver.route(replace(self.request, attempt_id="stopped-attempt"))
        successor_lease = await successor.authority.resolve(successor.binding)
        with self.assertRaisesRegex(
            cloud_research.CloudResearchUnavailable, "Provider attempt has no active authorized job"
        ):
            await successor.authority.before_dispatch(
                self.wire(successor.binding), successor_lease, "stopped-claim"
            )
        await route.authority.finish(
            route.binding,
            AttemptReceipt("terminal", UsageObservation(123, 17, 2, 0), 200),
            "running-claim",
        )
        cloud_research.release_job(self.run_id, paused=True)
        self.assertEqual(cloud_research.job_status(self.run_id), "paused")
        with cloud_research._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 1)

    async def test_registered_paper_rejects_inflated_output_cap(self):
        await self.select()
        budget = ExecutionBudget(10, 100000, Decimal("0.25"), "metered", Limits(10, 4096, 4096, 50))
        resolver = self.registration.paper_resolver(
            self.browser,
            project_id=self.view.project.id,
            project_path=self.view.path,
            run_id=str(uuid4()),
            job_id=str(uuid4()),
            budget=budget,
        )
        with self.assertRaisesRegex(projects.ProjectError, "Paper execution binding changed"):
            await resolver("wrong-project", self.view.path, "Fixture")
        route = await resolver(self.view.project.id, self.view.path, "Fixture")
        self.assertEqual(route.limits, budget.limits)
        self.assertEqual(
            paper_inference._effective_limits(route, {"max_output_tokens": 20}, 90, 9000),
            Limits(10, 4096, 4096, 20),
        )

        class Fixture(BaseModel):
            value: str

        with self.assertRaisesRegex(projects.ProjectError, "trusted admission limit"):
            await paper_inference.dispatch(
                route,
                {
                    "model": route.binding.model,
                    "reasoning": {"effort": route.binding.effort},
                    "max_output_tokens": 51,
                },
                Fixture,
                90,
                9000,
            )
        with cloud_research._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)

    async def test_registered_router_rejects_other_owner(self):
        app = FastAPI()
        app.include_router(self.registration.router())
        other_raw = uuid4().hex
        other_email = "other@example.invalid"
        with cloud_auth._db(cloud_auth.config()) as db:
            db.execute(
                "INSERT INTO grants(kind,value,role,active,updated_at) VALUES ('email',?,'member',1,?)",
                (other_email, cloud_auth._now()),
            )
            login_sessions.issue(
                db, other_raw, "other-owner", other_email, cloud_auth._now(), persistent=True
            )
        other = BrowserAuthority.verify(other_raw)
        self.assertNotEqual(other.owner, self.owner)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://localhost:9999"
        ) as client:
            with patch.object(cloud_auth, "_raw_session", side_effect=[self.raw, other_raw]):
                response = await client.get("/api/ai/providers")
            self.assertEqual(response.status_code, 401)
            with patch.object(cloud_auth, "_raw_session", return_value=other_raw):
                response = await client.get("/api/ai/providers")
            self.assertEqual(response.status_code, 401)

    async def test_registered_router_rejects_changed_browser_proof(self):
        app = FastAPI()
        app.include_router(self.registration.router())
        second_raw = uuid4().hex
        with cloud_auth._db(cloud_auth.config()) as db:
            login_sessions.issue(
                db, second_raw, self.owner, self.email, cloud_auth._now(), persistent=True
            )
        second = BrowserAuthority.verify(second_raw)
        self.assertNotEqual(second.generation, self.browser.generation)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://localhost:9999"
        ) as client:
            with patch.object(cloud_auth, "_raw_session", side_effect=[self.raw, second_raw]):
                response = await client.get("/api/ai/providers")
            self.assertEqual(response.status_code, 401)
            with patch.object(cloud_auth, "_raw_session", return_value=self.raw):
                response = await client.get("/api/ai/providers")
            self.assertEqual(response.status_code, 200)

    async def test_native_sponsored_claim_preserves_designation_and_exact_selection(self):
        from contextlib import asynccontextmanager

        from sigma import ai_store, chatgpt_auth, provider_openai_authority
        from sigma.provider_router import ProviderSnapshot, SelectedTransportMode
        from sigma.provider_routing import ConnectionOption, ModelEvidence, ReviewedCapability
        from sigma.provider_settings import ProviderSettings

        sponsor_email = "designated@example.invalid"
        original_token = "fixture-native-plan-token"
        with patch.dict(
            os.environ,
            {
                "SIGMA_CLOUD_INFERENCE_PROVIDER": "chatgpt",
                "SIGMA_CLOUD_SPONSOR_EMAIL": sponsor_email,
            },
        ):
            async with ai_store.sponsor_transaction() as state:
                state["mode"] = "chatgpt"
                account = {
                    "email": sponsor_email,
                    "access_token": original_token,
                    "expires_at": time.time() + 3600,
                    "scopes": sorted(chatgpt_auth.PLAN_SCOPES),
                }
                state["accounts"] = {
                    "designated": account,
                    "unrelated": {
                        **account,
                        "email": "other@example.invalid",
                        "access_token": "unrelated-fixture-token",
                    },
                }
                state["active"] = "unrelated"
            async with provider_openai_authority.sponsored_plan_credential_fence(
                self.browser
            ) as native_context:
                self.assertEqual(native_context["token"], original_token)
                self.assertEqual(native_context["mode"], "chatgpt")
                self.assertTrue(native_context["identity"].endswith(":designated"))
                scope = provider_openai_authority.context_scope(
                    self.browser, "chatgpt_sponsored", native_context
                )

            store = ProviderSettings(
                self.store._path.parent / "native-fixture.sqlite3", explicit_only=True
            )
            initial = store.initialize(self.owner)
            connection_id = scope.connection_id
            option = ConnectionOption(
                self.owner, connection_id, "chatgpt_sponsored", "available", True
            )
            capability = ReviewedCapability(
                "gpt-6.1-sol", "Fixture", (("high", "High"),), True, True
            )
            evidence = ModelEvidence(scope, "gpt-6.1-sol", True, True, "available")
            transport_mode: SelectedTransportMode | None = "chatgpt"

            @asynccontextmanager
            async def snapshot(session, selected_id):
                yield ProviderSnapshot(
                    session.owner,
                    session.generation,
                    (option,),
                    True,
                    False,
                    None,
                    scope if selected_id else None,
                    ((capability, evidence),) if selected_id else (),
                    transport_mode if selected_id else None,
                )

            def policy(request, wire, principal):
                return reviewed_policy(self.browser, request, wire, principal)

            # Synthetic evidence is deliberately scoped to this offline fixture;
            # production registration has no native Sponsored verifier installed.
            def verified(binding, output_tokens):
                return (
                    binding.inference_principal == scope.inference_principal
                    and binding.authorization_generation == scope.authorization_generation
                    and binding.effective_openai_mode() == "chatgpt"
                    and output_tokens == 50
                )

            resolver = RouteResolver(
                self.browser,
                store,
                snapshot,
                policy,
                bounded_vertex_admission=True,
                sponsored_bound_verifier=verified,
            )
            with self.assertRaises(projects.ProjectError):
                await resolver.route(self.request)  # unchosen, no auto payer
            selected = store.mutate(
                self.owner,
                self.browser.generation,
                str(uuid4()),
                action="select",
                expected_revision=initial.revision,
                connection_id=connection_id,
                verified_connections={connection_id: "chatgpt_sponsored"},
            )
            preference = store.mutate(
                self.owner,
                self.browser.generation,
                str(uuid4()),
                action="preference",
                expected_revision="0",
                connection_id=connection_id,
                verified_connections={connection_id: "chatgpt_sponsored"},
                model_id="gpt-6.1-sol",
                thinking_id="high",
                current_scope=scope,
                capability=capability,
                evidence=evidence,
            )
            self.assertEqual(preference["status"], "applied")
            transport_mode = None
            with self.assertRaisesRegex(projects.ProjectError, "transport is unavailable"):
                await resolver.route(self.request)
            transport_mode = "chatgpt"
            route = await resolver.route(self.request)
            self.assertEqual(route.binding.effective_openai_mode(), "chatgpt")
            self.assertEqual(route.binding.funding, "sponsored")
            body = json.dumps(
                {
                    "model": route.binding.model,
                    "store": False,
                    "stream": True,
                    "max_output_tokens": 50,
                    "reasoning": {"effort": "high"},
                    "input": [{"role": "user", "content": "Fixture"}],
                }
            ).encode()
            wire = WireAdmission(
                route.binding, hashlib.sha256(body).hexdigest(), len(body), 50, body
            )
            with patch.object(
                provider_openai_authority, "sponsored_auth_context", return_value=native_context
            ):
                lease = await route.authority.resolve(route.binding)
                # The actual account-store writer rotates the designated credential.
                async with ai_store.sponsor_transaction() as state:
                    state["accounts"]["designated"]["access_token"] = "rotated-fixture"
                with self.assertRaises(projects.ProjectError):
                    await route.authority.before_dispatch(wire, lease, "rotated")
                async with ai_store.sponsor_transaction() as state:
                    state["accounts"]["designated"]["access_token"] = original_token
                # A same-connection selection CAS also invalidates the old claim.
                store.mutate(
                    self.owner,
                    self.browser.generation,
                    str(uuid4()),
                    action="select",
                    expected_revision=selected["revision"],
                    connection_id=connection_id,
                    verified_connections={connection_id: "chatgpt_sponsored"},
                )
                with self.assertRaises(projects.ProjectError):
                    await route.authority.before_dispatch(wire, lease, "stale")
                with cloud_research._transaction() as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)
                route = await resolver.route(self.request)
                lease = await route.authority.resolve(route.binding)
                wire = replace(wire, binding=route.binding)
                await route.authority.before_dispatch(wire, lease, "native")
                await route.authority.finish(
                    route.binding,
                    AttemptReceipt("terminal", UsageObservation(100, 10, 0, 0), 200),
                    "native",
                )
            with cloud_research._transaction() as db:
                row = db.execute(
                    "SELECT funding,state,charged_units FROM provider_attempts_v1"
                ).fetchone()
                self.assertEqual(tuple(row)[:2], ("sponsored", "settled"))
                self.assertGreater(row["charged_units"], 0)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 1)

    async def test_wrong_token_mode_owner_and_revoke_before_claim(self):
        route = await self.select()
        lease = await route.authority.resolve(route.binding)
        for credentials in (
            {**lease.credential, "token": "different-token"},
            {**lease.credential, "mode": "chatgpt"},
        ):
            with self.assertRaises(projects.ProjectError):
                await route.authority.before_dispatch(
                    self.wire(route.binding), CredentialLease(route.binding, credentials), "claim"
                )
        with self.assertRaises(projects.ProjectError):
            await route.authority.resolve(replace(route.binding, owner="different-owner"))
        with (
            patch.dict(os.environ, {"SIGMA_CLOUD_INFERENCE_PROVIDER": "chatgpt"}),
            self.assertRaises(projects.ProjectError),
        ):
            await route.authority.before_dispatch(self.wire(route.binding), lease, "claim")
        with cloud_auth._db(cloud_auth.config()) as db:
            db.execute("DELETE FROM sessions WHERE subject=?", (self.owner,))
        with self.assertRaises(projects.ProjectError):
            await route.authority.before_dispatch(self.wire(route.binding), lease, "claim")
        with cloud_research._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)

    async def test_policy_factory_cannot_omit_or_increase_cumulative_input_cap(self):
        await self.select()
        request = replace(self.request, cumulative_input_limit=20000)
        route = await self.resolver.route(request)
        lease = await route.authority.resolve(route.binding)
        original = self.resolver.policy_factory
        for cap in (None, 20001):

            def changed_policy(request, wire, principal, cap=cap):
                return replace(original(request, wire, principal), cumulative_input_limit=cap)

            with (
                patch.object(self.resolver, "policy_factory", changed_policy),
                self.assertRaisesRegex(projects.ProjectError, "budget policy changed"),
            ):
                await route.authority.before_dispatch(self.wire(route.binding), lease, "claim")
        with cloud_research._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)

    async def test_claim_then_logout_settlement_exact_under_low_decimal_precision(self):
        route = await self.select()
        lease = await route.authority.resolve(route.binding)
        with localcontext() as context:
            context.prec = 2
            await route.authority.before_dispatch(self.wire(route.binding), lease, "claim")
        with cloud_research._transaction() as db:
            row = db.execute("SELECT held_units FROM provider_attempts_v1").fetchone()
            assert row is not None
            expected = (self.wire(route.binding).body_bytes + 8192) * 2500 + 50 * 10000
            self.assertEqual(row["held_units"], expected)
        with cloud_auth._db(cloud_auth.config()) as db:
            db.execute("DELETE FROM sessions WHERE subject=?", (self.owner,))
        with localcontext() as context:
            context.prec = 2
            await route.authority.finish(
                route.binding,
                AttemptReceipt("terminal", UsageObservation(123, 17, 2, 0), 200),
                "claim",
            )
        with cloud_research._transaction() as db:
            row = db.execute("SELECT state,charged_units FROM provider_attempts_v1").fetchone()
            assert row is not None
            self.assertEqual(row["state"], "settled")
            self.assertEqual(row["charged_units"], 121 * 2500 + 2 * 100 + 17 * 10000)
        self.assertEqual(historical_binding(route.binding.attempt_id), route.binding)
        self.assertIn('"openai_mode":"api_key"', _binding_json(route.binding))
        self.assertNotIn("openai_mode", _binding_json(replace(route.binding, openai_mode=None)))


class MoneyUnitsTests(unittest.TestCase):
    def test_exact_rounding_both_directions(self):
        with localcontext() as context:
            context.prec = 2
            self.assertEqual(_units(Decimal("0.1234567891")), 123456790)
            self.assertEqual(cloud_research._ceiling_units(Decimal("0.1234567891")), 123456789)
            self.assertEqual(cloud_research._usd_units(Decimal("0.1234567891")), 123456790)
            self.assertEqual(_units(Decimal("1e-99999")), 1)
            self.assertEqual(cloud_research._ceiling_units(Decimal("1e-99999")), 0)


if __name__ == "__main__":
    unittest.main()
