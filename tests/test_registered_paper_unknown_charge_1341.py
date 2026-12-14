"""Incomplete Vertex usage must retain the funded paper hold and block continuation."""

import asyncio
import json
import os
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import httpx2
import test_registered_gemini_paper_http_1341 as gemini_fixture
from fastapi import FastAPI
from papers_part1 import draft, mock_pdf_inspection

from sigma import (
    api,
    cloud_auth,
    cloud_research,
    cloud_workspaces,
    papers,
    project_collaboration,
)
from sigma.projects import ProjectError
from sigma.provider_accounting import maximum_liability
from sigma.provider_admission import _read_tariff, _units


class RegisteredPaperUnknownCharge(unittest.IsolatedAsyncioTestCase):
    async def test_unknown_vertex_usage_blocks_same_budget_paper_continuation(self):
        for failure in ("partial_usage", "read_error", "stop_after_claim"):
            with self.subTest(failure=failure):
                await self.exercise_unknown(failure)

    async def exercise_unknown(self, failure):
        environment = dict(os.environ)
        fixture = gemini_fixture.make_gemini_fixture()
        helper = gemini_fixture.GeminiPaperHTTPAcceptance(
            "test_generation_score_explanation_and_cached_http_replay"
        )
        principal = cloud_auth.current_principal
        try:
            await fixture.asyncSetUp()
            os.environ["SIGMA_CLOUD_SPONSORED_ENABLED"] = "0"
            self.assertFalse(cloud_auth.sponsored_access_enabled())
            await fixture.select_gemini()
            registration = fixture.registration
            workspace = cloud_workspaces.current()
            assert workspace is not None
            path, project_id = fixture.view.path, fixture.view.project.id
            run_id = uuid4().hex
            _, digest = papers._snapshot(path)
            with cloud_research._transaction() as db:
                db.execute("DELETE FROM jobs WHERE session_id=?", (fixture.run_id,))

            application = FastAPI()
            application.exception_handlers.update(api.app.exception_handlers)
            application.router.routes.extend(api.app.router.routes)
            application.include_router(registration.router())
            application.state.provider_registration = registration
            application.state.provider_registration_enabled = True
            application.middleware("http")(cloud_auth.middleware)
            budget = helper.execution_budget()
            sends = []
            policy_calls = []
            interrupted = False
            claimed = asyncio.Event()
            claims = []
            real_generate = papers.generate
            payload = {
                "path": path,
                "expected_project_id": project_id,
                "expected_binding": fixture.connection,
            }
            generation = {
                **payload,
                "run_id": run_id,
                "expected_snapshot_sha256": digest,
                "automatically_score_paper": False,
                "editorial_attention": "none",
            }

            def ledger():
                with cloud_research._transaction() as db:
                    names = {
                        row[0]
                        for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
                    }
                    return {
                        name: [
                            tuple(row) for row in db.execute(f"SELECT * FROM {name} ORDER BY rowid")
                        ]
                        if name in names
                        else []
                        for name in (
                            "jobs",
                            "calls",
                            "admitted_auxiliary_jobs_v1",
                            "admitted_auxiliary_budget_v1",
                            "provider_job_caps_v1",
                            "provider_attempts_v1",
                            "provider_binding_evidence_v1",
                            "provider_receipt_evidence_v1",
                        )
                    }

            def respond(stage):
                sends.append(stage)
                if stage == "sigma_research_paper":
                    return draft(ref=f"project:{project_id}").model_dump_json()
                raise AssertionError(stage)

            async def generate(*args, **kwargs):
                original_progress = kwargs["progress"]

                async def progress(event):
                    nonlocal interrupted
                    await original_progress(event)
                    if not interrupted and event["stage"] == "validation":
                        interrupted = True
                        raise ProjectError("Fixture interruption after accepted authoring")

                return await real_generate(*args, **{**kwargs, "progress": progress})

            def read_as_owner(fn, *args, **kwargs):
                token = cloud_auth._CURRENT_PRINCIPAL.set(fixture.principal)
                try:
                    return fn(*args, **kwargs)
                finally:
                    cloud_auth._CURRENT_PRINCIPAL.reset(token)

            def events(response):
                return [
                    json.loads(line.removeprefix("data: "))
                    for line in response.text.splitlines()
                    if line.startswith("data: ")
                ]

            native_dispatch = gemini_fixture.dispatch_vertex

            async def incomplete_usage(binding, **kwargs):
                inner = kwargs["transport"]

                async def transport(request):
                    response = await inner.handle_async_request(request)
                    raw = await response.aread()
                    await response.aclose()
                    with cloud_research._transaction() as db:
                        claim = db.execute(
                            "SELECT attempt_id,state,held_units,tariff,input_bound,output_bound "
                            "FROM provider_attempts_v1 WHERE attempt_id=?",
                            (binding.attempt_id,),
                        ).fetchone()
                        self.assertEqual(claim["state"], "intent")
                        self.assertEqual(
                            claim["held_units"],
                            _units(
                                maximum_liability(
                                    _read_tariff(claim["tariff"]),
                                    claim["input_bound"],
                                    claim["output_bound"],
                                )
                            ),
                        )
                        claims.append((claim["attempt_id"], claim["held_units"]))
                    claimed.set()
                    if failure == "read_error":
                        raise httpx2.ReadError("Synthetic ambiguous transport failure")
                    if failure == "stop_after_claim":
                        await asyncio.Event().wait()
                    if kwargs.get("stream"):
                        event = json.loads(raw.decode().removeprefix("data: ").strip())
                    else:
                        event = json.loads(raw)
                    usage = event["usageMetadata"]
                    self.assertEqual(usage.pop("thoughtsTokenCount"), 0)
                    usage.pop("candidatesTokenCount")
                    usage.pop("totalTokenCount")
                    if kwargs.get("stream"):
                        return httpx2.Response(
                            200,
                            headers={"Content-Type": "text/event-stream"},
                            content=("data: " + json.dumps(event) + "\n\n").encode(),
                        )
                    return httpx2.Response(200, json=event)

                kwargs["transport"] = httpx2.MockTransport(transport)
                return await native_dispatch(binding, **kwargs)

            async def policy(browser, candidate_id, candidate_path, operation, operation_id):
                self.assertEqual(browser, fixture.browser)
                self.assertEqual((candidate_id, candidate_path), (project_id, path))
                policy_calls.append((operation, operation_id))
                return budget

            application.state.registered_execution_budget_policy = policy

            with (
                patch.object(api, "_PROVIDER_RELEASE_READY", True),
                patch.object(cloud_auth, "current_principal", principal),
                patch.object(cloud_workspaces, "workspace_for_subject", return_value=workspace),
                patch.object(
                    api, "require_cloud_inference_binding", side_effect=AssertionError("Legacy API")
                ),
                patch.object(papers, "auth_context", side_effect=AssertionError("Legacy auth")),
                patch.object(
                    papers, "configuration", side_effect=AssertionError("Legacy configuration")
                ),
                patch.object(papers, "require_publication_fonts"),
                patch.object(papers, "_compile_pdf", return_value=b"%PDF-fixture"),
                patch.object(papers, "generate", side_effect=generate),
                patch.object(
                    papers.paper_writing_sources,
                    "select",
                    new=AsyncMock(return_value=([], "unavailable")),
                ),
                mock_pdf_inspection(),
                helper.provider_transport(fixture, respond),
                patch.object(gemini_fixture, "dispatch_vertex", side_effect=incomplete_usage),
            ):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=application),
                    base_url="http://localhost:9999",
                    cookies={"sigma_session": fixture.raw},
                    headers={"Origin": "http://localhost:9999"},
                ) as client:
                    url = "/api/projects/papers"
                    if failure == "stop_after_claim":
                        task = asyncio.create_task(client.post(url, json=generation))
                        try:
                            await asyncio.wait_for(claimed.wait(), timeout=30)
                            stopped = await client.post(
                                f"{url}/cancel", json={**payload, "run_id": run_id}
                            )
                            self.assertEqual(stopped.status_code, 200, stopped.text)
                            self.assertTrue(stopped.json()["cancelled"])
                            paused = await asyncio.wait_for(task, timeout=30)
                        finally:
                            if not task.done():
                                task.cancel()
                                await asyncio.gather(task, return_exceptions=True)
                    else:
                        paused = await client.post(url, json=generation)
                    self.assertEqual(paused.status_code, 200, paused.text)
                    self.assertEqual(events(paused)[-1]["type"], "error")
                    self.assertEqual(interrupted, failure == "partial_usage")
                    self.assertEqual(sends, ["sigma_research_paper"])
                    self.assertEqual(len(fixture.entitlements), 1)
                    with cloud_research._transaction() as db:
                        row = db.execute(
                            "SELECT p.attempt_id,p.state,p.funding,p.held_units,p.charged_units,"
                            "p.receipt_digest,c.status,c.amount_usd,c.maximum_liability_usd "
                            "FROM provider_attempts_v1 p JOIN calls c ON c.call_id=p.attempt_id"
                        ).fetchone()
                        self.assertIsNotNone(row)
                        self.assertEqual(tuple(row)[1:3], ("unknown", "google_project"))
                        self.assertGreater(row["held_units"], 0)
                        self.assertEqual(claims, [(row["attempt_id"], row["held_units"])])
                        self.assertIsNone(row["charged_units"])
                        self.assertIsNone(row["receipt_digest"])
                        self.assertEqual(tuple(row)[6:], ("unknown", 0, 0))
                        observations = db.execute(
                            "SELECT state,input_tokens,output_tokens,reasoning_output_tokens "
                            "FROM provider_receipt_evidence_v1 WHERE attempt_id=?",
                            (row["attempt_id"],),
                        ).fetchall()
                        self.assertEqual(
                            [tuple(observation) for observation in observations],
                            [("terminal", 100, None, None)]
                            if failure == "partial_usage"
                            else [("unknown", None, None, None)],
                        )
                    before = ledger()
                    before_run = read_as_owner(
                        project_collaboration.execution_run, path, "paper", run_id
                    )
                    with papers.paper_run_scope(run_id):
                        before_progress = read_as_owner(papers.progress_status, path)
                        before_work = read_as_owner(papers._load_work, path)
                    if failure == "partial_usage":
                        self.assertIsNotNone(before_work)
                    before_papers = read_as_owner(papers.list_papers, path)
                    self.assertEqual(before_papers, [])
                    for _ in range(2):
                        denied = await client.post(url, json=generation)
                        self.assertEqual(denied.status_code, 409, denied.text)
                        self.assertEqual(ledger(), before)
                        self.assertEqual(sends, ["sigma_research_paper"])
                        self.assertEqual(len(fixture.entitlements), 1)
                        self.assertEqual(
                            read_as_owner(
                                project_collaboration.execution_run, path, "paper", run_id
                            ),
                            before_run,
                        )
                        with papers.paper_run_scope(run_id):
                            self.assertEqual(
                                read_as_owner(papers.progress_status, path), before_progress
                            )
                            self.assertEqual(read_as_owner(papers._load_work, path), before_work)
                        self.assertEqual(read_as_owner(papers.list_papers, path), before_papers)
                    self.assertEqual(policy_calls, [("paper", run_id)] * 3)

                    if failure == "partial_usage":
                        # Rewinding the manuscript is not a financial reset.
                        # Even a new authoring checkpoint for the same logical
                        # run must not release the prior unknown physical hold.
                        assert before_work is not None
                        restart = {
                            "path": path,
                            "expected_project_id": project_id,
                            "run_id": run_id,
                            "request_id": uuid4().hex,
                            "expected_snapshot_sha256": before_work["snapshot_sha256"],
                            "stage": "started",
                            "confirm_restart": True,
                        }
                        reset = await client.post(f"{url}/unfinished-checkpoints", json=restart)
                        self.assertEqual(reset.status_code, 200, reset.text)
                        self.assertEqual(reset.json()["stage"], "started")
                        self.assertEqual(ledger(), before)
                        self.assertEqual(policy_calls, [("paper", run_id)] * 3)
                        with papers.paper_run_scope(run_id):
                            restarted_work = read_as_owner(papers._load_work, path)
                        assert restarted_work is not None
                        self.assertEqual(
                            restarted_work["unfinished_restart_request_id"],
                            restart["request_id"],
                        )
                        self.assertEqual(
                            restarted_work["provider_calls_total"],
                            before_work["provider_calls_total"],
                        )
                        retry = await client.post(f"{url}/unfinished-checkpoints", json=restart)
                        self.assertEqual(retry.status_code, 200, retry.text)
                        self.assertFalse(retry.json()["created"])
                        self.assertEqual(ledger(), before)
                        play = {
                            **generation,
                            "expected_snapshot_sha256": reset.json()["snapshot_sha256"],
                        }
                        denied = await client.post(url, json=play)
                        self.assertEqual(denied.status_code, 409, denied.text)
                        self.assertEqual(ledger(), before)
                        self.assertEqual(sends, ["sigma_research_paper"])
                        self.assertEqual(len(fixture.entitlements), 1)
                        self.assertEqual(policy_calls, [("paper", run_id)] * 4)
                        with papers.paper_run_scope(run_id):
                            self.assertEqual(read_as_owner(papers._load_work, path), restarted_work)
                        self.assertEqual(read_as_owner(papers.list_papers, path), before_papers)
        finally:
            try:
                await helper.cleanup_fixture(fixture)
            finally:
                os.environ.clear()
                os.environ.update(environment)


if __name__ == "__main__":
    unittest.main()
