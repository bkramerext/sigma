"""Registered Gemini HTTP ingress funding parity and policy-await races."""

import asyncio
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
import test_registered_gemini_paper_http_1341 as gemini
from fastapi import FastAPI

from sigma import (
    api,
    cloud_auth,
    cloud_research,
    cloud_workspaces,
    paper_inference,
    papers,
    project_collaboration,
)


class GeminiWithoutSponsorship(gemini.GeminiPaperHTTPAcceptance):
    """Repeat the full paper/score/ELI5 suite with no sponsored allowance."""

    async def select_fixture(self, fixture):
        os.environ["SIGMA_CLOUD_SPONSORED_ENABLED"] = "0"
        await super().select_fixture(fixture)


class RegisteredPaperPolicyRace(unittest.IsolatedAsyncioTestCase):
    async def test_expired_entitlement_during_budget_await(self):
        await self.exercise_change("expired")

    async def test_changed_selection_during_budget_await(self):
        await self.exercise_change("selection")

    async def exercise_change(self, change):
        environment = dict(os.environ)
        fixture = gemini.make_gemini_fixture()
        helper = gemini.GeminiPaperHTTPAcceptance()
        try:
            await fixture.asyncSetUp()
            await fixture.select_gemini()
            workspace = cloud_workspaces.current()
            assert workspace is not None
            path, project_id = fixture.view.path, fixture.view.project.id
            _, digest = papers._snapshot(path)
            run_id = uuid4().hex
            app = FastAPI()
            app.exception_handlers.update(api.app.exception_handlers)
            app.router.routes.extend(api.app.router.routes)
            app.include_router(fixture.registration.router())
            app.state.provider_registration = fixture.registration
            app.state.provider_registration_enabled = True
            app.middleware("http")(cloud_auth.middleware)
            entered = asyncio.Event()
            release = asyncio.Event()
            observed = []

            async def policy(browser, candidate_id, candidate_path, operation, operation_id):
                self.assertEqual(browser, fixture.browser)
                self.assertEqual((candidate_id, candidate_path), (project_id, path))
                self.assertEqual((operation, operation_id), ("paper", run_id))
                observed.append(operation_id)
                entered.set()
                await release.wait()
                return helper.execution_budget()

            app.state.registered_execution_budget_policy = policy

            def ledger():
                with cloud_research._transaction() as db:
                    tables = (
                        "jobs",
                        "calls",
                        "admitted_auxiliary_jobs_v1",
                        "admitted_auxiliary_budget_v1",
                        "provider_job_caps_v1",
                        "provider_attempts_v1",
                        "provider_binding_evidence_v1",
                        "provider_receipt_evidence_v1",
                    )
                    return {
                        table: [
                            tuple(row)
                            for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")
                        ]
                        for table in tables
                        if db.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                            (table,),
                        ).fetchone()
                    }

            def reservation():
                token = cloud_auth._CURRENT_PRINCIPAL.set(fixture.principal)
                try:
                    return project_collaboration.execution_run(
                        path, "paper", run_id, missing_ok=True
                    )
                finally:
                    cloud_auth._CURRENT_PRINCIPAL.reset(token)

            before = ledger()
            self.assertIsNone(reservation())
            with (
                patch.object(api, "_PROVIDER_RELEASE_READY", True),
                patch.object(cloud_auth, "current_principal", fixture.real_principal),
                patch.object(cloud_workspaces, "workspace_for_subject", return_value=workspace),
                patch.object(papers, "require_publication_fonts"),
                patch.object(
                    api, "require_cloud_inference_binding", side_effect=AssertionError("Legacy API")
                ),
                patch.object(
                    paper_inference, "dispatch_openai", side_effect=AssertionError("Unexpected send")
                ) as openai,
                patch.object(
                    paper_inference, "dispatch_vertex", side_effect=AssertionError("Unexpected send")
                ) as vertex,
            ):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://localhost:9999",
                    cookies={"sigma_session": fixture.raw},
                    headers={"Origin": "http://localhost:9999"},
                ) as client:
                    task = asyncio.create_task(
                        client.post(
                            "/api/projects/papers",
                            json={
                                "path": path,
                                "expected_project_id": project_id,
                                "expected_binding": fixture.connection,
                                "run_id": run_id,
                                "expected_snapshot_sha256": digest,
                                "editorial_attention": "none",
                            },
                        )
                    )
                    try:
                        await asyncio.wait_for(entered.wait(), timeout=10)
                        if change == "expired":
                            # Advance only the synthetic verifier's clock.
                            # All signed scope/expiry checks remain production code.
                            source = fixture.registration._vertex_source
                            assert source is not None
                            with patch.object(
                                source, "_clock", return_value=fixture.observation_time + 301
                            ):
                                release.set()
                                result = await asyncio.wait_for(task, timeout=10)
                        else:
                            inventory = await client.get("/api/ai/providers")
                            self.assertEqual(inventory.status_code, 200, inventory.text)
                            sponsored = next(
                                row["connection_id"]
                                for row in inventory.json()["connections"]
                                if row["provider"] == "chatgpt_sponsored"
                            )
                            switched = await client.post(
                                "/api/ai/providers/select",
                                json={
                                    "operation_id": str(uuid4()),
                                    "expected_revision": inventory.json()["revision"],
                                    "connection_id": sponsored,
                                },
                            )
                            self.assertEqual(switched.status_code, 200, switched.text)
                            self.assertEqual(switched.json()["status"], "applied")
                            release.set()
                            result = await asyncio.wait_for(task, timeout=10)
                        self.assertIn(result.status_code, (400, 409, 503), result.text)
                        self.assertEqual(observed, [run_id])
                        self.assertIsNone(reservation())
                        self.assertEqual(ledger(), before)
                        openai.assert_not_called()
                        vertex.assert_not_called()
                    finally:
                        release.set()
                        if not task.done():
                            task.cancel()
                            await asyncio.gather(task, return_exceptions=True)
        finally:
            try:
                await helper.cleanup_fixture(fixture)
            finally:
                os.environ.clear()
                os.environ.update(environment)
