"""Actual registered proposal lifecycle, with offline HTTP and explicit crash/race seams."""

import asyncio
import json
import unittest
from contextlib import AbstractAsyncContextManager
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
import test_provider_sponsored_route_1340 as registered

from sigma import cloud_research, project_collaboration, projects, proposals
from sigma.inference_adapter import Limits, dispatch_openai
from sigma.provider_registration import ExecutionBudget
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
            patch.object(proposals, "dispatch_openai", side_effect=adapter),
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
            patch.object(proposals, "dispatch_openai", side_effect=adapter),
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
            patch.object(proposals, "dispatch_openai", side_effect=adapter),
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


def load_tests(_loader, _tests, _pattern):
    # Reuse the signed-in setup, not the inherited provider registration suite.
    return unittest.TestSuite(
        RegisteredProposalLifecycleTests(name)
        for name in (
            "test_registered_candidate_recovery_and_replay",
            "test_registered_post_wire_cancellation_retains_liability",
            "test_registered_in_progress_does_not_create_second_job",
            "test_registered_preview_replay_and_purpose",
        )
    )


if __name__ == "__main__":
    unittest.main()
