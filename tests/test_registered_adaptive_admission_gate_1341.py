"""Signed-in negative gate for unsupported registered adaptive verification policy."""

import os
import unittest
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi import FastAPI
from test_registered_gemini_paper_http_1341 import make_gemini_fixture

from sigma import (
    api,
    chat,
    cloud_auth,
    cloud_research,
    cloud_workspaces,
    projects,
    provider_admission,
    research_role_ingress,
    research_sessions,
)
from sigma.context_optimization import OptimizationConfig
from sigma.inference_adapter import Limits
from sigma.provider_registration import ExecutionBudget


class RegisteredAdaptiveAdmissionGate(unittest.IsolatedAsyncioTestCase):
    async def test_adaptive_verification_dependency_start_fails_before_physical_claim(self):
        fixture = make_gemini_fixture()
        await fixture.asyncSetUp()
        self.addCleanup(fixture.doCleanups)
        self.addCleanup(fixture.google.tmp.cleanup)
        self.addAsyncCleanup(fixture.google.client.aclose)
        await fixture.select_gemini()
        workspace = cloud_workspaces.current()
        assert workspace is not None
        path, project_id = fixture.view.path, fixture.view.project.id
        first = projects.create_strategy(path, "First approach", "Test a finite boundary.")
        peer = projects.create_strategy(path, "Peer approach", "Test an independent consequence.")
        first_id = first.project.strategies[-1].id
        peer_id = peer.project.strategies[-1].id
        research_sessions.save_limits(
            path, {**research_sessions.DEFAULT_LIMITS, "research_rounds": 3, "model_calls": 12}
        )
        registration = fixture.registration
        application = FastAPI()
        application.exception_handlers.update(api.app.exception_handlers)
        application.router.routes.extend(api.app.router.routes)
        application.include_router(registration.router())
        application.state.provider_registration = registration
        application.state.provider_registration_enabled = True
        application.middleware("http")(cloud_auth.middleware)
        budget = ExecutionBudget(
            18, 20000000, Decimal(100), "all_provider", Limits(30, 500000, 1000000, 4000)
        )
        policy_calls = []

        async def policy(browser, candidate_project, candidate_path, operation, operation_id):
            self.assertEqual(browser, fixture.browser)
            self.assertEqual((candidate_project, candidate_path), (project_id, path))
            self.assertEqual(operation, "start")
            policy_calls.append(operation_id)
            return budget

        application.state.registered_execution_budget_policy = policy

        def ledger():
            with cloud_research._transaction() as db:
                return {
                    table: [tuple(row) for row in db.execute(f"SELECT * FROM {table}")]
                    for table in (
                        "jobs",
                        "calls",
                        "provider_attempts_v1",
                        "provider_job_caps_v1",
                        "provider_binding_evidence_v1",
                        "provider_receipt_evidence_v1",
                    )
                }

        # Physical ledger tables are lazily created on first claim. Initialize
        # the real schema before capturing the no-claim baseline.
        with cloud_research._transaction() as db:
            provider_admission._schema(db)
        before = ledger()
        profile = {
            "SIGMA_RESEARCH_ITERATION_CONTRACT": "paired-v1",
            "SIGMA_RESEARCH_ITERATION_POLICY": "adaptive-v1",
            "SIGMA_RESEARCH_SCHEDULE_POLICY": "adaptive-schedule-v1",
            "SIGMA_RESEARCH_CONTEXT_POLICY": "targeted-v1",
            "SIGMA_OBLIGATION_ATTENTION": "attention-v2",
        }
        key = str(uuid4())
        payload = {
            "path": path,
            "expected_project_id": project_id,
            "expected_binding": fixture.connection,
            "strategy_id": first_id,
            "strategy_ids": [first_id, peer_id],
            "idempotency_key": key,
            "session_settings": {"turn_limit": 3, "supervisor_mode": "none"},
        }
        with (
            patch.dict(os.environ, profile),
            patch.object(cloud_auth, "current_principal", fixture.real_principal),
            patch.object(cloud_workspaces, "workspace_for_subject", return_value=workspace),
            patch.object(api, "_PROVIDER_RELEASE_READY", True),
            patch.object(OptimizationConfig, "for_new_session", return_value=OptimizationConfig()),
            patch.object(
                research_sessions, "auth_context", side_effect=AssertionError("Legacy auth")
            ),
            patch.object(
                research_sessions,
                "configuration",
                side_effect=AssertionError("Legacy configuration"),
            ),
            patch.object(chat, "respond", side_effect=AssertionError("Legacy supervisor")),
            patch.object(
                research_role_ingress,
                "dispatch_openai",
                side_effect=AssertionError("Unexpected wire"),
            ),
            patch.object(
                research_role_ingress,
                "dispatch_vertex_raw",
                side_effect=AssertionError("Unexpected wire"),
            ),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=application),
                base_url="http://localhost:9999",
                cookies={"sigma_session": fixture.raw},
                headers={"Origin": "http://localhost:9999"},
            ) as client:
                for _ in range(2):
                    denied = await client.post(
                        "/api/projects/research-sessions/start", json=payload
                    )
                    self.assertEqual(denied.status_code, 400, denied.text)
                    self.assertIn("requires its existing execution path", denied.text)
                    self.assertEqual(ledger(), before)
                    self.assertEqual(fixture.entitlements, [])
        self.assertEqual(policy_calls, [key, key])


if __name__ == "__main__":
    unittest.main()
