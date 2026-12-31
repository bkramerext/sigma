"""Actual signed-in paper HTTP acceptance with offline registered provider transport."""

import asyncio
import hashlib
import json
import os
import unittest
from contextlib import AbstractContextManager, nullcontext
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import test_provider_sponsored_route_1340 as sponsored_fixture
from fastapi import FastAPI
from paper_scores import project_judgment
from papers_part1 import draft, mock_pdf_inspection

from sigma import (
    api,
    cloud_auth,
    cloud_research,
    cloud_workspaces,
    paper_inference,
    paper_scores,
    papers,
    project_collaboration,
    project_transfer,
)
from sigma.inference_adapter import Limits, dispatch_openai
from sigma.projects import ProjectError
from sigma.provider_registration import ExecutionBudget


class RegisteredPaperHTTPAcceptance(unittest.IsolatedAsyncioTestCase):
    async def test_generation_score_explanation_and_cached_http_replay(self):
        await self.exercise_paper(recover_score=False)

    async def test_published_score_failure_recovers_without_regenerating_pdf(self):
        await self.exercise_paper(recover_score=True)

    async def test_changed_cap_cannot_mutate_interrupted_paper(self):
        await self.exercise_paper(recover_score=False, interrupt=True)

    def make_fixture(self):
        return sponsored_fixture.SponsoredRouteTests(
            "test_registered_paper_rejects_inflated_output_cap"
        )

    async def select_fixture(self, fixture):
        await fixture.select()

    def execution_budget(self):
        return ExecutionBudget(
            12, 1000000, Decimal(4), "metered", Limits(30, 4000000, 2000000, 128000)
        )

    async def cleanup_fixture(self, fixture):
        fixture.doCleanups()

    def assert_provider_rows(self, rows, fixture, db):
        for row in rows:
            self.assertEqual(tuple(row)[4:], ("settled", "sponsored", 100, 50, "terminal", 100, 50))

    def provider_transport(self, fixture, respond) -> AbstractContextManager:
        async def handler(request):
            stage = json.loads(request.content)["text"]["format"]["name"]
            self.assertEqual(
                request.headers["Authorization"], "Bearer fixture-provider-key-123456789"
            )
            answer = respond(stage)
            return httpx.Response(
                200,
                json={
                    "status": "completed",
                    "model": "gpt-6.1-sol",
                    "output": [
                        {
                            "type": "message",
                            "content": [{"type": "output_text", "text": answer}],
                        }
                    ],
                    "usage": {
                        "input_tokens": 100,
                        "output_tokens": 50,
                        "input_tokens_details": {"cached_tokens": 0},
                        "output_tokens_details": {"reasoning_tokens": 0},
                    },
                },
            )

        async def adapter(prepared, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            return await dispatch_openai(prepared, **kwargs)

        return patch.object(paper_inference, "dispatch_openai", side_effect=adapter)

    def assert_denial_observed(self, fixture) -> None:
        raise AssertionError("No provider denial assertion supplied")

    def configure_denial(self, fixture, denial) -> None:
        raise AssertionError(f"Unsupported fixture denial: {denial}")

    async def exercise_paper(
        self, *, recover_score, interrupt=False, real_pdf=False, cancel=False, denial=None
    ):
        original_environment = dict(os.environ)
        compiler_environment = {
            name: os.environ[name]
            for name in ("SIGMA_TECTONIC", "SIGMA_STATE_DIR")
            if name in os.environ
        }
        real_score_context = paper_scores._context
        current_principal = cloud_auth.current_principal
        fixture = self.make_fixture()
        try:
            await fixture.asyncSetUp()
            if real_pdf:
                self.assertIn("SIGMA_TECTONIC", compiler_environment)
                self.assertIn("SIGMA_STATE_DIR", compiler_environment)
                os.environ.update(compiler_environment)
            await self.select_fixture(fixture)
            path, project_id = fixture.view.path, fixture.view.project.id
            workspace = cloud_workspaces.current()
            assert workspace is not None
            _, digest = papers._snapshot(path)
            run_id = uuid4().hex
            with cloud_research._transaction() as db:
                db.execute("DELETE FROM jobs WHERE session_id=?", (fixture.run_id,))
            budget = self.execution_budget()
            authored = draft(ref=f"project:{project_id}")
            explanation = (
                "## The question\nWhat does the saved evidence establish?\n\n"
                "## What the research found\nThe saved record contains an objective.\n\n"
                "## What's cool about it\nThe paper preserves its source.\n\n"
                "## What we still don't know\nNo formal proof was established.\n\n"
                "*AI-generated explanation, not an independent check of the research.*"
            )
            sends = []
            policy_calls = []
            automatic_failure = []
            interrupted = False
            entered = asyncio.Event()
            selected_budget = budget
            real_generate = papers.generate
            app = FastAPI()
            app.exception_handlers.update(api.app.exception_handlers)
            app.router.routes.extend(api.app.router.routes)
            app.state.provider_registration = fixture.registration
            app.state.provider_registration_enabled = True
            app.middleware("http")(cloud_auth.middleware)

            async def policy(browser, candidate_id, candidate_path, operation, operation_id):
                self.assertEqual(browser, fixture.browser)
                self.assertEqual((candidate_id, candidate_path), (project_id, path))
                policy_calls.append((operation, operation_id))
                return selected_budget

            app.state.registered_execution_budget_policy = policy

            def respond(stage):
                sends.append(stage)
                if stage == "sigma_research_paper":
                    return authored.model_dump_json()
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
                    if interrupt and not interrupted and event["stage"] == "validation":
                        interrupted = True
                        if cancel:
                            entered.set()
                            await asyncio.Event().wait()
                        raise ProjectError("Fixture interruption after accepted authoring")

                return await real_generate(*args, **{**kwargs, "progress": progress})

            def read_as_owner(fn, *args, **kwargs):
                # Test-side disk inspection only; the HTTP client never inherits
                # this context. Its identity comes from the issued cookie.
                token = cloud_auth._CURRENT_PRINCIPAL.set(fixture.principal)
                try:
                    return fn(*args, **kwargs)
                finally:
                    cloud_auth._CURRENT_PRINCIPAL.reset(token)

            def ledger():
                with cloud_research._transaction() as db:
                    return [
                        tuple(row)
                        for row in db.execute(
                            "SELECT a.job_id,a.operation_id,j.status,p.attempt_id,p.state,"
                            "p.receipt_digest FROM admitted_auxiliary_jobs_v1 a "
                            "JOIN jobs j ON j.session_id=a.job_id "
                            "JOIN provider_attempts_v1 p ON p.job_id=a.job_id "
                            "WHERE a.project_id=? ORDER BY p.attempt_id",
                            (project_id,),
                        )
                    ]

            def events_from(response):
                return [
                    json.loads(line.removeprefix("data: "))
                    for line in response.text.splitlines()
                    if line.startswith("data: ")
                ]

            def score_context(*args, **kwargs):
                identity = paper_inference.current_automatic_score()
                if recover_score and identity is not None and not automatic_failure:
                    published = papers.get_paper(path, identity.paper_id)
                    self.assertEqual(published["pdf_sha256"], identity.pdf_sha256)
                    automatic_failure.append(identity.pdf_sha256)
                    raise ProjectError("Fixture interruption before automatic score wire")
                if real_pdf:
                    return real_score_context(*args, **kwargs)
                return {"pdf": "fixture"}

            payload = {
                "path": path,
                "expected_project_id": project_id,
                "expected_binding": fixture.connection,
            }
            generation = {
                **payload,
                "run_id": run_id,
                "expected_snapshot_sha256": digest,
                "automatically_score_paper": True,
                "editorial_attention": "none",
            }
            with (
                patch.object(api, "_PROVIDER_RELEASE_READY", True),
                patch.object(cloud_auth, "current_principal", current_principal),
                patch.object(cloud_workspaces, "workspace_for_subject", return_value=workspace),
                patch.object(
                    api, "require_cloud_inference_binding", side_effect=AssertionError("Legacy API")
                ),
                patch.object(papers, "auth_context", side_effect=AssertionError("Legacy auth")),
                patch.object(
                    papers, "configuration", side_effect=AssertionError("Legacy configuration")
                ),
                nullcontext() if real_pdf else patch.object(papers, "require_publication_fonts"),
                patch.object(papers, "generate", side_effect=generate),
                self.provider_transport(fixture, respond),
                patch.object(
                    papers.paper_writing_sources,
                    "select",
                    new=AsyncMock(return_value=([], "unavailable")),
                ),
                nullcontext()
                if real_pdf
                else patch.object(papers, "_compile_pdf", return_value=b"%PDF-fixture"),
                patch.object(paper_scores, "_context", side_effect=score_context),
                nullcontext() if real_pdf else mock_pdf_inspection(),
            ):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://localhost:9999",
                    headers={"Origin": "http://localhost:9999"},
                ) as client:
                    url = "/api/projects/papers"
                    denied = await client.post(url, json=generation)
                    self.assertEqual(denied.status_code, 401, denied.text)
                    client.cookies.set("sigma_session", fixture.raw)
                    denied = await client.post(
                        url, json=generation, headers={"Origin": "https://wrong.example.invalid"}
                    )
                    self.assertEqual(denied.status_code, 403, denied.text)
                    self.assertEqual(policy_calls, [])
                    self.assertEqual(sends, [])
                    with cloud_research._transaction() as db:
                        self.assertEqual(db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 0)

                    del app.state.registered_execution_budget_policy
                    denied_funding = await client.post(url, json=generation)
                    self.assertEqual(denied_funding.status_code, 503, denied_funding.text)
                    self.assertIsNone(
                        read_as_owner(
                            project_collaboration.execution_run,
                            path,
                            "paper",
                            run_id,
                            missing_ok=True,
                        )
                    )
                    with cloud_research._transaction() as db:
                        self.assertEqual(db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 0)
                    self.assertEqual(sends, [])
                    app.state.registered_execution_budget_policy = policy
                    if denial is not None:
                        self.configure_denial(fixture, denial)
                        app.state.provider_registration = fixture.registration
                        response = await client.post(url, json=generation)
                        if response.status_code == 200:
                            self.assertEqual(events_from(response)[-1]["type"], "error")
                        else:
                            self.assertIn(response.status_code, (400, 409, 503), response.text)
                        self.assertEqual(sends, [])
                        with cloud_research._transaction() as db:
                            self.assertEqual(
                                db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0
                            )
                        self.assertEqual(read_as_owner(papers.list_papers, path), [])
                        self.assert_denial_observed(fixture)
                        return
                    if cancel:
                        self.assertTrue(interrupt)
                        task = asyncio.create_task(client.post(url, json=generation))
                        try:
                            await asyncio.wait_for(entered.wait(), timeout=30)
                            stopped = await client.post(
                                f"{url}/cancel", json={**payload, "run_id": run_id}
                            )
                            self.assertEqual(stopped.status_code, 200, stopped.text)
                            self.assertTrue(stopped.json()["cancelled"])
                            response = await asyncio.wait_for(task, timeout=30)
                        finally:
                            if not task.done():
                                task.cancel()
                                await asyncio.gather(task, return_exceptions=True)
                    else:
                        response = await client.post(url, json=generation)
                    self.assertEqual(response.status_code, 200, response.text)
                    events = events_from(response)
                    if interrupt:
                        self.assertEqual(events[-1]["type"], "error", events[-1])
                        self.assertIn(
                            "cancelled" if cancel else "Fixture interruption", events[-1]["error"]
                        )
                        self.assertEqual(sends, ["sigma_research_paper"])
                        before_ledger = ledger()
                        self.assertEqual(len(before_ledger), 1)
                        self.assertEqual(before_ledger[0][4], "settled")
                        before_run = read_as_owner(
                            project_collaboration.execution_run, path, "paper", run_id
                        )
                        assert before_run is not None
                        with papers.paper_run_scope(run_id):
                            before_work = read_as_owner(papers._load_work, path)
                            before_progress = read_as_owner(papers.progress_status, path)
                        assert before_work is not None
                        self.assertEqual(
                            before_work["one_shot_attempt"]["attempt_id"], before_ledger[0][3]
                        )

                        def cap_snapshot():
                            with cloud_research._transaction() as db:
                                return {
                                    table: [
                                        tuple(row)
                                        for row in db.execute(
                                            f"SELECT * FROM {table} ORDER BY rowid"
                                        )
                                    ]
                                    for table in (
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

                        before_caps = cap_snapshot()
                        assert budget.cost_limit is not None
                        for changed in (
                            replace(budget, call_limit=budget.call_limit + 1),
                            replace(budget, token_limit=budget.token_limit + 1),
                            replace(budget, cost_limit=budget.cost_limit + Decimal("0.01")),
                            replace(
                                budget,
                                cost_scope=(
                                    "metered"
                                    if budget.cost_scope == "all_provider"
                                    else "all_provider"
                                ),
                            ),
                        ):
                            selected_budget = changed
                            rejected = await client.post(url, json=generation)
                            self.assertIn(rejected.status_code, (400, 409), rejected.text)
                            self.assertEqual(
                                read_as_owner(
                                    project_collaboration.execution_run, path, "paper", run_id
                                ),
                                before_run,
                            )
                            with papers.paper_run_scope(run_id):
                                self.assertEqual(
                                    read_as_owner(papers._load_work, path), before_work
                                )
                                self.assertEqual(
                                    read_as_owner(papers.progress_status, path), before_progress
                                )
                            self.assertEqual(ledger(), before_ledger)
                            self.assertEqual(cap_snapshot(), before_caps)
                            self.assertEqual(sends, ["sigma_research_paper"])
                        selected_budget = budget
                        response = await client.post(url, json=generation)
                        self.assertEqual(response.status_code, 200, response.text)
                        events = events_from(response)
                        self.assertIn(before_ledger[0][3], {row[3] for row in ledger()})
                        self.assertEqual({row[0] for row in ledger()}, {before_ledger[0][0]})
                    self.assertEqual(events[-1]["type"], "complete", events[-1])
                    paper_id = events[-1]["result"]["paper_id"]
                    self.assertEqual(policy_calls, [("paper", run_id)] * (6 if interrupt else 1))
                    self.assertEqual(sends.count("sigma_research_paper"), 1)
                    self.assertEqual(sends.count("sigma_paper_score_v4"), 0 if recover_score else 1)
                    published = read_as_owner(papers.get_paper, path, paper_id)
                    pdf_sha = published["pdf_sha256"]
                    if real_pdf:
                        pdf = read_as_owner(papers.get_pdf, path, paper_id)
                        self.assertTrue(pdf.startswith(b"%PDF-"))
                        self.assertEqual(hashlib.sha256(pdf).hexdigest(), pdf_sha)
                        pages, warnings = papers._pdf_text_bounds_diagnostics(pdf)
                        self.assertGreater(pages, 0)
                        self.assertFalse(warnings, warnings)
                    if recover_score:
                        self.assertEqual(automatic_failure, [pdf_sha])
                        self.assertIsNone(published["score"])
                    else:
                        self.assertIsNotNone(published["score"])
                    score_url = f"{url}/{paper_id}/score"
                    eli5_url = f"{url}/{paper_id}/eli5"
                    if recover_score:
                        # No trusted policy: neither recovery nor explanation may send.
                        del app.state.registered_execution_budget_policy
                        prior = list(sends)
                        denied_score = await client.post(score_url, json=payload)
                        denied_eli5 = await client.post(eli5_url, json=payload)
                        self.assertEqual(denied_score.status_code, 503, denied_score.text)
                        self.assertEqual(denied_eli5.status_code, 503, denied_eli5.text)
                        self.assertEqual(sends, prior)
                        self.assertIsNone(read_as_owner(papers.get_paper, path, paper_id)["score"])
                        app.state.registered_execution_budget_policy = policy
                    manual = await client.post(score_url, json={**payload, "force": True})
                    self.assertEqual(manual.status_code, 200, manual.text)
                    explained = await client.post(eli5_url, json=payload)
                    self.assertEqual(explained.status_code, 200, explained.text)
                    self.assertEqual(explained.json()["markdown"], explanation)
                    self.assertEqual(
                        [kind for kind, _ in policy_calls],
                        ["paper"] * (6 if interrupt else 1) + ["score", "eli5"],
                    )
                    before = (list(sends), list(policy_calls))
                    del app.state.registered_execution_budget_policy
                    cached_score = await client.post(score_url, json=payload)
                    cached_eli5 = await client.post(eli5_url, json=payload)
                    self.assertEqual(cached_score.status_code, 200, cached_score.text)
                    self.assertEqual(cached_eli5.status_code, 200, cached_eli5.text)
                    self.assertEqual(cached_score.json(), manual.json())
                    self.assertEqual(cached_eli5.json(), explained.json())
                    self.assertEqual((sends, policy_calls), before)
                    final = read_as_owner(papers.get_paper, path, paper_id)
                    saved = read_as_owner(papers._read_one, path, paper_id)
                    self.assertEqual(final["pdf_sha256"], pdf_sha)
                    expected_attempts = {
                        "score": manual.json()["score"]["provider_attempt"]["attempt_id"],
                        "eli5": saved["eli5"]["provider_attempt"]["attempt_id"],
                    }
                    self.assertEqual(sends.count("sigma_research_paper"), 1)
                    self.assertEqual(len(read_as_owner(papers.list_papers, path)), 1)
                    provenance = [
                        saved["generation"]["one_shot_attempt"],
                        saved["score"]["provider_attempt"],
                        saved["eli5"]["provider_attempt"],
                        *saved["generation"].get("proofreading_completed_attempts", {}).values(),
                    ]
                    if published["score"] is not None:
                        provenance.append(published["score"]["provider_attempt"])
                    if real_pdf:
                        bundle = read_as_owner(project_transfer.export_project, path)
                        payload = json.loads(bundle)
                        decoded = project_transfer.decode_bundle(payload)
                        for raw in decoded.values():
                            self.assertNotIn(b"fixture-access", raw)
                            self.assertNotIn(b"fixture-provider-key-123456789", raw)
                        recipient = Path(path).with_name("paper-provenance-recipient.sigma")
                        project_transfer.import_project(payload, recipient)
                        copied = project_transfer.decode_bundle(
                            json.loads(project_transfer.export_project(recipient))
                        )
                        records = [
                            json.loads(raw)
                            for name, raw in copied.items()
                            if name.endswith(".json")
                            and name.startswith("artifacts/generated_papers/")
                            and isinstance(json.loads(raw), dict)
                            and json.loads(raw).get("paper_id") == paper_id
                            and "generation" in json.loads(raw)
                        ]
                        self.assertEqual(len(records), 1)
                        for field in ("one_shot_attempt", "proofreading_completed_attempts"):
                            self.assertEqual(
                                records[0]["generation"].get(field),
                                saved["generation"].get(field),
                            )
                        for field in ("score", "eli5"):
                            self.assertEqual(
                                records[0][field]["provider_attempt"],
                                saved[field]["provider_attempt"],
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
                self.assertEqual({(r[0], r[1]) for r in rows}, set(policy_calls))
                self.assertEqual(len({r[2] for r in rows}), 3)
                self.assertEqual(len({r[3] for r in rows}), len(rows))
                self.assertEqual(
                    {r[0]: r[3] for r in rows if r[0] in {"score", "eli5"}}, expected_attempts
                )
                self.assert_provider_rows(rows, fixture, db)
                for attempt in provenance:
                    binding_json, incoming, outgoing, cached, reasoning, invalid = db.execute(
                        "SELECT b.binding_json,r.input_tokens,r.output_tokens,"
                        "r.cached_input_tokens,r.reasoning_output_tokens,r.invalid "
                        "FROM provider_attempts_v1 p "
                        "JOIN provider_binding_evidence_v1 b ON b.attempt_id=p.attempt_id "
                        "JOIN provider_receipt_evidence_v1 r ON r.attempt_id=p.attempt_id "
                        "AND r.digest=p.receipt_digest WHERE p.attempt_id=?",
                        (attempt["attempt_id"],),
                    ).fetchone()
                    binding = json.loads(binding_json)
                    self.assertEqual(attempt["funding"], binding["funding"])
                    self.assertEqual(attempt["connection_id"], binding["connection_id"])
                    self.assertEqual(attempt["effort"], binding["effort"])
                    self.assertEqual(attempt["provider"], binding["family"])
                    self.assertEqual(attempt["model"], binding["model"])
                    expected_usage = {
                        "input_tokens": incoming,
                        "output_tokens": outgoing,
                        "cached_input_tokens": cached,
                        "reasoning_output_tokens": reasoning,
                        "invalid": bool(invalid),
                    }
                    if binding["family"] == "gateway":
                        gateway = db.execute(
                            "SELECT g.cache_write_input_tokens,g.observed_served_model,"
                            "g.observed_served_effort FROM provider_attempts_v1 p "
                            "JOIN provider_receipt_gateway_evidence_v1 g "
                            "ON g.attempt_id=p.attempt_id AND g.digest=p.receipt_digest "
                            "WHERE p.attempt_id=?",
                            (attempt["attempt_id"],),
                        ).fetchone()
                        self.assertIsNotNone(gateway)
                        expected_usage["cache_write_input_tokens"] = gateway[0]
                        self.assertEqual(attempt["observed_served_model"], gateway[1])
                        self.assertEqual(attempt["observed_served_effort"], gateway[2])
                    self.assertEqual(attempt["usage"], expected_usage)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], len(rows))
        finally:
            try:
                await self.cleanup_fixture(fixture)
            finally:
                os.environ.clear()
                os.environ.update(original_environment)


if __name__ == "__main__":
    unittest.main()
