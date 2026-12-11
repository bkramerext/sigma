"""Registered paper HTTP policy-await race acceptance, entirely offline."""

import json
import os
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import test_registered_gemini_paper_http_1341 as gemini_fixture
from fastapi import FastAPI
from paper_scores import project_judgment
from papers_part1 import draft, mock_pdf_inspection

from sigma import (
    api,
    cloud_auth,
    cloud_research,
    cloud_workspaces,
    paper_scores,
    papers,
    project_collaboration,
)
from sigma.projects import ProjectError
from sigma.provider_release_policy import VerifiedVertexGrantSource


class RegisteredPaperPolicyRace(unittest.IsolatedAsyncioTestCase):
    async def test_policy_await_selection_and_expiry_do_not_admit_stale_paper(self):
        for race in ("selection", "expiry"):
            with self.subTest(race=race):
                await self.exercise_race(race)

    async def exercise_race(self, race):
        environment = dict(os.environ)
        fixture = gemini_fixture.make_gemini_fixture()
        helper = gemini_fixture.GeminiPaperHTTPAcceptance(
            "test_generation_score_explanation_and_cached_http_replay"
        )
        principal = cloud_auth.current_principal
        try:
            await fixture.asyncSetUp()
            if race == "expiry":
                os.environ["SIGMA_CLOUD_SPONSORED_ENABLED"] = "0"
                self.assertFalse(cloud_auth.sponsored_access_enabled())
            await fixture.select_gemini()
            registration = fixture.registration
            workspace = cloud_workspaces.current()
            assert workspace is not None
            source = registration._vertex_source
            assert isinstance(source, VerifiedVertexGrantSource)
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
            explanation = (
                "## The question\\nWhat does the saved evidence establish?\\n\\n"
                "## What the research found\\nThe saved record contains an objective.\\n\\n"
                "## What's cool about it\\nThe paper preserves its source.\\n\\n"
                "## What we still don't know\\nNo formal proof was established.\\n\\n"
                "*AI-generated explanation, not an independent check of the research.*"
            )
            sends = []
            policy_calls = []
            armed = "paper"
            selected_budget = budget
            interrupted = False
            real_generate = papers.generate
            prefix = "/api/ai/providers"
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
                if stage == "sigma_tex_proofread_patches":
                    return '{"corrections":[]}'
                if stage == "sigma_paper_score_v4":
                    return project_judgment().model_dump_json()
                if stage == "sigma_paper_eli5_v2":
                    return json.dumps({"markdown": explanation})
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
                patch.object(paper_scores, "_context", return_value={"pdf": "fixture"}),
                patch.object(
                    papers.paper_writing_sources,
                    "select",
                    new=AsyncMock(return_value=([], "unavailable")),
                ),
                mock_pdf_inspection(),
                helper.provider_transport(fixture, respond),
                patch.object(source, "_clock", wraps=source._clock) as clock,
            ):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=application),
                    base_url="http://localhost:9999",
                    cookies={"sigma_session": fixture.raw},
                    headers={"Origin": "http://localhost:9999"},
                ) as client:

                    async def select(connection):
                        inventory = await client.get(prefix)
                        self.assertEqual(inventory.status_code, 200, inventory.text)
                        chosen = await client.post(
                            prefix + "/select",
                            json={
                                "operation_id": str(uuid4()),
                                "expected_revision": inventory.json()["revision"],
                                "connection_id": connection,
                            },
                        )
                        self.assertEqual(chosen.status_code, 200, chosen.text)
                        self.assertEqual(chosen.json()["status"], "applied")

                    async def policy(
                        browser, candidate_id, candidate_path, operation, operation_id
                    ):
                        self.assertEqual(browser, fixture.browser)
                        self.assertEqual((candidate_id, candidate_path), (project_id, path))
                        policy_calls.append((operation, operation_id))
                        if armed == operation:
                            if race == "expiry":
                                clock.return_value = fixture.observation_time + 301
                            else:
                                inventory = (await client.get(prefix)).json()
                                alternate = next(
                                    row["connection_id"]
                                    for row in inventory["connections"]
                                    if row["provider"] == "chatgpt_sponsored"
                                    and row["availability"] == "available"
                                )
                                await select(alternate)
                                # Select a genuinely reviewed alternate, not an
                                # unavailable connection with no saved preference.
                                catalog = await client.get(f"{prefix}/{alternate}/models")
                                self.assertEqual(catalog.status_code, 200, catalog.text)
                                preference = await client.put(
                                    f"{prefix}/{alternate}/preferences",
                                    json={
                                        "operation_id": str(uuid4()),
                                        "expected_revision": catalog.json()["revision"],
                                        "model_id": "gpt-6.1-sol",
                                        "thinking_id": "high",
                                    },
                                )
                                self.assertEqual(preference.status_code, 200, preference.text)
                                self.assertEqual(preference.json()["status"], "applied")
                        return selected_budget

                    application.state.registered_execution_budget_policy = policy
                    url = "/api/projects/papers"
                    before = ledger()
                    denied = await client.post(url, json=generation)
                    self.assertIn(denied.status_code, (400, 409, 503), denied.text)
                    self.assertEqual(policy_calls, [("paper", run_id)])
                    self.assertEqual(sends, [])
                    self.assertEqual(fixture.entitlements, [])
                    self.assertEqual(ledger(), before)
                    self.assertIsNone(
                        read_as_owner(
                            project_collaboration.execution_run,
                            path,
                            "paper",
                            run_id,
                            missing_ok=True,
                        )
                    )

                    armed = None
                    clock.return_value = fixture.observation_time
                    await select(fixture.connection)
                    paused = await client.post(url, json=generation)
                    self.assertEqual(paused.status_code, 200, paused.text)
                    self.assertEqual(events(paused)[-1]["type"], "error")
                    self.assertTrue(interrupted)
                    self.assertEqual(sends, ["sigma_research_paper"])
                    before = ledger()
                    before_sends = list(sends)
                    before_entitlements = list(fixture.entitlements)
                    before_run = read_as_owner(
                        project_collaboration.execution_run, path, "paper", run_id
                    )
                    with papers.paper_run_scope(run_id):
                        before_progress = read_as_owner(papers.progress_status, path)
                        before_work = read_as_owner(papers._load_work, path)

                    def assert_resume_unchanged():
                        self.assertEqual(ledger(), before)
                        self.assertEqual(sends, before_sends)
                        self.assertEqual(fixture.entitlements, before_entitlements)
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

                    armed = "paper"
                    denied_resume = await client.post(url, json=generation)
                    self.assertIn(denied_resume.status_code, (400, 409, 503), denied_resume.text)
                    assert_resume_unchanged()
                    armed = None
                    clock.return_value = fixture.observation_time
                    await select(fixture.connection)
                    selected_budget = replace(budget, call_limit=budget.call_limit + 1)
                    changed_cap = await client.post(url, json=generation)
                    self.assertIn(changed_cap.status_code, (400, 409), changed_cap.text)
                    assert_resume_unchanged()
                    selected_budget = budget
                    published = await client.post(url, json=generation)
                    self.assertEqual(published.status_code, 200, published.text)
                    self.assertEqual(sends.count("sigma_research_paper"), 1)
                    complete = events(published)[-1]
                    self.assertEqual(complete["type"], "complete", complete)
                    paper_id = complete["result"]["paper_id"]
                    saved = read_as_owner(papers.get_paper, path, paper_id)
                    self.assertIsNone(saved["score"])
                    before = ledger()
                    before_sends = list(sends)
                    before_entitlements = list(fixture.entitlements)

                    for kind in ("score", "eli5"):
                        armed = kind
                        failed = await client.post(f"{url}/{paper_id}/{kind}", json=payload)
                        self.assertIn(failed.status_code, (400, 409, 503), failed.text)
                        self.assertEqual(policy_calls[-1][0], kind)
                        self.assertEqual(sends, before_sends)
                        self.assertEqual(fixture.entitlements, before_entitlements)
                        self.assertEqual(ledger(), before)
                        current = read_as_owner(papers.get_paper, path, paper_id)
                        self.assertEqual(current["pdf_sha256"], saved["pdf_sha256"])
                        self.assertIsNone(current["score"])
                        armed = None
                        clock.return_value = fixture.observation_time
                        await select(fixture.connection)

                    score = await client.post(f"{url}/{paper_id}/score", json=payload)
                    eli5 = await client.post(f"{url}/{paper_id}/eli5", json=payload)
                    self.assertEqual(score.status_code, 200, score.text)
                    self.assertEqual(eli5.status_code, 200, eli5.text)
                    self.assertEqual(eli5.json()["markdown"], explanation)
                    self.assertEqual(
                        sends, before_sends + ["sigma_paper_score_v4", "sigma_paper_eli5_v2"]
                    )
                    with cloud_research._transaction() as db:
                        rows = db.execute(
                            "SELECT a.kind,a.operation_id,a.job_id,p.attempt_id,p.state,p.funding,"
                            "p.observed_input,p.observed_output,j.status,r.input_tokens,r.output_tokens "
                            "FROM admitted_auxiliary_jobs_v1 a "
                            "JOIN provider_attempts_v1 p ON p.job_id=a.job_id "
                            "JOIN jobs j ON j.session_id=a.job_id "
                            "JOIN provider_receipt_evidence_v1 r ON r.attempt_id=p.attempt_id "
                            "AND r.digest=p.receipt_digest WHERE a.project_id=?",
                            (project_id,),
                        ).fetchall()
                        self.assertEqual(len(rows), len(sends))
                        self.assertEqual(len({row[2] for row in rows}), 3)
                        helper.assert_provider_rows(rows, fixture, db)
                    before_replay = (ledger(), list(sends), list(policy_calls))
                    del application.state.registered_execution_budget_policy
                    cached_score = await client.post(f"{url}/{paper_id}/score", json=payload)
                    cached_eli5 = await client.post(f"{url}/{paper_id}/eli5", json=payload)
                    self.assertEqual(cached_score.json(), score.json())
                    self.assertEqual(cached_eli5.json(), eli5.json())
                    self.assertEqual((ledger(), sends, policy_calls), before_replay)
        finally:
            try:
                await helper.cleanup_fixture(fixture)
            finally:
                os.environ.clear()
                os.environ.update(environment)


if __name__ == "__main__":
    unittest.main()
