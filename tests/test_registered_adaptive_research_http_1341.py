"""Staged real registered adaptive execution; synthetic native transports only."""

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import time
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx
import httpx2
from fastapi import FastAPI
from research_sessions_part1 import investigation, provider_response, skeptic
from test_registered_gemini_paper_http_1341 import make_gemini_fixture

from sigma import (
    api,
    chat,
    cloud_auth,
    cloud_research,
    cloud_workspaces,
    gemini_connection,
    login_sessions,
    openai_connection,
    projects,
    research_role_ingress,
    research_sessions,
)
from sigma.context_optimization import OptimizationConfig
from sigma.context_optimization.wire_context import decode_context
from sigma.inference_adapter import Limits, dispatch_openai
from sigma.inference_vertex import dispatch_vertex, dispatch_vertex_raw
from sigma.provider_inventory import opaque_connection_id
from sigma.provider_registration import ExecutionBudget, ProviderRegistration
from sigma.research_admitted_evidence import settled_evidence


class RegisteredAdaptiveResearchHTTP(unittest.IsolatedAsyncioTestCase):
    async def test_registered_adaptive_peer_reopening_switch_and_resume(self):
        await self._exercise_adaptive_recovery("reopen")

    async def test_adaptive_unsettled_pair_cannot_establish_history(self):
        await self._exercise_adaptive_recovery("unknown")

    async def test_adaptive_postclaim_stop_retains_unknown_liability(self):
        await self._exercise_adaptive_recovery("cancel")

    async def test_real_process_clean_adaptive_resume(self):
        await self._exercise_process_recovery("process_clean")

    async def test_real_process_unknown_adaptive_attempt_never_replayed(self):
        await self._exercise_process_recovery("process_unknown")

    async def _exercise_process_recovery(self, scenario):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            ready = root / "worker-ready.json"
            log_path = root / "worker.log"
            with log_path.open("wb") as log:
                child = await asyncio.to_thread(
                    subprocess.Popen,
                    [
                        sys.executable,
                        str(Path(__file__).resolve()),
                        "--orphan-worker",
                        scenario,
                        str(ready),
                    ],
                    env={**os.environ, "TMPDIR": directory},
                    stdout=log,
                    stderr=log,
                )
            try:
                deadline = time.monotonic() + 75
                while not ready.is_file():
                    if child.poll() is not None or time.monotonic() >= deadline:
                        self.fail(
                            "Crash worker did not reach its durable gate:\n" + log_path.read_text()
                        )
                    await asyncio.sleep(0.05)
                info = json.loads(ready.read_text())
                self.assertNotEqual(info["epoch"], cloud_research._PROCESS_EPOCH)
                state_root = Path(info["root"])
                self.assertTrue(state_root.is_relative_to(root))
                await self._replace_process(child, info, scenario)
            finally:
                if child.poll() is None:
                    child.kill()
                await asyncio.to_thread(child.wait, 10)

    async def _replace_process(self, child, info, scenario):
        root = Path(info["root"])
        workspace = cloud_workspaces.Workspace(
            info["workspace_id"], info["subject_hash"], root, info["email"], info["owner"]
        )
        foreign_root = root.parent / "foreign-workspace"
        foreign_root.mkdir(mode=0o700)
        foreign_subject = "foreign-signed-in-owner"
        foreign_email = "foreign@example.invalid"
        foreign_raw = uuid4().hex
        foreign = cloud_workspaces.Workspace(
            "foreign-workspace", "foreign-owner-hash", foreign_root, foreign_email, foreign_subject
        )
        rs = research_sessions
        with patch.dict(os.environ, info["env"], clear=True):
            cfg = cloud_auth.config()
            assert cfg.database is not None and not cfg.error
            principal = cloud_auth.resolve_session(info["raw"])
            assert principal is not None
            self.assertEqual(principal.subject, info["owner"])
            with cloud_auth._db(cfg) as db:
                db.execute(
                    "INSERT INTO grants(kind,value,role,active,updated_at) "
                    "VALUES ('email',?,'member',1,?)",
                    (foreign_email, cloud_auth._now()),
                )
                login_sessions.issue(
                    db,
                    foreign_raw,
                    foreign_subject,
                    foreign_email,
                    cloud_auth._now(),
                    persistent=True,
                )
            key = hashlib.sha256(
                ("api_key" + os.environ["SIGMA_CLOUD_OPENAI_API_KEY"]).encode()
            ).hexdigest()
            credential = openai_connection._CredentialState(
                result={"status": "connected", "checked_at": "fixture", "ttl_seconds": 300},
                checked_at=time.monotonic(),
                known={"gpt-6.1-sol"},
                last_verified_at=time.monotonic(),
            )
            # The replacement has no verified Vertex grant source. Even
            # metadata/OAuth access is isolated; no historical credential is used.
            module_httpx = SimpleNamespace(**vars(httpx))
            module_httpx.AsyncClient = lambda **kw: httpx.AsyncClient(
                transport=httpx.MockTransport(lambda request: httpx.Response(503)), **kw
            )
            workspace_token = cloud_workspaces.bind_workspace(workspace)
            principal_token = cloud_auth._CURRENT_PRINCIPAL.set(principal)
            try:
                with (
                    patch.object(cloud_workspaces, "storage_root", return_value=root),
                    patch.object(
                        cloud_workspaces,
                        "workspace_for_subject",
                        side_effect=lambda subject: (
                            workspace if subject == info["owner"] else foreign
                        ),
                    ),
                    patch.dict(openai_connection._credential_states, {key: credential}, clear=True),
                    patch.object(
                        openai_connection, "_check", side_effect=AssertionError("Network forbidden")
                    ),
                    patch.object(gemini_connection, "httpx", module_httpx),
                    patch.object(api, "_PROVIDER_RELEASE_READY", True),
                    patch.object(rs, "auth_context", side_effect=AssertionError("Legacy auth")),
                    patch.object(rs, "configuration", side_effect=AssertionError("Legacy config")),
                    patch.object(chat, "respond", side_effect=AssertionError("Legacy Supervisor")),
                    patch.object(
                        research_role_ingress,
                        "dispatch_vertex_raw",
                        side_effect=AssertionError("Historical Vertex replay forbidden"),
                    ),
                    patch.object(
                        chat,
                        "dispatch_vertex",
                        side_effect=AssertionError("Historical Vertex replay forbidden"),
                    ),
                ):
                    await self._verify_process_replacement(child, info, scenario, foreign_raw)
            finally:
                cloud_auth._CURRENT_PRINCIPAL.reset(principal_token)
                cloud_workspaces.reset(workspace_token)

    async def _verify_process_replacement(self, child, info, scenario, foreign_raw):
        rs = research_sessions
        path, run_id = info["path"], info["run_id"]
        registration = ProviderRegistration(Path(info["root"]))
        app = FastAPI()
        app.exception_handlers.update(api.app.exception_handlers)
        app.router.routes.extend(api.app.router.routes)
        app.include_router(registration.router())
        app.state.provider_registration = registration
        app.state.provider_registration_enabled = True
        app.middleware("http")(cloud_auth.middleware)
        original_budget = ExecutionBudget(
            18, 20000000, Decimal(100), "all_provider", Limits(30, 500000, 1000000, 4000)
        )
        budget = original_budget

        async def policy(browser, project, candidate_path, operation, operation_id):
            self.assertEqual(browser.owner, info["owner"])
            self.assertEqual(candidate_path, path)
            self.assertEqual(operation, "resume")
            self.assertEqual(operation_id, run_id)
            self.assertEqual(project, rs._read(path, run_id)["project_id"])
            return budget

        app.state.registered_execution_budget_policy = policy
        routes, sends = {}, []
        original = registration.research_resolver

        def resolver(browser, trusted_budget):
            resolve = original(browser, trusted_budget)

            async def mapped(identity):
                route = await resolve(identity)
                routes[identity.attempt_id] = identity
                return route

            return mapped

        async def adapter(prepared, **kwargs):
            binding = prepared.admission.binding

            async def handler(request):
                identity = routes[binding.attempt_id]
                self.assertEqual(binding.funding, "sponsored")
                self.assertEqual(identity.session_id, run_id)
                self.assertGreaterEqual(identity.cycle, 1 if scenario == "process_unknown" else 2)
                self.assertNotIn("previous_response_id", request.content.decode())
                self.assertNotIn(binding.attempt_id, sends)
                sends.append(binding.attempt_id)
                if identity.role == "supervisor":
                    result = {
                        "assessment": "Independent review",
                        "dimensions": {
                            "objective_alignment": 6,
                            "originality": 5,
                            "substantive_advancement": 5,
                            "evidence_validation": 4,
                            "research_health": 7,
                        },
                        "action": "continue",
                        "recipient": None,
                        "guidance": "",
                        "breakthrough_candidate": False,
                        "breakthrough_detail": "",
                    }
                else:
                    result = (
                        investigation(identity.cycle)
                        if identity.role == "investigator"
                        else skeptic(identity.cycle)
                    )
                    result["context_requests"] = []
                    result["next_opportunities"] = []
                    if identity.role == "skeptic":
                        result["next_question"] = ""
                        result["prior_opportunity_outcome"] = None
                response = (
                    {
                        "status": "completed",
                        "usage": {
                            "input_tokens": 120,
                            "output_tokens": 80,
                            "input_tokens_details": {"cached_tokens": 20},
                        },
                        "output": [
                            {
                                "type": "message",
                                "content": [{"type": "output_text", "text": json.dumps(result)}],
                            }
                        ],
                    }
                    if identity.role == "supervisor"
                    else provider_response(result)
                )
                return httpx.Response(200, json={**response, "model": binding.model})

            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handler))

        def ledger():
            with cloud_research._connect() as db:
                job = db.execute(
                    "SELECT status,process_epoch FROM jobs WHERE session_id=?", (run_id,)
                ).fetchone()
                cap = db.execute(
                    "SELECT cost_scope,cost_limit_units,call_limit,token_limit "
                    "FROM provider_job_caps_v1 WHERE job_id=?",
                    (run_id,),
                ).fetchone()
                attempts = db.execute(
                    "SELECT p.attempt_id,p.funding,p.state,p.wire_sha,p.held_units,p.charged_units,"
                    "c.status,c.amount_usd,c.token_reservation,c.maximum_liability_usd "
                    "FROM provider_attempts_v1 p JOIN calls c ON c.call_id=p.attempt_id "
                    "WHERE p.job_id=? ORDER BY p.rowid",
                    (run_id,),
                ).fetchall()
                assert job is not None and cap is not None
                return tuple(job), tuple(cap), [tuple(row) for row in attempts]

        with (
            patch.object(registration, "research_resolver", side_effect=resolver),
            patch.object(research_role_ingress, "dispatch_openai", side_effect=adapter),
            patch.object(chat, "dispatch_openai", side_effect=adapter),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://localhost:9999",
                cookies={"sigma_session": info["raw"]},
                headers={"Origin": "http://localhost:9999"},
            ) as client:
                url = "/api/projects/research-sessions/" + run_id
                control = url + "/control"
                saved = rs._read(path, run_id)
                old_job, cap, before = ledger()
                self.assertEqual(old_job, ("running", info["epoch"]))
                self.assertEqual(saved["status"], "running")
                self.assertTrue(any(row[1] == "google_project" for row in before))
                # A different process with a valid cookie still cannot steal
                # the live worker's checkpoint or retire its funded reservation.
                live = await client.get(url, params={"path": path})
                self.assertEqual(live.status_code, 200, live.text)
                self.assertEqual(live.json()["status"], "running")
                cloud_research.reconcile_orphaned_jobs()
                self.assertEqual(rs._read(path, run_id), saved)
                self.assertEqual(ledger(), (old_job, cap, before))
                self.assertIsNone(child.poll())
                child.kill()
                self.assertEqual(await asyncio.to_thread(child.wait, 10), -9)
                # Ledger-only maintenance may precede creator reconnect. It
                # must not rewrite the checkpoint, and must keep old epoch.
                cloud_research.reconcile_orphaned_jobs()
                self.assertEqual(rs._read(path, run_id), saved)
                retired, retired_cap, retired_rows = ledger()
                self.assertEqual(retired, ("interrupted", info["epoch"]))
                self.assertEqual(retired_cap, cap)
                self.assertEqual(len(retired_rows), len(before))
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://localhost:9999",
                    cookies={"sigma_session": foreign_raw},
                    headers={"Origin": "http://localhost:9999"},
                ) as foreign_client:
                    forbidden = await foreign_client.get(url, params={"path": path})
                    self.assertEqual(forbidden.status_code, 404, forbidden.text)
                    forbidden_resume = await foreign_client.post(
                        control, json={"path": path, "action": "resume"}
                    )
                    self.assertEqual(forbidden_resume.status_code, 404, forbidden_resume.text)
                self.assertEqual(rs._read(path, run_id), saved)
                self.assertEqual(ledger(), (retired, cap, retired_rows))
                response = await client.get(url, params={"path": path})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["status"], "paused")
                recovered = rs._read(path, run_id)
                self.assertEqual(recovered["artifacts"], saved["artifacts"])
                self.assertEqual(ledger(), (retired, cap, retired_rows))
                again = await client.get(url, params={"path": path})
                self.assertEqual(again.status_code, 200, again.text)
                self.assertEqual(rs._read(path, run_id), recovered)
                # Fresh selection under the replacement's verified browser,
                # with no historical Vertex grant or continuation.
                prefix = "/api/ai/providers"
                inventory = await client.get(prefix)
                self.assertEqual(inventory.status_code, 200, inventory.text)
                selected = await client.post(
                    prefix + "/select",
                    json={
                        "operation_id": str(uuid4()),
                        "expected_revision": inventory.json()["revision"],
                        "connection_id": info["sponsored"],
                    },
                )
                self.assertEqual(selected.status_code, 200, selected.text)
                self.assertEqual(selected.json()["status"], "applied")
                retired_step = None
                if scenario == "process_unknown":
                    self.assertFalse(recovered.get("admitted_orphan_recovery_blocked"))
                    self.assertEqual(recovered["steps"][-1]["status"], "interrupted")
                    self.assertEqual(recovered["steps"][-1]["attempt_status"], "unknown")
                    self.assertEqual(before[-1][2], "intent")
                    self.assertEqual(retired_rows[-1][2], "unknown")
                    self.assertEqual(retired_rows[-1][6], "unknown")
                    self.assertEqual(retired_rows[-1][3:6], before[-1][3:6])
                    self.assertEqual(retired_rows[-1][7:], before[-1][7:])
                    self.assertEqual(sends, [])
                    retired_step = recovered["steps"][-1]
                    self.assertEqual(retired_step["id"], retired_rows[-1][0])
                    self.assertNotIn("output", retired_step)
                else:
                    self.assertEqual(retired_rows, before)
                    self.assertEqual(recovered["steps"], saved["steps"])
                self.assertEqual(recovered["supervisor_reviews"], saved["supervisor_reviews"])
                budget = replace(original_budget, call_limit=19)
                denied = await client.post(control, json={"path": path, "action": "resume"})
                self.assertIn(denied.status_code, (400, 409, 503), denied.text)
                self.assertEqual(rs._read(path, run_id), recovered)
                self.assertEqual(ledger(), (retired, cap, retired_rows))
                budget = original_budget
                resumed = await client.post(control, json={"path": path, "action": "resume"})
                self.assertEqual(resumed.status_code, 200, resumed.text)
                task = rs._tasks[run_id]
                try:
                    await asyncio.wait_for(task, timeout=45)
                finally:
                    if not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                final = rs._read(path, run_id)
                self.assertEqual(final["status"], "ended", final.get("message"))
                self.assertGreater(len(final["artifacts"]), len(saved["artifacts"]))
                self.assertEqual(final["artifacts"][: len(saved["artifacts"])], saved["artifacts"])
                self.assertEqual(final["steps"][: len(recovered["steps"])], recovered["steps"])
                self.assertEqual(
                    final["supervisor_reviews"][: len(saved["supervisor_reviews"])],
                    saved["supervisor_reviews"],
                )
                job, final_cap, after = ledger()
                self.assertEqual(job, ("terminal", cloud_research._PROCESS_EPOCH))
                self.assertEqual(final_cap, cap)
                self.assertEqual(after[: len(retired_rows)], retired_rows)
                self.assertGreaterEqual(len(sends), 1 if scenario == "process_unknown" else 2)
                self.assertEqual([row[0] for row in after[len(retired_rows) :]], sends)
                self.assertTrue(set(sends).isdisjoint(row[0] for row in retired_rows))
                self.assertTrue(
                    all(row[1:3] == ("sponsored", "settled") for row in after[len(retired_rows) :])
                )
                if scenario == "process_unknown":
                    assert retired_step is not None
                    self.assertTrue(
                        any(
                            (
                                routes[attempt].strategy_id,
                                routes[attempt].role,
                                routes[attempt].cycle,
                            )
                            == (
                                retired_step["strategy_id"],
                                retired_step["role"],
                                retired_step["cycle"],
                            )
                            for attempt in sends
                        )
                    )

    async def _exercise_adaptive_recovery(
        self, scenario, *, process_ready_path: Path | None = None
    ):
        fixture = make_gemini_fixture()
        await fixture.asyncSetUp()
        self.addCleanup(fixture.doCleanups)
        self.addCleanup(fixture.google.tmp.cleanup)
        self.addAsyncCleanup(fixture.google.client.aclose)
        await fixture.select_gemini()
        workspace = cloud_workspaces.current()
        assert workspace is not None
        path = fixture.view.path
        project_id = fixture.view.project.id
        strategy = projects.create_strategy(
            path, "Independent approach", "Check synthetic boundary conditions."
        ).project.strategies[0]
        first = strategy
        peer = projects.create_strategy(
            path, "Peer recurrence", "Check the independent finite recurrence boundary."
        ).project.strategies[-1]
        rs = research_sessions
        rs.save_limits(path, {**rs.DEFAULT_LIMITS, "research_rounds": 3, "model_calls": 12})
        registration = fixture.registration
        vertex = fixture.connection
        sponsored = opaque_connection_id(
            fixture.owner, "chatgpt_sponsored", f"cloud_service_api_key:{workspace.subject_hash}"
        )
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

        async def policy(browser, candidate_project, candidate_path, operation, operation_id):
            self.assertEqual(browser, fixture.browser)
            self.assertEqual((candidate_project, candidate_path), (project_id, path))
            self.assertIn(operation, ("start", "resume"))
            self.assertTrue(operation_id)
            return budget

        original_budget = budget
        application.state.registered_execution_budget_policy = policy
        routes = {}
        sends = []
        ready = asyncio.Event()
        proceed = asyncio.Event()
        restart = asyncio.Event()
        claimed = asyncio.Event()
        resumed = False
        question = "Check the finite recurrence boundary with a new peer result."
        peer_question = "Derive a distinct independent finite recurrence consequence."
        seen = {}
        supervisor_wires = {}
        selector = None
        target_id = None
        blocked = None
        original = registration.research_resolver

        def resolver(browser, trusted_budget):
            resolve = original(browser, trusted_budget)

            async def gated(identity):
                if (
                    identity.strategy_id == first.id
                    and identity.cycle == 1
                    and identity.role == "skeptic"
                ):
                    ready.set()
                    await proceed.wait()
                if (
                    identity.strategy_id == first.id
                    and identity.cycle == (2 if scenario == "process_clean" else 3)
                    and identity.role == "investigator"
                    and not resumed
                ):
                    restart.set()
                    await asyncio.Event().wait()
                route = await resolve(identity)
                routes[identity.attempt_id] = identity
                return route

            return gated

        profile = {
            "SIGMA_RESEARCH_ITERATION_CONTRACT": "paired-v1",
            "SIGMA_RESEARCH_ITERATION_POLICY": "adaptive-v1",
            "SIGMA_RESEARCH_SCHEDULE_POLICY": "adaptive-schedule-v1",
            "SIGMA_RESEARCH_CONTEXT_POLICY": "targeted-v1",
        }
        assessment = {
            "assessment": "Independent review",
            "dimensions": {
                "objective_alignment": 6,
                "originality": 5,
                "substantive_advancement": 5,
                "evidence_validation": 4,
                "research_health": 7,
            },
            "action": "continue",
            "recipient": None,
            "guidance": "",
            "breakthrough_candidate": False,
            "breakthrough_detail": "",
        }

        def record(binding, request):
            identity = routes[binding.attempt_id]
            with cloud_research._transaction() as db:
                row = db.execute(
                    "SELECT state,funding,wire_sha FROM provider_attempts_v1 WHERE attempt_id=?",
                    (binding.attempt_id,),
                ).fetchone()
                self.assertEqual(
                    tuple(row),
                    ("intent", binding.funding, hashlib.sha256(request.content).hexdigest()),
                )
            sends.append((binding.attempt_id, binding.funding, identity.role))
            if identity.role == "supervisor":
                slot = (identity.strategy_id, identity.cycle)
                self.assertNotIn(slot, supervisor_wires)
                supervisor_wires[slot] = (
                    binding.attempt_id,
                    binding.family,
                    hashlib.sha256(request.content).hexdigest(),
                )
                return assessment
            nonlocal selector, target_id, blocked
            payload = json.loads(request.content)
            input_text = (
                payload["contents"][0]["parts"][0]["text"]
                if binding.family == "vertex"
                else payload["input"]
            )
            context = decode_context(input_text)
            role = identity.role
            lane = context["strategy"]["id"]
            cycle = context["cycle"]
            slot = (lane, role, cycle)
            self.assertIn(lane, (first.id, peer.id))
            if not (scenario == "cancel" and resumed and slot == (first.id, "skeptic", 1)):
                self.assertNotIn(slot, seen)
            if role == "skeptic":
                self.assertIn((lane, "investigator", cycle), seen)
            seen[slot] = hashlib.sha256(request.content).hexdigest()
            output = investigation(cycle) if role == "investigator" else skeptic(cycle)
            output["next_opportunities"] = []
            output["context_requests"] = []
            if scenario == "cancel" and resumed:
                if role == "skeptic":
                    output["prior_opportunity_outcome"] = None
                    output["next_question"] = ""
                return output
            if role == "investigator":
                output["claim"] = "A finite recurrence boundary has an independent test."
                output["method"] = "Check the finite recurrence boundary."
                if lane == first.id and cycle == 2:
                    anchor = next(
                        row
                        for row in context["other_strategy_evidence"]
                        if row["strategy_id"] == peer.id
                    )
                    selector = "followup:" + anchor["artifact_id"]
                    output["context_requests"] = [{"kind": "peer_artifact", "target": selector}]
                    instructions = (
                        payload["systemInstruction"]["parts"][0]["text"]
                        if binding.family == "vertex"
                        else payload["instructions"]
                    )
                    self.assertIn("followup:", instructions)
                elif lane == first.id and cycle == 3:
                    self.assertEqual(context["question"], question)
                    matches = [
                        row
                        for row in context["context_retrieval_results"]
                        if row["target"] == selector
                    ]
                    self.assertTrue(matches)
                    saved = rs._read(path, identity.session_id)
                    new = next(
                        row
                        for row in saved["artifacts"]
                        if row["strategy_id"] == peer.id and row["strategy_cycle"] == 3
                    )
                    self.assertTrue(
                        all(
                            row["dependency_outcome"] == "delivered"
                            and row["artifact_id"] == new["id"]
                            and row["source_strategy_id"] == peer.id
                            and row["source_digest"]
                            for row in matches
                        )
                    )
                    supplied = next(
                        row
                        for row in context["other_strategy_evidence"]
                        if row["artifact_id"] == new["id"]
                    )
                    self.assertEqual(supplied["investigator_output"], new["investigator_output"])
                    self.assertEqual(supplied["skeptic_output"], new["skeptic_output"])
                    self.assertEqual(
                        supplied["approval_status"],
                        "peer_work_not_researcher_approved_transfer",
                    )
            else:
                output["prior_opportunity_outcome"] = None
                output["next_question"] = ""
                if cycle == 1 or (lane == peer.id and cycle == 2):
                    next_question = peer_question if cycle == 2 else question
                    output["next_question"] = next_question
                    output["next_opportunities"] = [
                        {
                            "mode": "deepen",
                            "question": next_question,
                            "reason": "Independent finite test of the recurrence boundary.",
                            "expected_progress": "Check a distinct finite consequence.",
                            "dependency_request_id": None,
                        }
                    ]
                elif lane == first.id and cycle == 2:
                    result = next(
                        row
                        for row in context["context_retrieval_results"]
                        if row["target"] == selector
                    )
                    self.assertEqual(result["status"], "peer_followup_unavailable")
                    output["context_requests"] = [{"kind": "peer_artifact", "target": selector}]
                    output["next_opportunities"] = [
                        {
                            "mode": "integrate",
                            "question": question,
                            "reason": "A new attributable peer result is required.",
                            "expected_progress": "Check the related finite argument.",
                            "dependency_request_id": result["request_id"],
                        }
                    ]
                elif lane == peer.id and cycle == 3:
                    saved = rs._read(path, identity.session_id)
                    blocked = json.loads(json.dumps(saved["strategy_runs"][0]))
                    self.assertEqual(blocked["adaptive_schedule"]["state"], "parked")
                    target = next(
                        row
                        for row in saved["artifacts"]
                        if row["strategy_id"] == first.id and row["strategy_cycle"] == 2
                    )
                    target_id = target["id"]
                    self.assertIn(
                        target_id,
                        [row["artifact_id"] for row in context["other_strategy_evidence"]],
                    )
                    output["cross_strategy_relations"] = [
                        {
                            "strategy_id": first.id,
                            "artifact_id": target_id,
                            "relation": "complements",
                            "rationale": "An independent finite test of the blocked recurrence.",
                        }
                    ]
            return output

        async def openai_adapter(prepared, **kwargs):
            binding = prepared.admission.binding

            async def handler(request):
                value = record(binding, request)
                if routes[binding.attempt_id].role == "supervisor":
                    response = {
                        "status": "completed",
                        "usage": {
                            "input_tokens": 120,
                            "output_tokens": 80,
                            "input_tokens_details": {"cached_tokens": 20},
                        },
                        "output": [
                            {
                                "type": "message",
                                "content": [{"type": "output_text", "text": json.dumps(value)}],
                            }
                        ],
                    }
                else:
                    response = provider_response(value)
                return httpx.Response(200, json={**response, "model": binding.model})

            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handler))

        async def vertex_adapter(binding, **kwargs):
            async def handler(request):
                self.assertEqual(request.url.host, "aiplatform.googleapis.com")
                self.assertNotIn("previous_response_id", request.content.decode())
                value = record(binding, request)
                if (
                    scenario in ("cancel", "process_unknown")
                    and routes[binding.attempt_id].role == "skeptic"
                ):
                    claimed.set()
                    await asyncio.Event().wait()
                    raise AssertionError("Cancelled transport completed")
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
                            "promptTokenCount": 120,
                            "thoughtsTokenCount": 0,
                            **(
                                {}
                                if scenario == "unknown"
                                and routes[binding.attempt_id].role == "skeptic"
                                else {
                                    "candidatesTokenCount": 80,
                                    "totalTokenCount": 200,
                                    "cachedContentTokenCount": 0,
                                }
                            ),
                        },
                    },
                )

            kwargs["transport"] = httpx2.MockTransport(handler)
            if routes[binding.attempt_id].role == "supervisor":
                return await dispatch_vertex(binding, **kwargs)
            return await dispatch_vertex_raw(binding, **kwargs)

        async def select(client, connection, model):
            prefix = "/api/ai/providers"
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
            preference = await client.put(
                f"{prefix}/{connection}/preferences",
                json={
                    "operation_id": str(uuid4()),
                    "expected_revision": catalog.json()["revision"],
                    "model_id": model,
                    "thinking_id": "high",
                },
            )
            self.assertEqual(preference.status_code, 200, preference.text)
            self.assertEqual(preference.json()["status"], "applied")

        task = None
        with (
            patch.dict(os.environ, profile),
            patch.object(cloud_auth, "current_principal", fixture.real_principal),
            patch.object(cloud_workspaces, "workspace_for_subject", return_value=workspace),
            patch.object(api, "_PROVIDER_RELEASE_READY", True),
            patch.object(registration, "research_resolver", side_effect=resolver),
            patch.object(OptimizationConfig, "for_new_session", return_value=OptimizationConfig()),
            patch.object(rs, "auth_context", side_effect=AssertionError("Legacy auth")),
            patch.object(rs, "configuration", side_effect=AssertionError("Legacy configuration")),
            patch.object(chat, "respond", side_effect=AssertionError("Legacy Supervisor")),
            patch.object(research_role_ingress, "dispatch_openai", side_effect=openai_adapter),
            patch.object(chat, "dispatch_openai", side_effect=openai_adapter),
            patch.object(research_role_ingress, "dispatch_vertex_raw", side_effect=vertex_adapter),
            patch.object(chat, "dispatch_vertex", side_effect=vertex_adapter),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=application),
                base_url="http://localhost:9999",
                cookies={"sigma_session": fixture.raw},
                headers={"Origin": "http://localhost:9999"},
            ) as client:
                await select(client, sponsored, "gpt-6.1-sol")
                url = "/api/projects/research-sessions"
                key = str(uuid4())
                payload = {
                    "path": path,
                    "strategy_id": first.id,
                    "strategy_ids": [first.id, peer.id] if scenario == "reopen" else [first.id],
                    "expected_project_id": project_id,
                    "expected_binding": sponsored,
                    "idempotency_key": key,
                    "session_settings": {"turn_limit": 3, "supervisor_mode": "none"},
                }
                try:
                    started = await client.post(f"{url}/start", json=payload)
                    self.assertEqual(started.status_code, 200, started.text)
                    run_id = started.json()["id"]
                    task = rs._tasks[run_id]
                    await asyncio.wait_for(ready.wait(), timeout=15)
                    await select(client, vertex, "gemini-3.5-flash")
                    proceed.set()
                    control = f"{url}/{run_id}/control"
                    if process_ready_path is not None:
                        gate = claimed if scenario == "process_unknown" else restart
                        await asyncio.wait_for(gate.wait(), timeout=30)
                        principal = cloud_auth.resolve_session(fixture.raw)
                        assert principal is not None
                        token = cloud_auth._CURRENT_PRINCIPAL.set(principal)
                        try:
                            saved = rs._read(path, run_id)
                            self.assertEqual(saved["status"], "running")
                            if scenario == "process_clean":
                                self.assertEqual(len(saved["artifacts"]), 1)
                                self.assertTrue(
                                    all(row["status"] == "completed" for row in saved["steps"])
                                )
                            else:
                                self.assertTrue(
                                    any(row["status"] == "running" for row in saved["steps"])
                                )
                        finally:
                            cloud_auth._CURRENT_PRINCIPAL.reset(token)
                        # All credentials and environment values here are the
                        # isolated synthetic fixture's, not host credentials.
                        info = {
                            "env": dict(os.environ),
                            "workspace_id": workspace.workspace_id,
                            "subject_hash": workspace.subject_hash,
                            "root": str(workspace.path),
                            "owner": fixture.owner,
                            "email": fixture.email,
                            "raw": fixture.raw,
                            "path": path,
                            "run_id": run_id,
                            "epoch": cloud_research._PROCESS_EPOCH,
                            "sponsored": sponsored,
                            "vertex": vertex,
                        }
                        staging = process_ready_path.with_suffix(".tmp")
                        staging.write_text(json.dumps(info))
                        os.replace(staging, process_ready_path)
                        # Parent sends SIGKILL: no graceful shutdown, task
                        # cancellation, receipt handling or fixture cleanup.
                        await asyncio.Event().wait()
                        raise AssertionError("Crash worker unexpectedly released")
                    if scenario != "reopen":
                        if scenario == "cancel":
                            await asyncio.wait_for(claimed.wait(), timeout=15)
                            stopped = await client.post(
                                control, json={"path": path, "action": "stop"}
                            )
                            self.assertEqual(stopped.status_code, 200, stopped.text)
                        await asyncio.wait_for(
                            asyncio.gather(task, return_exceptions=True), timeout=30
                        )
                        principal = cloud_auth.resolve_session(fixture.raw)
                        assert principal is not None
                        token = cloud_auth._CURRENT_PRINCIPAL.set(principal)
                        try:
                            failed = rs._read(path, run_id)
                            self.assertEqual(failed["artifacts"], [])
                            self.assertEqual(len(seen), 2)
                            self.assertTrue(all(row["cycle"] == 1 for row in failed["steps"]))
                            review = next(
                                row for row in failed["steps"] if row["role"] == "skeptic"
                            )
                            if scenario == "cancel":
                                self.assertNotEqual(review["status"], "completed")
                                self.assertNotIn("output", review)
                            self.assertIsNone(
                                settled_evidence(
                                    review,
                                    path=path,
                                    project_id=project_id,
                                    session_id=run_id,
                                    budget=(18, 20000000, "all_provider", Decimal(100)),
                                )
                            )
                        finally:
                            cloud_auth._CURRENT_PRINCIPAL.reset(token)

                        def liability():
                            with cloud_research._transaction() as db:
                                return [
                                    tuple(row)
                                    for row in db.execute(
                                        "SELECT attempt_id,funding,state,wire_sha "
                                        "FROM provider_attempts_v1 WHERE job_id=? ORDER BY rowid",
                                        (run_id,),
                                    )
                                ]

                        before = liability()
                        skeptic_claim = next(row for row in before if row[0] == review["id"])
                        self.assertEqual(skeptic_claim[1:3], ("google_project", "unknown"))
                        await select(client, sponsored, "gpt-6.1-sol")
                        if scenario != "cancel":
                            denied = await client.post(
                                control, json={"path": path, "action": "resume"}
                            )
                            self.assertIn(denied.status_code, (400, 409, 503), denied.text)
                            self.assertEqual(liability(), before)
                            self.assertEqual(len(seen), 2)
                            return

                        def cap_snapshot():
                            with cloud_research._connect() as db:
                                cap = db.execute(
                                    "SELECT cost_scope,cost_limit_units,call_limit,token_limit "
                                    "FROM provider_job_caps_v1 WHERE job_id=?",
                                    (run_id,),
                                ).fetchone()
                                assert cap is not None
                                return tuple(cap)

                        original_cap = cap_snapshot()
                        original_sends = list(sends)
                        resumed = True
                        result = await client.post(control, json={"path": path, "action": "resume"})
                        self.assertEqual(result.status_code, 200, result.text)
                        task = rs._tasks[run_id]
                        await asyncio.wait_for(task, timeout=30)
                        after = liability()
                        self.assertEqual(cap_snapshot(), original_cap)
                        self.assertEqual(after[: len(before)], before)
                        self.assertEqual(sends[: len(original_sends)], original_sends)
                        new_sends = sends[len(original_sends) :]
                        self.assertTrue(new_sends)
                        self.assertEqual(len({attempt for attempt, _, _ in sends}), len(sends))
                        self.assertEqual(
                            [row[0] for row in after[len(before) :]],
                            [attempt for attempt, _, _ in new_sends],
                        )
                        self.assertTrue(
                            all(
                                row[1:3] == ("sponsored", "settled") for row in after[len(before) :]
                            )
                        )
                        token = cloud_auth._CURRENT_PRINCIPAL.set(principal)
                        try:
                            final = rs._read(path, run_id)
                            self.assertGreater(len(final["artifacts"]), 0)
                            self.assertEqual(
                                final["steps"][: len(failed["steps"])], failed["steps"]
                            )
                            fresh = next(
                                step
                                for step in final["steps"][len(failed["steps"]) :]
                                if step["role"] == "skeptic"
                                and step["strategy_id"] == review["strategy_id"]
                                and step["cycle"] == review["cycle"]
                                and step["status"] == "completed"
                            )
                            self.assertNotEqual(fresh["id"], review["id"])
                        finally:
                            cloud_auth._CURRENT_PRINCIPAL.reset(token)
                        return
                    await asyncio.wait_for(restart.wait(), timeout=30)
                    stopped = await client.post(control, json={"path": path, "action": "stop"})
                    self.assertEqual(stopped.status_code, 200, stopped.text)
                    await asyncio.gather(task, return_exceptions=True)
                    self.assertEqual(len(seen), 10)
                    self.assertIsNotNone(blocked)
                    principal = cloud_auth.resolve_session(fixture.raw)
                    assert principal is not None
                    self.assertEqual(principal.subject, workspace.verified_subject)
                    token = cloud_auth._CURRENT_PRINCIPAL.set(principal)
                    try:
                        saved = rs._read(path, run_id)
                        self.assertEqual(len(saved["artifacts"]), 5)
                        self.assertEqual(saved["iteration_policy_version"], "adaptive-v1")
                        self.assertEqual(saved["adaptive_schedule_version"], "adaptive-schedule-v1")
                        self.assertEqual(
                            saved["strategy_runs"][0]["adaptive_schedule"]["state"], "reopened"
                        )
                        self.assertNotIn((first.id, "investigator", 3), seen)
                        assert blocked is not None
                        self.assertEqual(blocked["adaptive_schedule"]["state"], "parked")
                    finally:
                        cloud_auth._CURRENT_PRINCIPAL.reset(token)

                    def ledger():
                        with cloud_research._transaction() as db:
                            caps = db.execute(
                                "SELECT cost_scope,cost_limit_units,call_limit,token_limit "
                                "FROM provider_job_caps_v1 WHERE job_id=?",
                                (run_id,),
                            ).fetchone()
                            rows = db.execute(
                                "SELECT attempt_id,funding,state,wire_sha FROM provider_attempts_v1 "
                                "WHERE job_id=? ORDER BY rowid",
                                (run_id,),
                            ).fetchall()
                            assert caps is not None
                            return tuple(caps), [tuple(row) for row in rows]

                    cap, prior = ledger()
                    self.assertEqual(cap[2:], (18, 20000000))
                    await select(client, sponsored, "gpt-6.1-sol")
                    budget = replace(original_budget, call_limit=19)
                    denied = await client.post(control, json={"path": path, "action": "resume"})
                    self.assertIn(denied.status_code, (400, 409, 503), denied.text)
                    self.assertEqual(ledger(), (cap, prior))
                    token = cloud_auth._CURRENT_PRINCIPAL.set(principal)
                    try:
                        self.assertEqual(rs._read(path, run_id), saved)
                    finally:
                        cloud_auth._CURRENT_PRINCIPAL.reset(token)
                    self.assertEqual(len(seen), 10)
                    budget = original_budget
                    resumed = True
                    response = await client.post(control, json={"path": path, "action": "resume"})
                    self.assertEqual(response.status_code, 200, response.text)
                    task = rs._tasks[run_id]
                    await asyncio.wait_for(task, timeout=30)
                    self.assertEqual(len(seen), 12)
                    self.assertEqual(len({attempt for attempt, _, _ in sends}), len(sends))
                    self.assertIn("sponsored", {funding for _, funding, _ in sends})
                    self.assertIn("google_project", {funding for _, funding, _ in sends})
                    self.assertEqual(sends[-1][1], "sponsored")
                    final_cap, after = ledger()
                    self.assertEqual(final_cap, cap)
                    self.assertEqual(after[: len(prior)], prior)
                    self.assertTrue(all(row[2] == "settled" for row in after))
                    self.assertEqual(len(after), len(sends))
                    token = cloud_auth._CURRENT_PRINCIPAL.set(principal)
                    try:
                        final = rs._read(path, run_id)
                        self.assertEqual(final["status"], "ended", final.get("message"))
                        self.assertEqual(len(final["artifacts"]), 6)
                        self.assertEqual(final["artifacts"][:5], saved["artifacts"])
                        reviews = final["supervisor_reviews"]
                        self.assertEqual(len(reviews), 6)
                        self.assertEqual(len(supervisor_wires), 6)
                        self.assertEqual(
                            {family for _, family, _ in supervisor_wires.values()},
                            {"openai", "vertex"},
                        )
                        by_attempt = {row[0]: row for row in after}
                        for review in reviews:
                            slot = (review["strategy_id"], review["cycle"])
                            attempt, family, digest = supervisor_wires[slot]
                            self.assertEqual(review["id"], attempt)
                            self.assertEqual(review["status"], "completed", review.get("reason"))
                            self.assertEqual(review["attempt_status"], "settled")
                            self.assertEqual(review["assessment"], assessment)
                            self.assertEqual(review["token_usage_status"], "reported")
                            receipt = review["inference_observation"]
                            self.assertEqual(receipt["attempt_id"], attempt)
                            self.assertEqual(receipt["provider"], family)
                            self.assertEqual(receipt["receipt_state"], "terminal")
                            self.assertEqual(receipt["request_sha256"], digest)
                            self.assertEqual(by_attempt[attempt][2:], ("settled", digest))
                            checkpoint = review["semantic_checkpoint"]
                            self.assertEqual(checkpoint["role"], "supervisor")
                            self.assertEqual(
                                checkpoint["accepted_steps"],
                                {
                                    step["role"]: step["id"]
                                    for step in final["steps"]
                                    if step["strategy_id"] == slot[0] and step["cycle"] == slot[1]
                                },
                            )
                        self.assertEqual(
                            final["supervisor_reviews"][: len(saved["supervisor_reviews"])],
                            saved["supervisor_reviews"],
                        )
                        for step in final["steps"]:
                            if step.get("role") not in ("investigator", "skeptic"):
                                continue
                            slot = (step["strategy_id"], step["role"], step["cycle"])
                            self.assertNotIn("provider_input_audit", step)
                            evidence = settled_evidence(
                                step,
                                path=path,
                                project_id=project_id,
                                session_id=run_id,
                                budget=(18, 20000000, "all_provider", Decimal(100)),
                            )
                            self.assertIsNotNone(evidence)
                            assert evidence is not None
                            self.assertEqual(evidence["wire_sha256"], seen[slot])
                            self.assertIn("adaptive_history", evidence)
                            old_receipt = dict(step["inference_observation"])
                            old_usage = dict(old_receipt["usage"])
                            old_usage.pop("cache_write_input_tokens", None)
                            old_receipt["usage"] = old_usage
                            old_step = {**step, "inference_observation": old_receipt}
                            self.assertEqual(
                                settled_evidence(
                                    old_step,
                                    path=path,
                                    project_id=project_id,
                                    session_id=run_id,
                                    budget=(18, 20000000, "all_provider", Decimal(100)),
                                ),
                                evidence,
                            )
                            old_usage["cache_write_input_tokens"] = 0
                            self.assertIsNone(
                                settled_evidence(
                                    old_step,
                                    path=path,
                                    project_id=project_id,
                                    session_id=run_id,
                                    budget=(18, 20000000, "all_provider", Decimal(100)),
                                )
                            )
                    finally:
                        cloud_auth._CURRENT_PRINCIPAL.reset(token)
                    replay = await client.post(f"{url}/start", json=payload)
                    self.assertEqual(replay.status_code, 200, replay.text)
                    self.assertEqual(replay.json()["id"], run_id)
                    self.assertEqual(ledger(), (final_cap, after))

                finally:
                    if task is not None and not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--orphan-worker":
        worker = RegisteredAdaptiveResearchHTTP(
            "test_registered_adaptive_peer_reopening_switch_and_resume"
        )
        asyncio.run(
            worker._exercise_adaptive_recovery(sys.argv[2], process_ready_path=Path(sys.argv[3]))
        )
    else:
        unittest.main()
