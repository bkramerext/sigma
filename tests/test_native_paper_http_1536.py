"""Signed-in native/registered/native paper continuation with SQLite receipts."""

import asyncio
import hashlib
import json
import os
import unittest
from contextlib import ExitStack, asynccontextmanager
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import httpx2
from fastapi import Depends, FastAPI
from papers_part1 import draft
from test_registered_gemini_paper_http_1341 import make_gemini_fixture

from sigma import (
    api,
    cloud_auth,
    cloud_research,
    cloud_workspaces,
    openai_connection,
    paper_inference,
    papers,
    project_transfer,
    prose_policy,
)
from sigma import paper_manuscript_revision as manuscript
from sigma.inference_adapter import Limits
from sigma.inference_vertex import dispatch_vertex
from sigma.provider_admission import _units
from sigma.provider_inventory import make_snapshot_fence, opaque_connection_id
from sigma.provider_native_claims import reserve_native_auxiliary_attempt
from sigma.provider_pmt import PMTSlot
from sigma.provider_registration import ExecutionBudget
from sigma.provider_router import VerifiedSession, read_selection


class NativePaperHTTP(unittest.IsolatedAsyncioTestCase):
    async def test_native_registered_native_same_run(self):
        environment = dict(os.environ)
        compiler = {key: environment[key] for key in ("SIGMA_TECTONIC", "SIGMA_STATE_DIR")}
        fixture = make_gemini_fixture()
        try:
            await fixture.asyncSetUp()
            os.environ.update(compiler)
            workspace = cloud_workspaces.current()
            assert workspace is not None
            path, project_id = fixture.view.path, fixture.view.project.id
            registration = fixture.registration
            vertex = fixture.connection
            os.environ["SIGMA_CLOUD_INFERENCE_PROVIDER"] = "chatgpt"
            native_identity = f"cloud_sponsor:{workspace.subject_hash}:fixture-native"
            sponsor = opaque_connection_id(fixture.owner, "chatgpt_sponsored", native_identity)
            verifier = registration._vertex_scope_verifier
            assert verifier is not None
            vertex_available = True
            native_context = {
                "mode": "chatgpt",
                "identity": native_identity,
                "token": "fixture-native-token",
                "status": "connected",
            }
            native_available = True
            api_key_cache = hashlib.sha256(
                ("api_key" + os.environ["SIGMA_CLOUD_OPENAI_API_KEY"]).encode()
            ).hexdigest()
            native_cache = hashlib.sha256(b"chatgptfixture-native-token").hexdigest()
            run_id = uuid4().hex
            with cloud_research._transaction() as db:
                db.execute("DELETE FROM jobs WHERE session_id=?", (fixture.run_id,))
            _, snapshot = papers._snapshot(path)
            budget = ExecutionBudget(
                12, 20_000_000, Decimal(100), "all_provider", Limits(30, 4000000, 2000000, 128000)
            )
            original_budget = budget
            author = draft(ref=f"project:{project_id}")
            heading = "Where the evidence speaks"
            body = "The complete snapshot was retained."
            author.sections[0].heading = heading
            author.sections[0].paragraphs = [body, body]
            calls = []
            policy_calls = []
            phase = 0
            entered = asyncio.Event()
            original_generate = papers.generate
            explanation = (
                "## The question\nWhat does the saved evidence establish?\n\n"
                "## What the research found\nThe saved record contains an objective.\n\n"
                "## What's cool about it\nThe paper preserves its source.\n\n"
                "## What we still don't know\nNo formal proof was established.\n\n"
                "*AI-generated explanation, not an independent check of the research.*"
            )

            def owner_read(fn, *args):
                token = cloud_auth._CURRENT_PRINCIPAL.set(fixture.principal)
                try:
                    return fn(*args)
                finally:
                    cloud_auth._CURRENT_PRINCIPAL.reset(token)

            def saved_work():
                with papers.paper_run_scope(run_id):
                    return owner_read(papers._load_work, path)

            def ledger():
                with cloud_research._transaction() as db:
                    registered_rows = {
                        row["attempt_id"]: dict(row)
                        for row in db.execute(
                            "SELECT p.*,b.binding_json,r.input_tokens,r.output_tokens,"
                            "r.cached_input_tokens,r.reasoning_output_tokens,r.invalid,"
                            "c.amount_usd,c.maximum_liability_usd,c.status AS call_status "
                            "FROM provider_attempts_v1 p "
                            "JOIN admitted_auxiliary_jobs_v1 a ON a.job_id=p.job_id "
                            "AND a.workspace_id=p.workspace_id "
                            "JOIN provider_binding_evidence_v1 b ON b.attempt_id=p.attempt_id "
                            "JOIN provider_receipt_evidence_v1 r ON r.attempt_id=p.attempt_id "
                            "AND r.digest=p.receipt_digest "
                            "JOIN calls c ON c.call_id=p.attempt_id AND c.session_id=p.job_id "
                            "WHERE a.project_id=? ORDER BY p.rowid",
                            (project_id,),
                        )
                    }
                    native_rows = {
                        row["call_id"]: dict(row)
                        for row in db.execute(
                            "SELECT n.*,c.amount_usd,c.status AS call_status "
                            "FROM native_auxiliary_claims_v1 n JOIN calls c "
                            "ON c.call_id=n.call_id AND c.session_id=n.job_id "
                            "WHERE n.project_id=?",
                            (project_id,),
                        )
                    }
                    self.assertFalse(set(registered_rows) & set(native_rows))
                    return registered_rows | native_rows

            def assert_cap(job):
                assert budget.cost_limit is not None
                with cloud_research._transaction() as db:
                    expected = (
                        budget.cost_scope,
                        _units(budget.cost_limit),
                        budget.call_limit,
                        budget.token_limit,
                    )
                    for table in ("admitted_auxiliary_budget_v1", "provider_job_caps_v1"):
                        row = db.execute(
                            f"SELECT cost_scope,cost_limit_units,call_limit,token_limit "
                            f"FROM {table} WHERE job_id=?",
                            (job,),
                        ).fetchone()
                        self.assertEqual(tuple(row), expected)

            def assert_history(before, after):
                self.assertEqual({key: after[key] for key in before}, before)

            def observe(binding, request, stage):
                self.assertEqual(binding.project, project_id)
                self.assertEqual(binding.owner, fixture.owner)
                self.assertEqual(binding.family, "vertex" if phase == 1 else "openai")
                self.assertEqual(binding.connection_id, vertex if phase == 1 else sponsor)
                wire = hashlib.sha256(request.content).hexdigest()
                with cloud_research._transaction() as db:
                    row = db.execute(
                        "SELECT state,wire_sha,funding,operation_id FROM provider_attempts_v1 "
                        "WHERE attempt_id=?",
                        (binding.attempt_id,),
                    ).fetchone()
                    self.assertEqual(
                        tuple(row), ("intent", wire, binding.funding, binding.operation_id)
                    )
                self.assertNotIn(b"previous_response_id", request.content)
                calls.append((binding.attempt_id, stage, binding.funding, wire))

            def review_response(data):
                path_a = manuscript.reading_text(data["path_a"])
                path_b = manuscript.reading_text(data["path_b"])
                is_b = path_a.count(body) == 2
                before, after = (path_a, path_b) if is_b else (path_b, path_a)
                self.assertEqual(before.count(body), 2)
                self.assertEqual(after.count(body), 1)
                review = manuscript.ManuscriptReview(
                    fidelity=True,
                    material_losses=[],
                    quality=manuscript.Quality(
                        comprehension="same",
                        progression="same",
                        economy="better",
                        naturalness="better",
                        persuasive_force="same",
                    ),
                    categories=[
                        manuscript.Category(
                            category=category,
                            preference="better" if category == "clever_heading" else "same",
                            before=[heading] if category == "clever_heading" else [],
                            after=[],
                            introduced=[],
                            unique_a=[heading] if category == "clever_heading" else [],
                            reason="The concrete heading describes the evidence.",
                        )
                        for category in prose_policy.ANTIPATTERNS
                    ],
                    identity_control="same",
                    control_1="preserved" if is_b else "material_loss",
                    control_2="material_loss" if is_b else "preserved",
                    takeaway_a=body,
                    takeaway_b=body,
                    usefulness_a="adequate",
                    usefulness_b="adequate",
                    reason="The candidate retains the finding and removes duplication.",
                )
                return manuscript.orient_review(review, is_b).model_dump_json()

            def managed_fence(browser):
                return make_snapshot_fence(
                    browser,
                    registration.cache,
                    vertex_scope_verifier=registration._vertex_scope_verifier,
                    legacy_native_selection=True,
                )

            async def managed_selection(browser, *, slot: PMTSlot = "primary", task=None):
                return await read_selection(
                    registration.store,
                    managed_fence(browser),
                    VerifiedSession(browser.owner, browser.generation),
                    slot=slot,
                    task=task,
                )

            async def native_discovery(_subject_hash):
                return (
                    native_context
                    if native_available
                    else {**native_context, "status": "disconnected", "token": ""}
                )

            @asynccontextmanager
            async def native_credential(_browser):
                self.assertTrue(native_available)
                yield native_context

            def native_transport(request):
                self.assertNotEqual(phase, 1)
                self.assertEqual(request.headers["Authorization"], "Bearer fixture-native-token")
                wire = json.loads(request.content)
                self.assertTrue(wire["stream"])
                self.assertNotIn("max_output_tokens", wire)
                self.assertNotIn("previous_response_id", wire)
                digest = hashlib.sha256(request.content).hexdigest()
                with cloud_research._transaction() as db:
                    row = db.execute(
                        "SELECT * FROM native_auxiliary_claims_v1 "
                        "WHERE wire_sha=? AND state='intent' AND operation_id=?",
                        (digest, run_id),
                    ).fetchone()
                    self.assertIsNotNone(row)
                    self.assertEqual(row["owner"], fixture.owner)
                    self.assertEqual(row["project_id"], project_id)
                    self.assertEqual(row["model"], wire["model"])
                stage = wire["text"]["format"]["name"]
                calls.append((row["call_id"], stage, row["funding"], digest))
                if stage == "sigma_research_paper":
                    self.assertEqual(phase, 0)
                    answer = author.model_dump_json()
                elif stage == "sigma_tex_proofread_patches":
                    self.assertEqual(phase, 2)
                    answer = '{"corrections":[]}'
                elif stage == "sigma_paper_eli5_v2":
                    answer = json.dumps({"markdown": explanation})
                else:
                    raise AssertionError(stage)
                response = {
                    "id": "fixture-" + row["call_id"],
                    "status": "completed",
                    "model": wire["model"],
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
                }
                created = {
                    "type": "response.created",
                    "sequence_number": 0,
                    "response": {"id": response["id"]},
                }
                completed = {
                    "type": "response.completed",
                    "sequence_number": 1,
                    "response": response,
                }
                return httpx.Response(
                    200,
                    headers={"Content-Type": "text/event-stream"},
                    content="".join(
                        "data: " + json.dumps(event) + "\n\n" for event in (created, completed)
                    ).encode(),
                )

            module_httpx = SimpleNamespace(**vars(httpx))
            module_httpx.AsyncClient = lambda **kw: httpx.AsyncClient(
                transport=httpx.MockTransport(native_transport), **kw
            )

            async def vertex_adapter(binding, **kwargs):
                stage = kwargs["schema"].__name__

                async def handler(request):
                    self.assertEqual(request.headers["Authorization"], "Bearer fixture-access")
                    self.assertIn("/projects/first-project/locations/global/", request.url.path)
                    observe(binding, request, stage)
                    self.assertIn((binding.attempt_id, calls[-1][3]), fixture.entitlements)
                    native = json.loads(request.content)
                    content = native["contents"][0]["parts"][-1]["text"]
                    if stage == "ManuscriptEdits":
                        self.assertIn(heading, content)
                        answer = manuscript.ManuscriptEdits(
                            edits=[
                                manuscript.Block(
                                    id="section:1", heading="Evidence reviewed", paragraphs=[body]
                                )
                            ]
                        ).model_dump_json()
                    elif stage == "ManuscriptReview":
                        answer = review_response(json.loads(content))
                    else:
                        raise AssertionError(stage)
                    response = {
                        "responseId": binding.attempt_id,
                        "modelVersion": binding.model,
                        "candidates": [
                            {
                                "content": {"role": "model", "parts": [{"text": answer}]},
                                "finishReason": "STOP",
                            }
                        ],
                        "usageMetadata": {
                            "promptTokenCount": 100,
                            "candidatesTokenCount": 50,
                            "thoughtsTokenCount": 0,
                            "cachedContentTokenCount": 0,
                            "totalTokenCount": 150,
                        },
                    }
                    if kwargs.get("stream"):
                        return httpx2.Response(
                            200,
                            headers={"Content-Type": "text/event-stream"},
                            content=("data: " + json.dumps(response) + "\n\n").encode(),
                        )
                    return httpx2.Response(200, json=response)

                kwargs["transport"] = httpx2.MockTransport(handler)
                return await dispatch_vertex(binding, **kwargs)

            async def generate(*args, **kwargs):
                previous = kwargs["progress"]

                async def progress(event):
                    await previous(event)
                    if (phase == 0 and event["stage"] == "sections") or (
                        phase == 1 and event["stage"] == "validation"
                    ):
                        entered.set()
                        await asyncio.Event().wait()

                return await original_generate(*args, **{**kwargs, "progress": progress})

            async def policy(browser, candidate_id, candidate_path, operation, operation_id):
                self.assertEqual(browser, fixture.browser)
                self.assertEqual((candidate_id, candidate_path), (project_id, path))
                policy_calls.append((operation, operation_id))
                if operation == "paper":
                    self.assertEqual(operation_id, run_id)
                return budget

            app = FastAPI()
            app.exception_handlers.update(api.app.exception_handlers)
            app.router.routes.extend(api.app.router.routes)
            app.include_router(
                registration.router(), dependencies=[Depends(api.cloud_workspace_scope)]
            )
            app.state.provider_registration = registration
            app.state.provider_registration_enabled = True
            app.state.local_provider_connector = True
            app.state.managed_native_auxiliary_claim = reserve_native_auxiliary_attempt
            app.state.registered_execution_budget_policy = policy
            app.middleware("http")(cloud_auth.middleware)

            def events(response):
                self.assertEqual(response.status_code, 200, response.text)
                return [
                    json.loads(line.removeprefix("data: "))
                    for line in response.text.splitlines()
                    if line.startswith("data: ")
                ]

            with ExitStack() as stack:
                for context in (
                    patch.object(api, "_PROVIDER_RELEASE_READY", True),
                    patch.object(cloud_auth, "current_principal", fixture.real_principal),
                    patch.object(cloud_workspaces, "workspace_for_subject", return_value=workspace),
                    patch.object(
                        registration,
                        "_vertex_scope_verifier",
                        side_effect=lambda *args, **kwargs: (
                            vertex_available and verifier(*args, **kwargs)
                        ),
                    ),
                    patch.object(
                        api,
                        "require_cloud_inference_binding",
                        side_effect=AssertionError("Legacy API"),
                    ),
                    patch.object(papers, "auth_context", side_effect=AssertionError("Legacy auth")),
                    patch.object(registration, "managed_local_candidate", True),
                    patch.object(
                        registration, "managed_launch_selection", side_effect=managed_selection
                    ),
                    patch.object(registration, "_managed_snapshot_fence", managed_fence),
                    patch(
                        "sigma.provider_inventory.sponsored_auth_context",
                        side_effect=native_discovery,
                    ),
                    patch.dict(
                        openai_connection._credential_states,
                        {native_cache: openai_connection._credential_states[api_key_cache]},
                    ),
                    patch(
                        "sigma.provider_openai_authority.sponsored_plan_credential_fence",
                        side_effect=native_credential,
                    ),
                    patch.object(papers, "httpx", module_httpx),
                    patch.object(papers, "generate", side_effect=generate),
                    patch.object(
                        paper_inference, "dispatch_openai", side_effect=AssertionError("Not native")
                    ),
                    patch.object(paper_inference, "dispatch_vertex", side_effect=vertex_adapter),
                    patch.object(
                        papers.paper_writing_sources,
                        "select",
                        new=AsyncMock(return_value=([], "unavailable")),
                    ),
                ):
                    stack.enter_context(context)
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://localhost:9999",
                    cookies={"sigma_session": fixture.raw},
                    headers={"Origin": "http://localhost:9999"},
                ) as client:
                    prefix = "/api/ai/providers"
                    url = "/api/projects/papers"

                    async def select(connection, model):
                        inventory = await client.get(prefix)
                        self.assertEqual(inventory.status_code, 200, inventory.text)
                        selected = await client.post(
                            prefix + "/select",
                            json={
                                "operation_id": str(uuid4()),
                                "expected_revision": inventory.json()["revision"],
                                "connection_id": connection,
                            },
                        )
                        self.assertEqual(selected.status_code, 200, selected.text)
                        self.assertEqual(selected.json()["status"], "applied")
                        catalog = await client.get(f"{prefix}/{connection}/models")
                        self.assertEqual(catalog.status_code, 200, catalog.text)
                        selected = await client.put(
                            f"{prefix}/{connection}/preferences",
                            json={
                                "operation_id": str(uuid4()),
                                "expected_revision": catalog.json()["revision"],
                                "model_id": model,
                                "thinking_id": "high",
                            },
                        )
                        self.assertEqual(selected.status_code, 200, selected.text)
                        self.assertEqual(selected.json()["status"], "applied")

                    def payload(connection):
                        return {
                            "path": path,
                            "expected_project_id": project_id,
                            "expected_binding": connection,
                        }

                    def generation(connection):
                        return {
                            **payload(connection),
                            "run_id": run_id,
                            "expected_snapshot_sha256": snapshot,
                            "automatically_score_paper": False,
                            "editorial_attention": "local",
                        }

                    async def stop(connection):
                        entered.clear()
                        task = asyncio.create_task(client.post(url, json=generation(connection)))
                        checkpoint_ready = asyncio.create_task(entered.wait())
                        try:
                            done, _ = await asyncio.wait(
                                {task, checkpoint_ready},
                                timeout=45,
                                return_when=asyncio.FIRST_COMPLETED,
                            )
                            if task in done:
                                early = task.result()
                                self.fail(
                                    f"Paper request ended before checkpoint: "
                                    f"HTTP {early.status_code}: {early.text}"
                                )
                            self.assertIn(
                                checkpoint_ready, done, f"Checkpoint timeout; sends={calls!r}"
                            )
                            stopped = await client.post(
                                url + "/cancel", json={**payload(connection), "run_id": run_id}
                            )
                            self.assertEqual(stopped.status_code, 200, stopped.text)
                            self.assertTrue(stopped.json()["cancelled"])
                            result = events(await asyncio.wait_for(task, timeout=30))
                            self.assertEqual(result[-1]["type"], "error", result[-1])
                            self.assertIn("cancelled", result[-1]["error"])
                        finally:
                            checkpoint_ready.cancel()
                            if not task.done():
                                task.cancel()
                            await asyncio.gather(task, checkpoint_ready, return_exceptions=True)

                    async def assert_denied_continuations(first, checkpoint, original_attempt):
                        nonlocal budget
                        # Denied continuations cannot alter accepted work or send again.
                        with self.subTest(case="changed cap"):
                            budget = replace(original_budget, call_limit=13)
                            denied = await client.post(url, json=generation(vertex))
                            self.assertEqual(denied.status_code, 409, denied.text)
                            budget = original_budget
                            self.assertEqual(ledger(), first)
                            self.assertEqual(saved_work(), checkpoint)
                        for state in ("unknown", "conflict"):
                            with self.subTest(case=state):
                                attempt_id = original_attempt["attempt_id"]
                                with cloud_research._transaction() as db:
                                    db.execute(
                                        "UPDATE native_auxiliary_claims_v1 SET state=? WHERE call_id=?",
                                        (state, attempt_id),
                                    )
                                    db.execute(
                                        "UPDATE calls SET status='unknown' WHERE call_id=?",
                                        (attempt_id,),
                                    )
                                held = ledger()
                                denied = await client.post(url, json=generation(vertex))
                                self.assertEqual(denied.status_code, 409, denied.text)
                                self.assertEqual(ledger(), held)
                                self.assertEqual(saved_work(), checkpoint)
                                self.assertEqual(len(calls), 1)
                                # Restore the synthetic fixture for the next case.
                                with cloud_research._transaction() as db:
                                    db.execute(
                                        "UPDATE native_auxiliary_claims_v1 SET state='settled' "
                                        "WHERE call_id=?",
                                        (attempt_id,),
                                    )
                                    db.execute(
                                        "UPDATE calls SET status='usage_estimated' WHERE call_id=?",
                                        (attempt_id,),
                                    )
                        self.assertEqual(ledger(), first)

                    await select(sponsor, "gpt-6.1-sol")
                    await stop(sponsor)
                    first = ledger()
                    self.assertEqual(len(first), 1)
                    self.assertEqual(calls[0][1:3], ("sigma_research_paper", "sponsored"))
                    checkpoint = saved_work()
                    assert checkpoint is not None
                    original_attempt = checkpoint["one_shot_attempt"]
                    job = next(iter(first.values()))["job_id"]
                    assert_cap(job)

                    phase = 1
                    await select(vertex, "gemini-3.5-flash")

                    await assert_denied_continuations(first, checkpoint, original_attempt)
                    # Remove the historical sponsor credential from the actual
                    # account inventory; no old-payer lookup may be necessary.
                    native_available = False
                    try:
                        await stop(vertex)
                    finally:
                        native_available = True
                    middle = ledger()
                    assert_history(first, middle)
                    self.assertEqual(
                        [call[1] for call in calls[1:]], ["ManuscriptEdits", "ManuscriptReview"]
                    )
                    self.assertEqual({row["job_id"] for row in middle.values()}, {job})
                    assert_cap(job)
                    revised = saved_work()
                    assert revised is not None
                    self.assertEqual(revised["one_shot_attempt"], original_attempt)
                    self.assertEqual(revised["one_shot_draft"], checkpoint["one_shot_draft"])
                    accepted = papers._accepted_editorial_attempts(revised)
                    self.assertEqual(sum(len(items) for items in accepted.values()), 2)

                    phase = 2
                    await select(sponsor, "gpt-6.1-sol")
                    vertex_available = False
                    response = events(await client.post(url, json=generation(sponsor)))
                    self.assertEqual(response[-1]["type"], "complete", response[-1])
                    paper_id = response[-1]["result"]["paper_id"]
                    published = owner_read(papers.get_paper, path, paper_id)
                    self.assertEqual(
                        published["draft"]["sections"][0]["heading"], "Evidence reviewed"
                    )
                    self.assertEqual(published["draft"]["sections"][0]["paragraphs"], [body])
                    self.assertEqual(published["draft"]["claims"], author.model_dump()["claims"])
                    self.assertEqual(published["generation"]["one_shot_attempt"], original_attempt)
                    self.assertEqual(
                        published["generation"]["editorial_completed_attempts"], accepted
                    )
                    pdf = owner_read(papers.get_pdf, path, paper_id)
                    self.assertTrue(pdf.startswith(b"%PDF-"))
                    self.assertEqual(hashlib.sha256(pdf).hexdigest(), published["pdf_sha256"])
                    pages, warnings = papers._pdf_text_bounds_diagnostics(pdf)
                    self.assertGreater(pages, 0)
                    self.assertFalse(warnings, warnings)
                    final = ledger()
                    assert_history(middle, final)
                    self.assertEqual({row["job_id"] for row in final.values()}, {job})
                    assert_cap(job)
                    self.assertEqual([call[1] for call in calls].count("sigma_research_paper"), 1)
                    self.assertGreaterEqual(
                        [call[1] for call in calls].count("sigma_tex_proofread_patches"), 1
                    )
                    self.assertEqual(len(calls), len(final))
                    self.assertEqual(len({call[0] for call in calls}), len(calls))
                    for attempt_id, _, funding, wire in calls:
                        row = final[attempt_id]
                        self.assertEqual(row["state"], "settled")
                        if "conflict" in row:
                            self.assertEqual(row["conflict"], 0)
                        self.assertEqual((row["funding"], row["wire_sha"]), (funding, wire))
                        usage = json.loads(row["usage_json"]) if "usage_json" in row else row
                        self.assertEqual((usage["input_tokens"], usage["output_tokens"]), (100, 50))
                        self.assertEqual(row["call_status"], "usage_estimated")
                        if "charged_units" in row:
                            self.assertGreater(row["charged_units"], 0)
                        else:
                            self.assertTrue(row["receipt_sha"])
                        self.assertEqual(row["amount_usd"] > 0, funding == "sponsored")
                    stored = owner_read(papers._read_one, path, paper_id)
                    provenance = [
                        original_attempt,
                        *stored["generation"]["proofreading_completed_attempts"].values(),
                        *(attempt for items in accepted.values() for attempt in items.values()),
                    ]
                    self.assertEqual({attempt["attempt_id"] for attempt in provenance}, set(final))
                    for attempt in provenance:
                        row = final[attempt["attempt_id"]]
                        if "binding_json" not in row:
                            self.assertEqual(attempt["provider"], "openai")
                            self.assertEqual(attempt["model"], row["model"])
                            self.assertEqual(attempt["funding"], row["funding"])
                            self.assertEqual(attempt["connection_id"], sponsor)
                            self.assertEqual(attempt["usage"]["input_tokens"], 100)
                            self.assertEqual(attempt["usage"]["output_tokens"], 50)
                            continue
                        binding = json.loads(row["binding_json"])
                        self.assertEqual(attempt["provider"], binding["family"])
                        self.assertEqual(attempt["model"], binding["model"])
                        self.assertEqual(attempt["effort"], binding["effort"])
                        self.assertEqual(attempt["funding"], binding["funding"])
                        self.assertEqual(attempt["connection_id"], binding["connection_id"])
                        self.assertEqual(
                            attempt["usage"],
                            {
                                "input_tokens": row["input_tokens"],
                                "output_tokens": row["output_tokens"],
                                "cached_input_tokens": row["cached_input_tokens"],
                                "reasoning_output_tokens": row["reasoning_output_tokens"],
                                "invalid": bool(row["invalid"]),
                            },
                        )
                    self.assertEqual(policy_calls, [("paper", run_id)] * 6)
                    decoded = project_transfer.decode_bundle(
                        json.loads(owner_read(project_transfer.export_project, path))
                    )
                    for raw in decoded.values():
                        self.assertNotIn(b"fixture-provider-key-123456789", raw)
                        self.assertNotIn(b"fixture-access", raw)
                        self.assertNotIn(b"fixture-native-token", raw)
                    # Final editorial receipt is bound to the original evidence
                    # and project. Independent copy is explicitly disallowed by
                    # project_copy; recipient acceptance is a separate fixture.
        finally:
            try:
                if hasattr(fixture, "google"):
                    await fixture.google.client.aclose()
                    fixture.google.tmp.cleanup()
            finally:
                fixture.doCleanups()
                os.environ.clear()
                os.environ.update(environment)


if __name__ == "__main__":
    unittest.main()
