"""Registered published-paper rewind and funded Markdown HTTP acceptance."""

import json
import os
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import httpx2
import test_registered_gemini_paper_http_1341 as gemini_fixture
from fastapi import FastAPI, HTTPException
from papers_part1 import draft, mock_pdf_inspection

from sigma import (
    api,
    cloud_auth,
    cloud_research,
    cloud_workspaces,
    paper_preview_markdown,
    paper_rewind,
    papers,
    project_collaboration,
)
from sigma.provider_accounting import maximum_liability
from sigma.provider_admission import _read_tariff, _units
from sigma.provider_release_policy import VerifiedVertexGrantSource


class RegisteredPaperRewindPreview(unittest.IsolatedAsyncioTestCase):
    async def test_rewind_and_unfunded_markdown_use_registered_boundary(self):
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
            sends = []
            policy_calls = []
            preview_enabled = False
            preview_text = ""
            expire_during_policy = False
            ambiguous_preview = False
            claims: list[tuple[str, int]] = []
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
                if stage == "sigma_paper_preview_markdown":
                    if ambiguous_preview:
                        with cloud_research._transaction() as db:
                            claim = db.execute(
                                "SELECT p.attempt_id,p.held_units,p.tariff,p.input_bound,"
                                "p.output_bound FROM provider_attempts_v1 p "
                                "JOIN admitted_auxiliary_jobs_v1 a ON a.job_id=p.job_id "
                                "WHERE a.project_id=? AND a.kind='preview' AND p.state='intent'",
                                (project_id,),
                            ).fetchone()
                            assert claim is not None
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
                        raise httpx2.ReadError("Synthetic ambiguous preview transport failure")
                    return json.dumps({"body": preview_text})
                raise AssertionError(stage)

            async def policy(browser, candidate_id, candidate_path, operation, operation_id):
                self.assertEqual(browser, fixture.browser)
                self.assertEqual((candidate_id, candidate_path), (project_id, path))
                if operation == "preview" and not preview_enabled:
                    raise HTTPException(503, "No approved preview funding.")
                policy_calls.append((operation, operation_id))
                if operation == "preview" and expire_during_policy:
                    clock.return_value = fixture.observation_time + 301
                return budget

            application.state.registered_execution_budget_policy = policy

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
                patch.object(api, "auth_context", side_effect=AssertionError("Legacy API auth")),
                patch.object(
                    paper_preview_markdown,
                    "auth_context",
                    side_effect=AssertionError("Legacy preview auth"),
                ),
                patch.object(
                    paper_preview_markdown,
                    "configuration",
                    side_effect=AssertionError("Legacy preview configuration"),
                ),
                patch.object(
                    papers, "configuration", side_effect=AssertionError("Legacy configuration")
                ),
                patch.object(papers, "require_publication_fonts"),
                patch.object(papers, "_compile_pdf", return_value=b"%PDF-fixture"),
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
                    url = "/api/projects/papers"
                    published = await client.post(url, json=generation)
                    self.assertEqual(published.status_code, 200, published.text)
                    complete = events(published)[-1]
                    self.assertEqual(complete["type"], "complete", complete)
                    paper_id = complete["result"]["paper_id"]
                    original = read_as_owner(papers.get_paper, path, paper_id)
                    pdf = read_as_owner(papers.get_pdf, path, paper_id)
                    described = read_as_owner(paper_rewind.describe, path, paper_id, project_id)
                    rewind_id = uuid4().hex
                    rewind = {
                        **payload,
                        "run_id": rewind_id,
                        "source_pdf_sha256": described["source_pdf_sha256"],
                        "expected_snapshot_sha256": described["snapshot_sha256"],
                        "stage": "validation",
                        "confirm_restart": True,
                    }
                    before = (ledger(), list(sends), list(policy_calls), list(fixture.entitlements))
                    # No trusted funding: rewind only seeds immutable evidence.
                    # Markdown requires funded provider dispatch and must fail closed.
                    del application.state.registered_execution_budget_policy

                    def unchanged():
                        self.assertEqual(
                            (ledger(), sends, policy_calls, fixture.entitlements), before
                        )
                        self.assertEqual(read_as_owner(papers.get_paper, path, paper_id), original)
                        self.assertEqual(read_as_owner(papers.get_pdf, path, paper_id), pdf)

                    for changed in (
                        {"expected_binding": "different-connection"},
                        {"source_pdf_sha256": "0" * 64},
                        {"expected_snapshot_sha256": "0" * 64},
                    ):
                        denied = await client.post(
                            f"{url}/{paper_id}/rewind", json={**rewind, **changed}
                        )
                        self.assertIn(denied.status_code, (400, 403, 404, 409, 503), denied.text)
                        self.assertIsNone(
                            read_as_owner(
                                project_collaboration.execution_run,
                                path,
                                "paper",
                                rewind_id,
                                missing_ok=True,
                            )
                        )
                        unchanged()

                    clock.return_value = fixture.observation_time + 301
                    expired = await client.post(f"{url}/{paper_id}/rewind", json=rewind)
                    self.assertIn(expired.status_code, (400, 409, 503), expired.text)
                    self.assertIsNone(
                        read_as_owner(
                            project_collaboration.execution_run,
                            path,
                            "paper",
                            rewind_id,
                            missing_ok=True,
                        )
                    )
                    unchanged()
                    clock.return_value = fixture.observation_time

                    preview = await client.post(f"{url}/{paper_id}/markdown-preview", json=payload)
                    self.assertEqual(preview.status_code, 503, preview.text)
                    unchanged()

                    seeded = await client.post(f"{url}/{paper_id}/rewind", json=rewind)
                    self.assertEqual(seeded.status_code, 200, seeded.text)
                    self.assertTrue(seeded.json()["created"])
                    self.assertEqual(seeded.json()["run_id"], rewind_id)
                    self.assertEqual(seeded.json()["stage"], "validation")
                    with papers.paper_run_scope(rewind_id):
                        work = read_as_owner(papers._load_work, path)
                    assert work is not None
                    self.assertEqual(work["model"], "gemini-3.5-flash")
                    self.assertEqual(work["reasoning_effort"], "high")
                    self.assertEqual(work["rewind_origin"]["paper_id"], paper_id)
                    self.assertEqual(
                        work["rewind_origin"]["pdf_sha256"], described["source_pdf_sha256"]
                    )
                    unchanged()
                    # A valid seed is not an admitted attempt. First Play must
                    # obtain new funding, not reconcile a nonexistent old job.
                    play = {
                        **generation,
                        "run_id": rewind_id,
                        "expected_snapshot_sha256": seeded.json()["snapshot_sha256"],
                    }
                    denied_play = await client.post(url, json=play)
                    self.assertEqual(denied_play.status_code, 503, denied_play.text)
                    unchanged()
                    with papers.paper_run_scope(rewind_id):
                        self.assertEqual(read_as_owner(papers._load_work, path), work)
                    application.state.registered_execution_budget_policy = policy
                    blocked_preview = await client.post(
                        f"{url}/{paper_id}/markdown-preview", json=payload
                    )
                    self.assertEqual(blocked_preview.status_code, 503, blocked_preview.text)
                    unchanged()
                    rebuilt = await client.post(url, json=play)
                    self.assertEqual(rebuilt.status_code, 200, rebuilt.text)
                    finished = events(rebuilt)[-1]
                    self.assertEqual(finished["type"], "complete", finished)
                    second_id = finished["result"]["paper_id"]
                    self.assertNotEqual(second_id, paper_id)
                    self.assertEqual(read_as_owner(papers.get_paper, path, paper_id), original)
                    self.assertEqual(read_as_owner(papers.get_pdf, path, paper_id), pdf)
                    self.assertEqual(policy_calls, [("paper", run_id), ("paper", rewind_id)])
                    self.assertEqual(sends.count("sigma_research_paper"), 1)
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
                        self.assertEqual(len({r[2] for r in rows}), 2)
                        helper.assert_provider_rows(rows, fixture, db)

                    preview_enabled = True
                    _, preview_text = read_as_owner(
                        paper_preview_markdown._source, path, paper_id, project_id
                    )
                    before_preview = ledger()
                    calls_before = list(policy_calls)
                    sends_before = list(sends)
                    proof_before = list(fixture.entitlements)
                    wrong = await client.post(
                        f"{url}/{paper_id}/markdown-preview",
                        json={**payload, "expected_binding": "different-connection"},
                    )
                    self.assertIn(wrong.status_code, (400, 409), wrong.text)
                    clock.return_value = fixture.observation_time + 301
                    expired_preview = await client.post(
                        f"{url}/{paper_id}/markdown-preview", json=payload
                    )
                    self.assertIn(
                        expired_preview.status_code, (400, 409, 503), expired_preview.text
                    )
                    clock.return_value = fixture.observation_time
                    self.assertEqual(ledger(), before_preview)
                    self.assertEqual(policy_calls, calls_before)
                    self.assertEqual(sends, sends_before)
                    self.assertEqual(fixture.entitlements, proof_before)

                    # Revoke the entitlement during the awaited funding policy, not
                    # merely before entry. No auxiliary job or physical intent may escape.
                    expire_during_policy = True
                    raced = await client.post(f"{url}/{paper_id}/markdown-preview", json=payload)
                    self.assertIn(raced.status_code, (400, 409, 503), raced.text)
                    expire_during_policy = False
                    clock.return_value = fixture.observation_time
                    self.assertEqual(ledger(), before_preview)
                    self.assertEqual(sends, sends_before)
                    self.assertEqual(fixture.entitlements, proof_before)
                    self.assertEqual(len(policy_calls), len(calls_before) + 1)
                    calls_before = list(policy_calls)

                    # Each explicit conversion is separately funded, and
                    # successful settlement releases the uncertainty marker.
                    for _ in range(2):
                        converted = await client.post(
                            f"{url}/{paper_id}/markdown-preview", json=payload
                        )
                        self.assertEqual(converted.status_code, 200, converted.text)
                        self.assertEqual(converted.json()["markdown"], preview_text)
                        self.assertEqual(read_as_owner(papers.get_paper, path, paper_id), original)
                        self.assertEqual(read_as_owner(papers.get_pdf, path, paper_id), pdf)
                    self.assertEqual(
                        sends[len(sends_before) :], ["sigma_paper_preview_markdown"] * 2
                    )
                    preview_calls = policy_calls[len(calls_before) :]
                    self.assertEqual([kind for kind, _ in preview_calls], ["preview", "preview"])
                    self.assertEqual(len({op for _, op in preview_calls}), 2)
                    with cloud_research._transaction() as db:
                        preview_rows = db.execute(
                            "SELECT a.kind,a.operation_id,a.job_id,p.attempt_id,p.state,p.funding,"
                            "p.observed_input,p.observed_output,j.status,r.input_tokens,r.output_tokens "
                            "FROM admitted_auxiliary_jobs_v1 a "
                            "JOIN provider_attempts_v1 p ON p.job_id=a.job_id "
                            "JOIN jobs j ON j.session_id=a.job_id "
                            "JOIN provider_receipt_evidence_v1 r ON r.attempt_id=p.attempt_id "
                            "AND r.digest=p.receipt_digest WHERE a.kind='preview' AND a.project_id=?",
                            (project_id,),
                        ).fetchall()
                        self.assertEqual(len(preview_rows), 2)
                        self.assertEqual({(r[0], r[1]) for r in preview_rows}, set(preview_calls))
                        self.assertEqual(len({r[2] for r in preview_rows}), 2)
                        helper.assert_provider_rows(preview_rows, fixture, db)

                    # An ambiguous physical transport error after the durable claim
                    # preserves liability and the marker, not a fresh replay allowance.
                    ambiguous_preview = True
                    # Use the real HTTP error response rather than ASGITransport's
                    # default in-process exception propagation for this one request.
                    async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=application, raise_app_exceptions=False),
                        base_url="http://localhost:9999",
                        cookies={"sigma_session": fixture.raw},
                        headers={"Origin": "http://localhost:9999"},
                    ) as failing_client:
                        failed = await failing_client.post(
                            f"{url}/{paper_id}/markdown-preview", json=payload
                        )
                    self.assertEqual(failed.status_code, 500, failed.text)
                    self.assertEqual(sends.count("sigma_paper_preview_markdown"), 3)
                    failed_operation = policy_calls[-1][1]
                    with cloud_research._transaction() as db:
                        row = db.execute(
                            "SELECT p.attempt_id,p.state,p.held_units,p.charged_units,"
                            "p.receipt_digest,c.status,j.status,c.amount_usd,c.maximum_liability_usd "
                            "FROM provider_attempts_v1 p "
                            "JOIN calls c ON c.call_id=p.attempt_id "
                            "JOIN jobs j ON j.session_id=p.job_id "
                            "WHERE p.operation_id=?",
                            (failed_operation,),
                        ).fetchone()
                        assert row is not None
                        self.assertEqual(row["state"], "unknown")
                        self.assertGreater(row["held_units"], 0)
                        self.assertEqual(claims, [(row["attempt_id"], row["held_units"])])
                        self.assertIsNone(row["charged_units"])
                        self.assertIsNone(row["receipt_digest"])
                        self.assertEqual(tuple(row)[5:], ("unknown", "terminal", 0, 0))
                        receipts = db.execute(
                            "SELECT state,input_tokens,output_tokens,reasoning_output_tokens "
                            "FROM provider_receipt_evidence_v1 WHERE attempt_id=?",
                            (row["attempt_id"],),
                        ).fetchall()
                        self.assertEqual(
                            [tuple(receipt) for receipt in receipts],
                            [("unknown", None, None, None)],
                        )
                    marker = read_as_owner(papers._paper_dir, path) / f".{paper_id}.preview-attempt"
                    self.assertEqual(
                        json.loads(marker.read_text())["operation_id"], failed_operation
                    )
                    marker_bytes = marker.read_bytes()
                    after_failure = (
                        ledger(),
                        list(sends),
                        list(policy_calls),
                        list(fixture.entitlements),
                    )
                    ambiguous_preview = False
                    replay = await client.post(f"{url}/{paper_id}/markdown-preview", json=payload)
                    self.assertGreaterEqual(replay.status_code, 400, replay.text)
                    self.assertEqual(
                        (ledger(), sends, policy_calls, fixture.entitlements), after_failure
                    )
                    self.assertEqual(marker.read_bytes(), marker_bytes)
                    self.assertEqual(read_as_owner(papers.get_paper, path, paper_id), original)
                    self.assertEqual(read_as_owner(papers.get_pdf, path, paper_id), pdf)
        finally:
            try:
                await helper.cleanup_fixture(fixture)
            finally:
                os.environ.clear()
                os.environ.update(environment)


if __name__ == "__main__":
    unittest.main()
