"""Real registered Q/A endpoint with synthetic native provider wires only."""

import asyncio
import hashlib
import json
import unittest
from decimal import Decimal
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
import httpx2
from fastapi import Depends, FastAPI, Request
from test_registered_gemini_paper_http_1341 import make_gemini_fixture

from sigma import (
    api,
    cloud_auth,
    cloud_research,
    cloud_workspaces,
    login_sessions,
    project_collaboration,
    research_auxiliary_ingress,
    research_qa,
)
from sigma.inference_adapter import Limits, dispatch_openai
from sigma.inference_vertex import dispatch_vertex_raw
from sigma.provider_inventory import opaque_connection_id
from sigma.provider_managed_legacy import NativeLegacySelection, current_native_selection
from sigma.provider_registration import ExecutionBudget


class ManagedNativeQAScope(unittest.IsolatedAsyncioTestCase):
    async def test_native_answer_task_owns_explicit_selection(self):
        native = Mock(spec=NativeLegacySelection)
        native.path = "/fixture/project"
        body = api.ResearchQARequest(
            path=native.path,
            expected_project_id="fixture-project",
            expected_binding="opaque-native-connection",
            request_id=uuid4().hex,
            question="What was established?",
        )
        request = Request({"type": "http", "method": "POST", "path": "/api/projects/research-qa"})
        entered, release = asyncio.Event(), asyncio.Event()

        async def answer(path, question, project_id, binding, request_id, **kwargs):
            self.assertIs(current_native_selection(), native)
            self.assertEqual(
                (path, question, project_id, binding, request_id),
                (
                    native.path,
                    body.question,
                    body.expected_project_id,
                    body.expected_binding,
                    body.request_id,
                ),
            )
            self.assertEqual(kwargs, {})
            entered.set()
            await release.wait()
            self.assertIs(current_native_selection(), native)
            return {"answer": "fixture"}

        registered = (Mock(), Mock())
        with (
            patch.object(api, "_provider_execution_context", return_value=registered),
            patch.object(api, "_managed_native_project_authority", return_value=native) as choose,
            patch.object(api, "require_cloud_inference_binding") as legacy,
            patch.object(api.research_qa, "answer", side_effect=answer) as dispatch,
            patch.object(api, "_research_qa_tasks", {}),
            patch.object(api.memory_guard, "require_capacity"),
            patch.object(api.memory_guard, "track_task"),
            patch.object(
                project_collaboration, "collaborator_identity", return_value="alice"
            ) as identity,
        ):
            task = asyncio.create_task(api.research_qa_answer(body, request))
            try:
                await asyncio.wait_for(entered.wait(), timeout=2)
                self.assertIsNone(current_native_selection())
                identity.return_value = "bob"
                with self.assertRaisesRegex(api.ProjectError, "different request parameters"):
                    await api.research_qa_answer(body, request)
                self.assertEqual(dispatch.await_count, 1)
                legacy.assert_not_awaited()
                choose.assert_awaited_with(
                    request,
                    registered,
                    path=body.path,
                    project_id=body.expected_project_id,
                    expected_binding=body.expected_binding,
                    kind="research_qa",
                    run_id=body.request_id,
                )
            finally:
                release.set()
                result = await task
            self.assertEqual(result, {"answer": "fixture"})
            self.assertIsNone(current_native_selection())


class RegisteredQAHTTP(unittest.IsolatedAsyncioTestCase):
    async def test_registered_qa_two_providers_and_no_ambiguous_replay(self):
        fixture = make_gemini_fixture()
        await fixture.asyncSetUp()
        self.addCleanup(fixture.doCleanups)
        self.addCleanup(fixture.google.tmp.cleanup)
        self.addAsyncCleanup(fixture.google.client.aclose)
        await fixture.select_gemini()
        workspace = cloud_workspaces.current()
        assert workspace is not None
        path, project_id = fixture.view.path, fixture.view.project.id
        vertex = fixture.connection
        sponsored = opaque_connection_id(
            fixture.owner, "chatgpt_sponsored", f"cloud_service_api_key:{workspace.subject_hash}"
        )
        registration = fixture.registration
        app = FastAPI()
        app.exception_handlers.update(api.app.exception_handlers)
        app.router.routes.extend(api.app.router.routes)
        app.include_router(registration.router(), dependencies=[Depends(api.cloud_workspace_scope)])
        app.state.provider_registration = registration
        app.state.provider_registration_enabled = True
        app.middleware("http")(cloud_auth.middleware)
        budget = ExecutionBudget(
            1, 2_000_000, Decimal(10), "all_provider", Limits(30, 500000, 1000000, 4000)
        )
        policies = []
        sends = []
        unknown = False
        held_request = None
        claimed = asyncio.Event()
        release = asyncio.Event()
        foreign_subject = "foreign-qa-subject"
        foreign_email = "foreign-qa@example.invalid"
        foreign_raw = uuid4().hex
        foreign_root = workspace.path / "foreign-qa"
        foreign_root.mkdir(mode=0o700)
        foreign_workspace = cloud_workspaces.Workspace(
            "foreign-qa-workspace", "foreign-qa-hash", foreign_root, foreign_email, foreign_subject
        )
        cfg = cloud_auth.config()
        with cloud_auth._db(cfg) as db:
            db.execute(
                "INSERT INTO grants(kind,value,role,active,updated_at) VALUES ('email',?,'member',1,?)",
                (foreign_email, cloud_auth._now()),
            )
            login_sessions.issue(
                db, foreign_raw, foreign_subject, foreign_email, cloud_auth._now(), persistent=True
            )
        foreign_principal = cloud_auth.resolve_session(foreign_raw)
        assert foreign_principal is not None
        self.assertEqual(foreign_principal.subject, foreign_subject)

        async def policy(browser, candidate_project, candidate_path, operation, operation_id):
            self.assertEqual(browser, fixture.browser)
            self.assertEqual((candidate_project, candidate_path), (project_id, path))
            self.assertEqual(operation, "research_qa")
            policies.append(operation_id)
            return budget

        app.state.registered_execution_budget_policy = policy

        def record(binding, request, input_text):
            payload = json.loads(input_text)
            self.assertEqual(binding.project, project_id)
            records, pending = research_qa._load_archive(path)
            self.assertFalse(any(row["request_id"] == binding.operation_id for row in records))
            marker = next(row for row in pending if row["request_id"] == binding.operation_id)
            self.assertEqual(marker["registered_attempt_id"], binding.attempt_id)
            self.assertEqual(marker["registered_connection_id"], binding.connection_id)
            self.assertEqual(
                marker["registered_input_sha256"], hashlib.sha256(input_text.encode()).hexdigest()
            )
            self.assertEqual(
                marker["question_sha256"], hashlib.sha256(payload["question"].encode()).hexdigest()
            )
            wire = hashlib.sha256(request.content).hexdigest()
            with cloud_research._transaction() as db:
                row = db.execute(
                    "SELECT p.state,p.funding,p.wire_sha,a.kind,b.call_limit "
                    "FROM provider_attempts_v1 p "
                    "JOIN admitted_auxiliary_jobs_v1 a ON a.job_id=p.job_id "
                    "JOIN admitted_auxiliary_budget_v1 b ON b.job_id=p.job_id "
                    "WHERE p.attempt_id=?",
                    (binding.attempt_id,),
                ).fetchone()
                self.assertEqual(tuple(row), ("intent", binding.funding, wire, "research_qa", 1))
            sends.append((binding.attempt_id, binding.family, binding.funding, wire))
            return {
                "answer": "The saved project describes a question.",
                "source_refs": [f"project:{project_id}", "invented-source"],
            }

        async def openai_adapter(prepared, **kwargs):
            binding = prepared.admission.binding

            async def handler(request):
                self.assertEqual(binding.funding, "sponsored")
                body = json.loads(request.content)
                self.assertEqual(body["text"]["format"]["name"], "sigma_research_qa")
                result = record(binding, request, body["input"])
                return httpx.Response(
                    200,
                    json={
                        "status": "completed",
                        "model": binding.model,
                        "usage": {
                            "input_tokens": 120,
                            "output_tokens": 80,
                            "input_tokens_details": {"cached_tokens": 20},
                            "output_tokens_details": {"reasoning_tokens": 0},
                        },
                        "output": [
                            {
                                "type": "message",
                                "content": [{"type": "output_text", "text": json.dumps(result)}],
                            }
                        ],
                    },
                )

            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handler))

        async def vertex_adapter(binding, **kwargs):
            async def handler(request):
                self.assertEqual(binding.funding, "google_project")
                body = json.loads(request.content)
                result = record(binding, request, body["contents"][0]["parts"][0]["text"])
                if binding.operation_id == held_request:
                    claimed.set()
                    await asyncio.wait_for(release.wait(), timeout=15)
                usage = {
                    "promptTokenCount": 120,
                    "thoughtsTokenCount": 0,
                }
                if not unknown:
                    # Below the reviewed cache threshold, an omitted cache
                    # count still permits settlement if both totals are known.
                    usage.update(candidatesTokenCount=80, totalTokenCount=200)
                return httpx2.Response(
                    200,
                    json={
                        "responseId": binding.attempt_id,
                        "modelVersion": binding.model,
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [{"text": json.dumps(result)}],
                                },
                                "finishReason": "STOP",
                            }
                        ],
                        "usageMetadata": usage,
                    },
                )

            return await dispatch_vertex_raw(
                binding, **kwargs, transport=httpx2.MockTransport(handler)
            )

        def archive():
            principal = cloud_auth.resolve_session(fixture.raw)
            assert principal is not None
            token = cloud_auth._CURRENT_PRINCIPAL.set(principal)
            try:
                return research_qa._load_archive(path)
            finally:
                cloud_auth._CURRENT_PRINCIPAL.reset(token)

        def ledger():
            with cloud_research._transaction() as db:
                return [
                    tuple(row)
                    for row in db.execute(
                        "SELECT p.attempt_id,p.family,p.funding,p.wire_sha,p.state,"
                        "p.conflict,b.call_limit,b.token_limit,j.status "
                        "FROM provider_attempts_v1 p "
                        "JOIN admitted_auxiliary_budget_v1 b ON b.job_id=p.job_id "
                        "JOIN jobs j ON j.session_id=p.job_id ORDER BY p.rowid"
                    )
                ]

        with (
            patch.object(cloud_auth, "current_principal", fixture.real_principal),
            patch.object(
                cloud_workspaces,
                "workspace_for_subject",
                side_effect=lambda subject: (
                    workspace if subject == fixture.owner else foreign_workspace
                ),
            ),
            patch.object(api, "_PROVIDER_RELEASE_READY", True),
            patch.object(research_qa, "auth_context", side_effect=AssertionError("Legacy auth")),
            patch.object(research_qa, "configuration", side_effect=AssertionError("Legacy config")),
            patch.object(
                api, "require_cloud_inference_binding", side_effect=AssertionError("Legacy guard")
            ),
            patch.object(research_auxiliary_ingress, "dispatch_openai", side_effect=openai_adapter),
            patch.object(
                research_auxiliary_ingress, "dispatch_vertex_raw", side_effect=vertex_adapter
            ),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://localhost:9999",
                cookies={"sigma_session": fixture.raw},
                headers={"Origin": "http://localhost:9999"},
            ) as client:
                prefix = "/api/ai/providers"
                endpoint = "/api/projects/research-qa"

                async def select(connection, model):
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
                    models = await client.get(f"{prefix}/{connection}/models")
                    self.assertEqual(models.status_code, 200, models.text)
                    preference = await client.put(
                        f"{prefix}/{connection}/preferences",
                        json={
                            "operation_id": str(uuid4()),
                            "expected_revision": models.json()["revision"],
                            "model_id": model,
                            "thinking_id": "high",
                        },
                    )
                    self.assertEqual(preference.status_code, 200, preference.text)
                    self.assertEqual(preference.json()["status"], "applied")

                def payload(connection):
                    return {
                        "path": path,
                        "expected_project_id": project_id,
                        "expected_binding": connection,
                        "request_id": uuid4().hex,
                        "question": "What question does this project investigate?",
                    }

                await select(sponsored, "gpt-6.1-sol")
                first = payload(sponsored)
                accepted = await client.post(endpoint, json=first)
                self.assertEqual(accepted.status_code, 200, accepted.text)
                answer = accepted.json()
                self.assertEqual(answer["generation"]["provider"], "openai")
                self.assertEqual(answer["generation"]["funding"], "sponsored")
                self.assertEqual(answer["generation"]["wire_sha256"], sends[0][3])
                self.assertEqual(answer["generation"]["attempt_id"], sends[0][0])
                self.assertEqual(
                    [row["source_id"] for row in answer["sources"]], [f"project:{project_id}"]
                )
                before = ledger()
                self.assertEqual(len(before), 1)
                replay = await client.post(endpoint, json=first)
                self.assertEqual(replay.status_code, 200, replay.text)
                self.assertEqual(replay.json(), answer)
                self.assertEqual(ledger(), before)
                self.assertEqual(policies, [first["request_id"]])

                await select(vertex, "gemini-3.5-flash")
                stale = await client.post(endpoint, json=payload(sponsored))
                self.assertGreaterEqual(stale.status_code, 400)
                foreign = await client.post(
                    endpoint, json={**payload(vertex), "expected_project_id": uuid4().hex}
                )
                self.assertGreaterEqual(foreign.status_code, 400)
                self.assertEqual(ledger(), before)
                self.assertEqual(len(policies), 1)

                second = payload(vertex)
                accepted = await client.post(endpoint, json=second)
                self.assertEqual(accepted.status_code, 200, accepted.text)
                answer2 = accepted.json()
                self.assertEqual(answer2["generation"]["provider"], "vertex")
                self.assertEqual(answer2["generation"]["funding"], "google_project")
                self.assertEqual(answer2["generation"]["wire_sha256"], sends[1][3])
                self.assertEqual(answer2["generation"]["attempt_id"], sends[1][0])
                self.assertEqual(ledger()[:1], before)
                replay = await client.post(endpoint, json={**first, "expected_binding": vertex})
                self.assertEqual(replay.status_code, 200, replay.text)
                self.assertEqual(replay.json(), answer)
                self.assertEqual(len(sends), 2)

                # Real second signed-in account, initially unauthorized, then a
                # collaborator with its own sponsored connection. Neither may
                # attach to or replay the creator's exact request.
                foreign_connection = opaque_connection_id(
                    foreign_subject,
                    "chatgpt_sponsored",
                    f"cloud_service_api_key:{foreign_workspace.subject_hash}",
                )
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://localhost:9999",
                    cookies={"sigma_session": foreign_raw},
                    headers={"Origin": "http://localhost:9999"},
                ) as other:
                    snapshot = ledger()
                    denied = await other.post(
                        endpoint, json={**first, "expected_binding": foreign_connection}
                    )
                    self.assertGreaterEqual(denied.status_code, 400, denied.text)
                    self.assertEqual(ledger(), snapshot)
                    principal = cloud_auth.resolve_session(fixture.raw)
                    assert principal is not None
                    token = cloud_auth._CURRENT_PRINCIPAL.set(principal)
                    try:
                        prior_archive = research_qa._load_archive(path)
                        revision = project_collaboration.summary(path)["revision"]
                        project_collaboration.save_settings(
                            path, revision, [foreign_email], "gpt-6.1-sol", "high", "Fixture"
                        )
                    finally:
                        cloud_auth._CURRENT_PRINCIPAL.reset(token)
                    inventory = await other.get(prefix)
                    self.assertEqual(inventory.status_code, 200, inventory.text)
                    chosen = await other.post(
                        prefix + "/select",
                        json={
                            "operation_id": str(uuid4()),
                            "expected_revision": inventory.json()["revision"],
                            "connection_id": foreign_connection,
                        },
                    )
                    self.assertEqual(chosen.status_code, 200, chosen.text)
                    self.assertEqual(chosen.json()["status"], "applied")
                    models = await other.get(f"{prefix}/{foreign_connection}/models")
                    self.assertEqual(models.status_code, 200, models.text)
                    chosen = await other.put(
                        f"{prefix}/{foreign_connection}/preferences",
                        json={
                            "operation_id": str(uuid4()),
                            "expected_revision": models.json()["revision"],
                            "model_id": "gpt-6.1-sol",
                            "thinking_id": "high",
                        },
                    )
                    self.assertEqual(chosen.status_code, 200, chosen.text)
                    self.assertEqual(chosen.json()["status"], "applied")
                    denied = await other.post(
                        endpoint, json={**first, "expected_binding": foreign_connection}
                    )
                    self.assertEqual(denied.status_code, 400, denied.text)
                    self.assertIn("another collaborator", denied.text)
                    self.assertEqual(ledger(), snapshot)
                    self.assertEqual(archive(), prior_archive)

                    # Cancel the real HTTP waiter only after the native
                    # transport has observed the durable physical claim.
                    interrupted = payload(vertex)
                    held_request = interrupted["request_id"]
                    waiter = asyncio.create_task(client.post(endpoint, json=interrupted))
                    try:
                        await asyncio.wait_for(claimed.wait(), timeout=10)
                        active = ledger()
                        self.assertEqual(active[-1][4], "intent")
                        self.assertEqual(len(active), len(snapshot) + 1)
                        key = (path, held_request)
                        worker = api._research_qa_tasks[key][1]
                        waiter.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await asyncio.wait_for(waiter, timeout=5)
                        self.assertFalse(worker.done())
                        self.assertEqual(ledger(), active)
                        pending_archive = archive()
                        self.assertEqual(pending_archive[0], prior_archive[0])
                        denied = await other.post(
                            endpoint,
                            json={**interrupted, "expected_binding": foreign_connection},
                        )
                        self.assertEqual(denied.status_code, 400, denied.text)
                        self.assertEqual(ledger(), active)
                        self.assertEqual(archive(), pending_archive)
                    finally:
                        release.set()
                        if not waiter.done():
                            waiter.cancel()
                        await asyncio.gather(waiter, return_exceptions=True)
                    accepted = await asyncio.wait_for(asyncio.shield(worker), timeout=15)
                    self.assertEqual(accepted["generation"]["attempt_id"], sends[2][0])
                    self.assertEqual(ledger()[-1][4], "settled")
                    after_disconnect = ledger()
                    replay = await client.post(endpoint, json=interrupted)
                    self.assertEqual(replay.status_code, 200, replay.text)
                    self.assertEqual(replay.json(), accepted)
                    self.assertEqual(ledger(), after_disconnect)
                    self.assertEqual(len(sends), 3)

                unknown = True
                third = payload(vertex)
                denied = await client.post(endpoint, json=third)
                self.assertGreaterEqual(denied.status_code, 400, denied.text)
                after = ledger()
                self.assertEqual(len(sends), 4)
                self.assertEqual(
                    after,
                    [
                        (*send, state, 0, 1, budget.token_limit, "terminal")
                        for send, state in zip(
                            sends, ("settled", "settled", "settled", "unknown"), strict=True
                        )
                    ],
                )
                replay = await client.post(endpoint, json=third)
                self.assertGreaterEqual(replay.status_code, 400, replay.text)
                self.assertEqual(ledger(), after)
                self.assertEqual(len(sends), 4)
                self.assertEqual(
                    policies,
                    [first["request_id"], second["request_id"], held_request, third["request_id"]],
                )
                principal = cloud_auth.resolve_session(fixture.raw)
                assert principal is not None
                token = cloud_auth._CURRENT_PRINCIPAL.set(principal)
                try:
                    records, pending = research_qa._load_archive(path)
                    self.assertEqual(records, [answer, answer2, accepted])
                    self.assertEqual([row["request_id"] for row in pending], [third["request_id"]])
                finally:
                    cloud_auth._CURRENT_PRINCIPAL.reset(token)


if __name__ == "__main__":
    unittest.main()
