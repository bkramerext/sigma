"""Actual registered proposal lifecycle, with offline HTTP and explicit crash/race seams."""

import asyncio
import hashlib
import json
import os
import unittest
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
import httpx2
import test_provider_sponsored_route_1340 as registered
import test_registered_gemini_paper_http_1341 as gemini_fixture
from fastapi import FastAPI

from sigma import (
    api,
    cloud_auth,
    cloud_research,
    cloud_workspaces,
    project_collaboration,
    projects,
    proposals,
    strategy_inference_ingress,
)
from sigma.inference_adapter import Limits, dispatch_openai
from sigma.inference_vertex import dispatch_vertex_raw
from sigma.provider_managed_legacy import (
    NativeLegacySelection,
    current_native_selection,
    use_native_selection,
)
from sigma.provider_project_fence import ExecutionIdentity
from sigma.provider_registration import ExecutionBudget
from sigma.provider_router import SelectedProvider
from sigma.provider_resolver import RouteResolver


class RegisteredProposalLifecycleTests(registered.SponsoredRouteTests):
    def budget(self):
        return ExecutionBudget(
            1, 200000, Decimal("0.25"), "metered", Limits(5, 200000, 20000, 1000)
        )

    def forbidden_lifecycle(
        self, *_args
    ) -> AbstractAsyncContextManager[proposals.AdmittedProposalRoute]:
        raise AssertionError("A replay must not open another funded auxiliary job")

    def receipt(self):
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

    def assert_funded_attempt(self, operation, state):
        with cloud_research._transaction() as db:
            rows = db.execute(
                "SELECT a.owner,a.workspace_id,a.project_id,a.operation_id,a.kind,j.status,"
                "p.funding,p.state,p.operation_id,p.attempt_id,p.receipt_digest,p.held_units,"
                "p.charged_units FROM admitted_auxiliary_jobs_v1 a "
                "JOIN jobs j ON a.job_id=j.session_id "
                "JOIN provider_attempts_v1 p ON p.job_id=a.job_id"
            ).fetchall()
            self.assertEqual(len(rows), 1)
            row = rows[0]
            self.assertEqual(
                tuple(row)[:9],
                (
                    self.owner,
                    "workspace",
                    self.view.project.id,
                    operation,
                    "proposal",
                    "terminal",
                    "sponsored",
                    state,
                    operation,
                ),
            )
            self.assertGreater(row["held_units"], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 1)
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM admitted_auxiliary_jobs_v1").fetchone()[0], 1
            )
            receipts = db.execute(
                "SELECT state,input_tokens,output_tokens,cached_input_tokens "
                "FROM provider_receipt_evidence_v1 WHERE attempt_id=?",
                (row["attempt_id"],),
            ).fetchall()
            if state == "settled":
                self.assertTrue(row["receipt_digest"])
                self.assertGreater(row["charged_units"], 0)
                self.assertEqual([tuple(item) for item in receipts], [("terminal", 100, 10, 0)])
            else:
                self.assertIsNone(row["charged_units"])
                self.assertTrue(any(item["state"] == "unknown" for item in receipts))

    async def test_native_preview_preserves_logical_marker_and_replay(self):
        path, project_id = self.view.path, self.view.project.id
        operation = str(uuid4())
        selected = Mock(spec=SelectedProvider)
        selected.model = "gpt-6.1-sol"
        selected.effort = "high"
        selected.kind = "chatgpt"
        selected.connection_id = "fixture-native-personal"
        credential = {
            "mode": "chatgpt",
            "status": "connected",
            "identity": "fixture-native-identity",
            "token": "fixture-native-token",
        }
        claims, sends = [], []
        response = self.receipt().json()
        response["output"][0]["content"][0]["text"] = json.dumps(
            {"markdown": "## Independent boundary test"}
        )

        def original_claim(live, selection, candidate_project, candidate_path, wire, estimate):
            self.assertEqual((candidate_project, candidate_path), (project_id, path))
            self.assertIs(selection, selected)
            self.assertEqual(wire["model"], selected.model)
            self.assertEqual(wire["reasoning"], {"effort": selected.effort})
            self.assertTrue(wire["stream"])
            self.assertNotIn("max_output_tokens", wire)
            self.assertEqual(estimate, 8000)
            claims.append(wire)
            return None  # Personal has no Sponsored reservation.

        @asynccontextmanager
        async def lifecycle(candidate_path, candidate_project, request_id, owner):
            self.assertEqual((candidate_path, candidate_project), (path, project_id))
            self.assertEqual(request_id, operation)
            native = NativeLegacySelection(
                self.registration,
                self.browser,
                selected,
                project_id,
                path,
                execution=ExecutionIdentity("preview", operation),
                claim_port=original_claim,
            )
            with use_native_selection(native):
                yield None

        async def resolve():
            self.assertIsNotNone(current_native_selection())
            return credential

        async def claim(scoped, binding, candidate_project, candidate_path, wire, estimate):
            self.assertEqual(binding, credential)
            self.assertEqual(scoped.execution, ExecutionIdentity("preview", operation))
            self.assertEqual(
                proposals.inference_status(path, project_id, operation)["status"],
                "dispatched",
            )
            assert scoped.claim_port is not None
            with projects.project_read_lock(path):
                return scoped.claim_port(
                    Mock(), selected, candidate_project, candidate_path, wire, estimate
                )

        async def handler(request):
            self.assertEqual(len(claims), 1)
            self.assertEqual(json.loads(request.content), claims[0])
            sends.append(request)
            return httpx.Response(200, json=response)

        client = httpx.AsyncClient
        with (
            patch.object(proposals, "auth_context", side_effect=resolve),
            patch.object(
                proposals,
                "configuration",
                return_value={
                    "model": selected.model,
                    "reasoning_effort": selected.effort,
                    "available": True,
                },
            ),
            patch.object(
                NativeLegacySelection, "claim_project_attempt", autospec=True, side_effect=claim
            ),
            patch.object(proposals, "completed", return_value=response),
            patch.object(
                proposals.httpx,
                "AsyncClient",
                side_effect=lambda **kwargs: client(
                    transport=httpx.MockTransport(handler), **kwargs
                ),
            ),
            patch(
                "sigma.model_dispatch.private_response_if_selected",
                side_effect=AssertionError("Ambient worker fallback"),
            ),
            patch.object(
                cloud_research,
                "start_provider_attempt",
                side_effect=AssertionError("Ambient billing fallback"),
            ),
        ):
            accepted = await proposals.run_admitted_preview(
                path, project_id, operation, "", suggestion_only=True, lifecycle=lifecycle
            )
            replay = await proposals.run_admitted_preview(
                path,
                project_id,
                operation,
                "",
                suggestion_only=True,
                lifecycle=self.forbidden_lifecycle,
            )
        self.assertEqual(replay, accepted)
        self.assertEqual(accepted["markdown"], "## Independent boundary test")
        self.assertEqual(len(sends), 1)
        self.assertEqual(len(claims), 1)
        self.assertIsNone(current_native_selection())

    async def test_registered_candidate_recovery_and_replay(self):
        await self.select()
        path, project_id = self.view.path, self.view.project.id
        operation = str(uuid4())
        lifecycle = self.registration.proposal_lifecycle(self.browser, self.budget())
        sends = []

        async def handler(request):
            sends.append(request)
            return self.receipt()

        async def adapter(prepared, **kwargs):
            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handler))

        with (
            patch.object(
                strategy_inference_ingress, "dispatch_proposal_openai", side_effect=adapter
            ),
            patch.object(proposals, "auth_context", side_effect=AssertionError("Legacy auth")),
            patch.object(
                proposals,
                "commit_inference_candidate",
                side_effect=projects.ProjectError("Fixture crash before candidate commit"),
            ),
            self.assertRaisesRegex(projects.ProjectError, "Fixture crash"),
        ):
            await proposals.run_admitted_strategy_inference(path, project_id, operation, lifecycle)
        self.assertEqual(
            proposals.inference_status(path, project_id, operation)["status"], "provider_completed"
        )
        self.assertFalse(projects.inspect_project(path).project.strategies)
        self.assert_funded_attempt(operation, "settled")
        accepted = await proposals.run_admitted_strategy_inference(
            path, project_id, operation, self.forbidden_lifecycle
        )
        replay = await proposals.run_admitted_strategy_inference(
            path, project_id, operation, self.forbidden_lifecycle
        )
        self.assertEqual(accepted["inference_status"], "completed")
        self.assertEqual(replay["strategy"]["id"], accepted["strategy"]["id"])
        self.assertEqual(accepted["strategy"]["provenance"]["provider"], "openai")
        self.assertEqual(len(sends), 1)
        self.assertEqual(len(projects.inspect_project(path).project.strategies), 1)
        self.assert_funded_attempt(operation, "settled")

    async def test_registered_post_wire_cancellation_retains_liability(self):
        await self.select()
        path, project_id = self.view.path, self.view.project.id
        operation = str(uuid4())
        lifecycle = self.registration.proposal_lifecycle(self.browser, self.budget())
        sent = asyncio.Event()
        other = projects.initialize_project(
            Path(path).with_name("other.sigma"), "Other fixture", "Another question"
        )
        project_collaboration.register_owner(other)
        sends = []

        async def handler(request):
            sends.append(request)
            sent.set()
            await asyncio.Event().wait()
            raise AssertionError("Cancelled wire continued")

        async def adapter(prepared, **kwargs):
            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handler))

        with (
            patch.object(
                strategy_inference_ingress, "dispatch_proposal_openai", side_effect=adapter
            ),
            patch.object(proposals, "auth_context", side_effect=AssertionError("Legacy auth")),
        ):
            task = asyncio.create_task(
                proposals.run_admitted_strategy_inference(path, project_id, operation, lifecycle)
            )
            try:
                await asyncio.wait_for(sent.wait(), timeout=5)
                missing = await proposals.cancel_admitted_inference(
                    other.path, other.project.id, operation
                )
                self.assertEqual(missing, {"status": "not_found"})
                self.assertFalse(task.done())
                self.assertNotIn(proposals._request_key(operation), proposals._cancelled_requests)
                self.assertEqual(
                    proposals.inference_status(path, project_id, operation)["status"], "dispatched"
                )
                cancelled = await proposals.cancel_admitted_inference(path, project_id, operation)
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertIn(cancelled["status"], {"dispatched", "uncertain"})
                self.assertEqual(
                    proposals.inference_status(path, project_id, operation)["status"], "uncertain"
                )
                with self.assertRaisesRegex(projects.ProjectError, "already have reached"):
                    await proposals.run_admitted_strategy_inference(
                        path, project_id, operation, self.forbidden_lifecycle
                    )
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        self.assertFalse(projects.inspect_project(path).project.strategies)
        self.assertEqual(len(sends), 1)
        self.assert_funded_attempt(operation, "unknown")

    async def test_registered_in_progress_does_not_create_second_job(self):
        await self.select()
        path, project_id = self.view.path, self.view.project.id
        operation = str(uuid4())
        lifecycle = self.registration.proposal_lifecycle(self.browser, self.budget())
        entered = asyncio.Event()

        async def blocked_route(*_args, **_kwargs):
            entered.set()
            await asyncio.Event().wait()
            raise AssertionError("Cancelled route continued")

        with patch.object(RouteResolver, "route", blocked_route):
            task = asyncio.create_task(
                proposals.run_admitted_strategy_inference(path, project_id, operation, lifecycle)
            )
            try:
                await asyncio.wait_for(entered.wait(), timeout=5)
                with self.assertRaisesRegex(projects.ProjectError, "already being processed"):
                    await proposals.run_admitted_strategy_inference(
                        path, project_id, operation, self.forbidden_lifecycle
                    )
                cancelled = await proposals.cancel_admitted_inference(path, project_id, operation)
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertEqual(cancelled["status"], "cancelled")
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        replay = await proposals.run_admitted_strategy_inference(
            path, project_id, operation, self.forbidden_lifecycle
        )
        self.assertEqual(replay["status"], "cancelled")
        with cloud_research._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)
            rows = db.execute(
                "SELECT j.status FROM jobs j JOIN admitted_auxiliary_jobs_v1 a "
                "ON j.session_id=a.job_id"
            ).fetchall()
            self.assertEqual([tuple(row) for row in rows], [("terminal",)])

    async def test_registered_preview_replay_and_purpose(self):
        await self.select()
        path, project_id = self.view.path, self.view.project.id
        operation = str(uuid4())
        lifecycle = self.registration.proposal_lifecycle(self.browser, self.budget())
        sends = []

        async def handler(request):
            sends.append(request)
            response = self.receipt().json()
            response["output"][0]["content"][0]["text"] = json.dumps(
                {"markdown": "## Independent boundary test"}
            )
            return httpx.Response(200, json=response)

        async def adapter(prepared, **kwargs):
            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handler))

        async def run(lifecycle, *, suggestion_only=True, seed=""):
            return await proposals.run_admitted_preview(
                path,
                project_id,
                operation,
                seed,
                suggestion_only=suggestion_only,
                lifecycle=lifecycle,
            )

        with (
            patch.object(
                strategy_inference_ingress, "dispatch_proposal_openai", side_effect=adapter
            ),
            patch.object(proposals, "auth_context", side_effect=AssertionError("Legacy auth")),
        ):
            accepted = await run(lifecycle)
            self.assertEqual(accepted["markdown"], "## Independent boundary test")
            self.assertEqual(accepted["provenance"]["provider"], "openai")
            replay = await run(self.forbidden_lifecycle)
            self.assertEqual(replay, accepted)
            with self.assertRaisesRegex(projects.ProjectError, "identity or source changed"):
                await run(self.forbidden_lifecycle, suggestion_only=False)
            with self.assertRaisesRegex(projects.ProjectError, "identity or source changed"):
                await run(self.forbidden_lifecycle, seed="Changed")
            with self.assertRaisesRegex(projects.ProjectError, "proposal preview"):
                await proposals.run_admitted_strategy_inference(
                    path, project_id, operation, self.forbidden_lifecycle
                )
        self.assertEqual(len(sends), 1)
        self.assertFalse(projects.inspect_project(path).project.strategies)
        self.assert_funded_attempt(operation, "settled")


class RegisteredVertexPreviewHTTPTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_preview_http(self):
        fixture = gemini_fixture.make_gemini_fixture()
        fixture.bounded_first_call = True
        fixture.selected_model = "gemini-3.7-flash"
        fixture.selected_effort = "low"
        environment = dict(os.environ)
        try:
            await fixture.asyncSetUp()
            await fixture.select_gemini()
            path, project_id = fixture.view.path, fixture.view.project.id
            workspace = cloud_workspaces.current()
            assert workspace is not None
            with cloud_research._transaction() as db:
                db.execute("DELETE FROM jobs WHERE session_id=?", (fixture.run_id,))
            application = FastAPI()
            application.exception_handlers.update(api.app.exception_handlers)
            application.router.routes.extend(api.app.router.routes)
            application.state.provider_registration = fixture.registration
            application.state.provider_registration_enabled = True
            application.middleware("http")(cloud_auth.middleware)
            budget = ExecutionBudget(
                1, 20000000, Decimal(100), "all_provider", Limits(30, 4000000, 2000000, 128000)
            )
            sends = []
            policy_calls = []
            draft = {
                "title": "Synthetic construction",
                "summary": "Check a specific construction.",
                "approach": "Compare the boundary conditions.",
                "first_tests": "Check the toy case.",
                "assumptions": "Assume the fixture.",
                "failure_modes": "Reject unsupported transfer.",
            }
            suggestion = {"markdown": "## Independent boundary test"}

            async def policy(browser, candidate_id, candidate_path, operation, operation_id):
                self.assertEqual(browser, fixture.browser)
                self.assertEqual(
                    (candidate_id, candidate_path, operation), (project_id, path, "proposal")
                )
                policy_calls.append(operation_id)
                return budget

            async def adapter(binding, **kwargs):
                value = suggestion if kwargs["schema_name"] == "strategy_suggestion" else draft

                async def handler(request):
                    digest = hashlib.sha256(request.content).hexdigest()
                    self.assertEqual(fixture.entitlements, [])
                    self.assertGreater(fixture.iam_checks, fixture.native_iam_checks)
                    fixture.native_iam_checks = fixture.iam_checks
                    self.assertEqual(binding.model, fixture.selected_model)
                    self.assertEqual(binding.effort, fixture.selected_effort)
                    self.assertEqual(request.url.host, "aiplatform.googleapis.com")
                    with cloud_research._transaction() as db:
                        row = db.execute(
                            "SELECT state,wire_sha,funding FROM provider_attempts_v1 "
                            "WHERE attempt_id=?",
                            (binding.attempt_id,),
                        ).fetchone()
                        self.assertEqual(tuple(row), ("intent", digest, "google_project"))
                    sends.append(binding.operation_id)
                    return httpx2.Response(
                        200,
                        json={
                            "responseId": binding.attempt_id,
                            "modelVersion": binding.model,
                            "candidates": [
                                {
                                    "content": {
                                        "role": "model",
                                        "parts": [{"text": json.dumps(value)}],
                                    },
                                    "finishReason": "STOP",
                                }
                            ],
                            "usageMetadata": {
                                "promptTokenCount": 100,
                                "candidatesTokenCount": 50,
                                "thoughtsTokenCount": 0,
                                "totalTokenCount": 150,
                            },
                        },
                    )

                return await dispatch_vertex_raw(
                    binding, **kwargs, transport=httpx2.MockTransport(handler)
                )

            def payload(operation):
                return {
                    "path": path,
                    "expected_project_id": project_id,
                    "expected_binding": fixture.connection,
                    "expected_mode": "gemini",
                    "request_id": operation,
                }

            before = (Path(path) / "project.json").read_bytes()
            proposal_id, suggestion_id = str(uuid4()), str(uuid4())
            proposal_url = "/api/projects/proposals"
            suggestion_url = "/api/projects/strategy-suggestions"
            with (
                patch.object(api, "_PROVIDER_RELEASE_READY", True),
                patch.object(cloud_auth, "current_principal", fixture.real_principal),
                patch.object(cloud_workspaces, "workspace_for_subject", return_value=workspace),
                patch.object(
                    strategy_inference_ingress, "dispatch_vertex_raw", side_effect=adapter
                ),
                patch.object(
                    strategy_inference_ingress,
                    "dispatch_proposal_openai",
                    side_effect=AssertionError("Fallback"),
                ),
                patch.object(proposals, "auth_context", side_effect=AssertionError("Legacy auth")),
            ):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=application),
                    base_url="http://localhost:9999",
                    cookies={"sigma_session": fixture.raw},
                    headers={"Origin": "http://localhost:9999"},
                ) as client:
                    denied = await client.post(proposal_url, json=payload(proposal_id))
                    self.assertEqual(denied.status_code, 503, denied.text)
                    application.state.registered_execution_budget_policy = policy
                    first = await client.post(proposal_url, json=payload(proposal_id))
                    self.assertEqual(first.status_code, 200, first.text)
                    self.assertEqual(first.json()["draft"], draft)
                    second = await client.post(suggestion_url, json=payload(suggestion_id))
                    self.assertEqual(second.status_code, 200, second.text)
                    self.assertEqual(second.json()["markdown"], suggestion["markdown"])
                    for response in (first, second):
                        self.assertEqual(response.json()["provenance"]["provider"], "vertex")
                    collision = await client.post(suggestion_url, json=payload(proposal_id))
                    self.assertEqual(collision.status_code, 400, collision.text)
                    fixture.configure_source()
                    application.state.provider_registration = fixture.registration
                    del application.state.registered_execution_budget_policy
                    replay = await client.post(proposal_url, json=payload(proposal_id))
                    self.assertEqual(replay.status_code, 200, replay.text)
                    self.assertEqual(replay.json()["draft"], draft)
                    replay = await client.post(suggestion_url, json=payload(suggestion_id))
                    self.assertEqual(replay.json(), second.json())
                    self.assertEqual(sends, [proposal_id, suggestion_id])
                    self.assertEqual(policy_calls, sends)
            self.assertEqual((Path(path) / "project.json").read_bytes(), before)
            with cloud_research._transaction() as db:
                rows = db.execute(
                    "SELECT a.operation_id,j.status,p.state,p.funding,"
                    "r.input_tokens,r.output_tokens,r.cached_input_tokens,p.charged_units "
                    "FROM admitted_auxiliary_jobs_v1 a JOIN jobs j ON j.session_id=a.job_id "
                    "JOIN provider_attempts_v1 p ON p.job_id=a.job_id "
                    "JOIN provider_receipt_evidence_v1 r ON r.attempt_id=p.attempt_id "
                    "AND r.digest=p.receipt_digest WHERE a.project_id=?",
                    (project_id,),
                ).fetchall()
                self.assertEqual({row[0] for row in rows}, {proposal_id, suggestion_id})
                self.assertEqual(len(rows), 2)
                for row in rows:
                    self.assertEqual(
                        tuple(row)[1:7], ("terminal", "settled", "google_project", 100, 50, None)
                    )
                    self.assertEqual(
                        row[7], cloud_research._money_units(Decimal("0.000525"), upward=True)
                    )
        finally:
            try:
                if hasattr(fixture, "google"):
                    await fixture.google.client.aclose()
                    fixture.google.tmp.cleanup()
            finally:
                fixture.doCleanups()
                os.environ.clear()
                os.environ.update(environment)


def load_tests(_loader, _tests, _pattern):
    # Reuse the signed-in setup, not the inherited provider registration suite.
    suite = unittest.TestSuite(
        RegisteredProposalLifecycleTests(name)
        for name in (
            "test_registered_candidate_recovery_and_replay",
            "test_registered_post_wire_cancellation_retains_liability",
            "test_registered_in_progress_does_not_create_second_job",
            "test_registered_preview_replay_and_purpose",
        )
    )
    suite.addTest(RegisteredVertexPreviewHTTPTests("test_native_preview_http"))
    return suite


if __name__ == "__main__":
    unittest.main()
